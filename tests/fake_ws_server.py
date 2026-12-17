"""``FakeWsServer``: servidor WebSocket (RFC 6455) mínimo no loopback para os testes de SIP sobre WS.

- Aceita TCP em ``127.0.0.1:0`` (ou TLS com ``certfile``/``keyfile``), faz o handshake e, por padrão, atua como
  PONTE: cada mensagem de texto do cliente vai por UDP a um ``FakeSipServer`` e as respostas voltam como texto WS.
  Sem ``sip`` o servidor só registra as mensagens (``received``).
- Falhas injetáveis em ``mode`` (handshake): ``ok``, ``http403``, ``bad_accept``, ``no_subprotocol``, ``no_upgrade``,
  ``not_http``, ``huge_header``, ``close_immediately`` (fecha o TCP), ``silent`` (aceita e não responde).
- Depois do handshake: ``swallow`` (não responde nada), ``sip_status`` (responde todo SIP com esse código),
  ``close_after_msgs`` (fecha a conexão após N mensagens), ``send_raw``/``send_text``/``send_close``/``drop_all``.
- Nunca usa porta fixa nem rede externa.
"""

from __future__ import annotations

import socket
import ssl
import struct
import threading
from typing import Any

from softphone.domain import websocket as ws
from softphone.domain.sip_message import REASONS, SipMessage, parse_message

__all__ = ["FakeWsServer", "server_frame", "make_self_signed"]


def server_frame(opcode: int, payload: bytes = b"", *, fin: bool = True, mask: bool = False) -> bytes:
    """Quadro do SERVIDOR (sem máscara, salvo ``mask=True`` para testar rejeição)."""
    first = (0x80 if fin else 0) | opcode
    n = len(payload)
    m = 0x80 if mask else 0
    if n < 126:
        head = struct.pack("!BB", first, m | n)
    elif n <= 0xFFFF:
        head = struct.pack("!BBH", first, m | 126, n)
    else:
        head = struct.pack("!BBQ", first, m | 127, n)
    if mask:
        return head + b"\0\0\0\0" + payload
    return head + payload


def make_self_signed(directory: str, cn: str = "localhost", san: str = "DNS:localhost,IP:127.0.0.1") -> tuple[str, str] | None:
    """Gera certificado autoassinado com ``openssl``. Devolve (cert, key) ou ``None`` se não for possível."""
    import os
    import shutil
    import subprocess

    exe = shutil.which("openssl")
    if not exe:
        return None
    cert, key = os.path.join(directory, f"{cn}.crt"), os.path.join(directory, f"{cn}.key")
    cmd = [exe, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
           "-subj", f"/CN={cn}", "-addext", f"subjectAltName={san}"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or not os.path.exists(cert):
        return None
    return cert, key


class FakeWsServer:
    def __init__(self, sip: Any = None, mode: str = "ok", *, certfile: str | None = None, keyfile: str | None = None) -> None:
        self.sip = sip  # FakeSipServer (ponte) ou None
        self.mode = mode
        self.swallow = False
        self.sip_status = 0
        self.close_after_msgs = 0
        self._ctx: ssl.SSLContext | None = None
        if certfile:
            self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._ctx.load_cert_chain(certfile, keyfile)
        self._lsock = socket.socket()
        self._lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._lsock.bind(("127.0.0.1", 0))
        self._lsock.listen(8)
        self._lsock.settimeout(0.05)
        self.port = self._lsock.getsockname()[1]
        self.scheme = "wss" if self._ctx else "ws"
        self.url = f"{self.scheme}://127.0.0.1:{self.port}/ws"
        self.handshakes: list[bytes] = []      # cabeçalhos crus do GET
        self.connections = 0
        self.received: list[SipMessage] = []   # SIP vindo do cliente
        self.frames: list[tuple[int, bool, bytes]] = []  # (opcode, mascarado, payload) como chegaram
        self.tls_errors: list[str] = []
        self.pings = 0
        self.pong_replies = True
        self._conns: list[socket.socket] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True, name="fake-ws-accept")

    # ------------------------------------------------------------ ciclo de vida
    def start(self) -> "FakeWsServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.drop_all()
        self._thread.join(1.0)
        try:
            self._lsock.close()
        except OSError:
            pass

    # ------------------------------------------------------------ ações de teste
    def drop_all(self) -> None:
        with self._lock:
            conns, self._conns = self._conns, []
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass

    def _last(self) -> socket.socket | None:
        with self._lock:
            return self._conns[-1] if self._conns else None

    def send_raw(self, data: bytes) -> None:
        c = self._last()
        if c is not None:
            c.sendall(data)

    def send_text(self, text: str | bytes) -> None:
        self.send_raw(server_frame(ws.OP_TEXT, text.encode() if isinstance(text, str) else text))

    def send_close(self, code: int = 1001, reason: str = "") -> None:
        self.send_raw(server_frame(ws.OP_CLOSE, ws.encode_close(code, reason)))

    def wait_for(self, method: str, count: int = 1, timeout: float = 3.0) -> SipMessage:
        from tests.helpers import wait_until

        def found():
            with self._lock:
                hits = [m for m in self.received if m.method == method]
            return hits[count - 1] if len(hits) >= count else None

        return wait_until(found, timeout, msg=f"{method} #{count} no servidor WS")

    def requests(self, method: str) -> list[SipMessage]:
        with self._lock:
            return [m for m in self.received if m.method == method]

    # ------------------------------------------------------------ internos
    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                c, _ = self._lsock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._conn, args=(c,), daemon=True, name="fake-ws-conn").start()

    def _conn(self, raw: socket.socket) -> None:
        c: Any = raw
        try:
            if self._ctx is not None:
                raw.settimeout(3)
                try:
                    c = self._ctx.wrap_socket(raw, server_side=True)
                except (ssl.SSLError, OSError) as exc:
                    self.tls_errors.append(str(exc))
                    raw.close()
                    return
            with self._lock:
                self.connections += 1
                self._conns.append(c)
            self._serve(c)
        except OSError:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    def _serve(self, c: socket.socket) -> None:
        c.settimeout(0.1)
        buf = b""
        while b"\r\n\r\n" not in buf:
            if self._stop.is_set():
                return
            try:
                d = c.recv(4096)
            except socket.timeout:
                continue
            if not d:
                return
            buf += d
        head, _, rest = buf.partition(b"\r\n\r\n")
        self.handshakes.append(head)
        headers = {}
        for line in head.decode("latin-1").split("\r\n")[1:]:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
        mode = self.mode
        if mode == "close_immediately":
            return
        if mode == "silent":
            while not self._stop.is_set():
                try:
                    if not c.recv(4096):
                        return
                except socket.timeout:
                    continue
                except OSError:
                    return
            return
        if mode == "http403":
            c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        if mode == "not_http":
            c.sendall(b"SIP/2.0 200 OK\r\n\r\n")
            return
        if mode == "huge_header":
            c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nX-Pad: " + b"a" * 20000 + b"\r\n\r\n")
            return
        key = headers.get("sec-websocket-key", "")
        accept = ws.compute_accept(key)
        if mode == "bad_accept":
            accept = ws.compute_accept("outra-chave")
        lines = ["HTTP/1.1 101 Switching Protocols", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Accept: {accept}"]
        if mode == "no_upgrade":
            lines.remove("Upgrade: websocket")
        if mode != "no_subprotocol":
            lines.append("Sec-WebSocket-Protocol: sip")
        c.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        self._frames(c, rest)

    def _frames(self, c: socket.socket, buf: bytes) -> None:
        udp = None
        if self.sip is not None:
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", 0))
            udp.settimeout(0.02)
        n_msgs = 0
        frag = b""
        try:
            while not self._stop.is_set():
                # UDP -> WS
                if udp is not None:
                    try:
                        data, _ = udp.recvfrom(65535)
                        c.sendall(server_frame(ws.OP_TEXT, data))
                    except socket.timeout:
                        pass
                while True:
                    f = self._take(buf)
                    if f is None:
                        break
                    fin, op, masked, payload, used = f
                    buf = buf[used:]
                    self.frames.append((op, masked, payload))
                    if op == ws.OP_CLOSE:
                        try:
                            c.sendall(server_frame(ws.OP_CLOSE, payload[:2]))
                        except OSError:
                            pass
                        return
                    if op == ws.OP_PING:
                        self.pings += 1
                        if self.pong_replies:
                            c.sendall(server_frame(ws.OP_PONG, payload))
                        continue
                    if op not in (ws.OP_TEXT, ws.OP_CONT):
                        continue
                    frag += payload
                    if not fin:
                        continue
                    text, frag = frag, b""
                    n_msgs += 1
                    try:
                        msg = parse_message(text)
                    except Exception:
                        continue
                    with self._lock:
                        self.received.append(msg)
                    if self.close_after_msgs and n_msgs >= self.close_after_msgs:
                        return
                    if self.swallow:
                        continue
                    if self.sip_status and not msg.is_response and msg.method != "ACK":
                        c.sendall(server_frame(ws.OP_TEXT, self._status_reply(msg, self.sip_status)))
                    elif udp is not None:
                        udp.sendto(text, self.sip.addr)
                try:
                    c.settimeout(0.02 if udp is not None else 0.1)
                    d = c.recv(65536)
                except socket.timeout:
                    continue
                if not d:
                    return
                buf += d
        finally:
            if udp is not None:
                udp.close()

    @staticmethod
    def _take(buf: bytes):
        if len(buf) < 2:
            return None
        fin, op = bool(buf[0] & 0x80), buf[0] & 0x0F
        masked, ln, pos = bool(buf[1] & 0x80), buf[1] & 0x7F, 2
        if ln == 126:
            if len(buf) < 4:
                return None
            ln, pos = struct.unpack("!H", buf[2:4])[0], 4
        elif ln == 127:
            if len(buf) < 10:
                return None
            ln, pos = struct.unpack("!Q", buf[2:10])[0], 10
        key = b""
        if masked:
            key = buf[pos:pos + 4]
            pos += 4
        if len(buf) < pos + ln:
            return None
        pl = buf[pos:pos + ln]
        if masked:
            pl = bytes(b ^ key[i % 4] for i, b in enumerate(pl))
        return fin, op, masked, pl, pos + ln

    @staticmethod
    def _status_reply(req: SipMessage, status: int) -> bytes:
        r = SipMessage(status=status, reason=REASONS.get(status, ""))
        for v in req.get_all("Via"):
            r.add("Via", v)
        r.add("From", req.get("From") or "")
        r.add("To", (req.get("To") or "") + ";tag=ws")
        r.add("Call-ID", req.call_id)
        r.add("CSeq", req.get("CSeq") or "")
        return r.serialize()
