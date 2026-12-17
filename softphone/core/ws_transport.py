"""Transporte SIP sobre WebSocket (RFC 7118) com ``socket``/``ssl`` da biblioteca padrão.

Um ``WsTransport`` por tentativa de registro. ``start`` não bloqueia: a conexão TCP, o TLS, o handshake HTTP e a
leitura rodam na thread ``ws-<id>``, que entrega cada mensagem a ``on_datagram`` e avisa o dono por
``set_event_handler`` (``connected``/``failed``/``closed``). O certificado de ``wss://`` é sempre verificado
(``create_default_context``, ``CERT_REQUIRED``, ``check_hostname``, SNI). O trace e o log nunca incluem a chave do
handshake nem o caminho/consulta da URL (só ``host:porta``).
"""

from __future__ import annotations

import base64
import logging
import os
import socket
import ssl
import threading
import time

from softphone.core.transport import Addr, DatagramHandler, Transport, TransportError
from softphone.domain import websocket as ws

__all__ = ["WsTransport"]

log = logging.getLogger("softphone.ws")

_CLOSE_JOIN = 1.0


class _Fail(Exception):
    """Falha de conexão/handshake com mensagem pt-BR já pronta."""


class WsTransport(Transport):
    reliable = True

    def __init__(self, ws_url: str, connect_timeout: float = 8.0, ping_interval: float = 30.0, *, name: str = "",
                 user_agent: str = "", ssl_context: ssl.SSLContext | None = None) -> None:
        """``ssl_context`` existe só para testes (autoridade de certificação própria); o padrão é
        ``ssl.create_default_context()`` e nenhuma configuração do usuário o enfraquece."""
        self._url_error = ""
        self._url: ws.WsUrl | None = None
        try:
            self._url = ws.parse_ws_url(ws_url)
        except ws.WsUrlError as exc:
            self._url_error = str(exc)
        self.via_proto = "WSS" if self._url is not None and self._url.secure else "WS"
        self.connect_timeout = connect_timeout
        self.ping_interval = ping_interval
        self._name = name or (self._url.host if self._url else "ws")
        self._user_agent = user_agent
        self._ssl_context = ssl_context
        self._sock: socket.socket | ssl.SSLSocket | None = None
        self._ready = False  # handshake concluído
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._started = False
        self._on_datagram: DatagramHandler | None = None
        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()

    # ------------------------------------------------------------------ API do Transport
    def start(self, on_datagram: DatagramHandler) -> None:
        if self._started:
            return
        if self._url is None:
            raise TransportError(self._url_error)
        self._started = True
        self._on_datagram = on_datagram
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"ws-{self._name}", daemon=True)
        self._thread.start()

    def send(self, data: bytes, addr: Addr) -> None:  # addr é ignorado: há uma única conexão
        sock = self._sock
        if sock is None or not self._ready or self._stop.is_set():
            raise TransportError("WebSocket desconectado")
        frame = ws.encode_frame(ws.OP_TEXT, bytes(data), os.urandom(4))
        try:
            with self._send_lock:
                sock.sendall(frame)
        except (OSError, ValueError) as exc:
            self._abort(sock)  # a thread de leitura percebe e avisa "closed"
            raise TransportError(f"falha ao enviar pelo WebSocket: {exc}") from exc

    def stop(self) -> None:
        self._stop.set()
        with self._state_lock:
            sock, self._sock = self._sock, None
            ready, self._ready = self._ready, False
        thread, self._thread = self._thread, None
        if sock is not None:
            if ready:
                try:
                    frame = ws.encode_frame(ws.OP_CLOSE, ws.encode_close(1000), os.urandom(4))
                    with self._send_lock:
                        sock.sendall(frame)
                except (OSError, ValueError):
                    pass
            self._abort(sock)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=_CLOSE_JOIN)
        self._on_datagram = None

    @property
    def local_addr(self) -> Addr:
        sock = self._sock
        if sock is not None:
            try:
                name = sock.getsockname()
                return (name[0], name[1])
            except OSError:
                pass
        return ("0.0.0.0", 0)

    def resolve(self, host: str, port: int) -> Addr:
        """O destino é o servidor do WebSocket (sem DNS aqui: a conexão já resolve)."""
        if self._url is not None:
            return (self._url.host, self._url.port)
        return (host, port)

    def local_ip_for(self, remote: Addr) -> str:
        sock = self._sock
        if sock is not None:
            try:
                return sock.getsockname()[0]
            except OSError:
                pass
        return "127.0.0.1"

    # ------------------------------------------------------------------ thread
    def _run(self) -> None:
        sock = None
        try:
            sock, leftover = self._connect()
        except _Fail as exc:
            self._finish_failed(str(exc), sock)
            return
        except OSError as exc:  # fecharam o socket durante a conexão
            self._finish_failed(f"erro de rede: {exc}", sock)
            return
        if self._stop.is_set():
            self._abort(sock)
            return
        self._notify("connected")
        detail = self._read_loop(sock, leftover)
        self._abort(sock)
        with self._state_lock:
            if self._sock is sock:
                self._sock = None
            self._ready = False
        if not self._stop.is_set():
            self._notify("closed", detail)

    def _finish_failed(self, msg: str, sock: socket.socket | None) -> None:
        if sock is not None:
            self._abort(sock)
        with self._state_lock:
            self._sock = None
            self._ready = False
        if not self._stop.is_set():
            log.info("WebSocket %s falhou: %s", self._url.display if self._url else "", msg)
            self._notify("failed", msg)

    def _connect(self) -> tuple[socket.socket, bytes]:
        url = self._url
        assert url is not None
        deadline = time.monotonic() + self.connect_timeout
        raw = self._tcp_connect(url, deadline)
        sock: socket.socket | ssl.SSLSocket = raw
        with self._state_lock:
            self._sock = raw
        if self._stop.is_set():  # stop() chegou antes de o socket ser publicado: ele não teria como acordá-lo
            self._abort(raw)
            raise _Fail("encerrado")
        try:
            if url.secure:
                ctx = self._ssl_context or ssl.create_default_context()
                ctx.check_hostname = True
                ctx.verify_mode = ssl.CERT_REQUIRED
                raw.settimeout(max(0.1, deadline - time.monotonic()))
                try:
                    sock = ctx.wrap_socket(raw, server_hostname=url.host)
                except ssl.SSLCertVerificationError as exc:
                    raise _Fail(f"certificado inválido ({exc.verify_message or exc.reason})") from exc
                except ssl.SSLError as exc:
                    raise _Fail(f"falha na conexão segura ({exc.reason or exc})") from exc
                except (socket.timeout, TimeoutError) as exc:
                    raise _Fail("tempo esgotado na conexão segura") from exc
                with self._state_lock:
                    self._sock = sock
                if self._stop.is_set():
                    raise _Fail("encerrado")
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            try:
                sock.settimeout(max(0.1, deadline - time.monotonic()))
                sock.sendall(ws.build_handshake(url, key, self._user_agent))
                buf = b""
                while True:
                    end = ws.find_header_end(buf)
                    if end >= 0:
                        break
                    sock.settimeout(max(0.1, deadline - time.monotonic()))
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise _Fail("o servidor encerrou a conexão durante o handshake")
                    buf += chunk
                    if time.monotonic() > deadline:
                        raise _Fail("tempo esgotado no handshake WebSocket")
            except ws.WsHandshakeError as exc:
                raise _Fail(str(exc)) from exc
            except (socket.timeout, TimeoutError) as exc:
                raise _Fail("tempo esgotado no handshake WebSocket") from exc
            except ssl.SSLError as exc:
                raise _Fail(f"falha na conexão segura ({exc.reason or exc})") from exc
            except OSError as exc:
                if self._stop.is_set():
                    raise
                raise _Fail(f"erro de rede no handshake: {exc.strerror or exc}") from exc
            try:
                ws.parse_handshake_response(buf[:end], key)
            except ws.WsHandshakeError as exc:
                raise _Fail(str(exc)) from exc
            with self._state_lock:
                self._ready = True
            return sock, buf[end:]
        except BaseException:
            self._abort(sock)
            raise

    def _tcp_connect(self, url: ws.WsUrl, deadline: float) -> socket.socket:
        try:
            infos = socket.getaddrinfo(url.host, url.port, socket.AF_INET, socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError) as exc:
            raise _Fail(f"não foi possível resolver {url.host}") from exc
        if not infos:
            raise _Fail(f"não foi possível resolver {url.host}")
        last = "falha ao conectar"
        for family, stype, proto, _canon, sockaddr in infos:
            left = deadline - time.monotonic()
            if left <= 0:
                last = "tempo esgotado ao conectar"
                break
            s = socket.socket(family, stype, proto)
            try:
                s.settimeout(left)
                s.connect(sockaddr)
            except ConnectionRefusedError:
                s.close()
                last = "conexão recusada"
                continue
            except (socket.timeout, TimeoutError):
                s.close()
                last = "tempo esgotado ao conectar"
                continue
            except OSError as exc:
                s.close()
                last = f"erro de rede: {exc.strerror or exc}"
                continue
            try:
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            return s
        raise _Fail(last)

    def _read_loop(self, sock: socket.socket, leftover: bytes) -> str:
        """Devolve o motivo (pt-BR) do encerramento."""
        tick = max(0.05, min(1.0, self.ping_interval / 4))
        parser = ws.FrameParser()
        last_rx = time.monotonic()
        ping_at: float | None = None
        pending = leftover
        peer = self._peer()
        while not self._stop.is_set():
            if pending:
                data, pending = pending, b""
            else:
                try:
                    sock.settimeout(tick)
                    data = sock.recv(65536)
                except (socket.timeout, TimeoutError):
                    now = time.monotonic()
                    if ping_at is not None:
                        if now - ping_at > self.ping_interval:
                            return "sem resposta ao ping"
                    elif now - last_rx >= self.ping_interval:
                        try:
                            self._send_control(sock, ws.OP_PING, b"")
                        except OSError:
                            return "conexão perdida"
                        ping_at = now
                    continue
                except OSError as exc:
                    return "conexão perdida" if not self._stop.is_set() else f"{exc}"
                if not data:
                    return "o servidor encerrou a conexão"
            last_rx = time.monotonic()
            ping_at = None
            try:
                frames = parser.feed(data)
            except ws.WsProtocolError as exc:
                self._try_close(sock, exc.code, exc.message)
                return f"erro de protocolo WebSocket ({exc.message})"
            for fr in frames:
                if fr.opcode in (ws.OP_TEXT, ws.OP_BINARY):
                    handler = self._on_datagram
                    if handler is not None and fr.payload:
                        try:
                            handler(fr.payload, peer)
                        except Exception:  # nunca derruba a thread de leitura
                            log.exception("erro ao entregar mensagem WebSocket")
                elif fr.opcode == ws.OP_PING:
                    try:
                        self._send_control(sock, ws.OP_PONG, fr.payload)
                    except OSError:
                        return "conexão perdida"
                elif fr.opcode == ws.OP_CLOSE:
                    try:
                        code, _reason = ws.parse_close(fr.payload)
                    except ws.WsProtocolError as exc:
                        self._try_close(sock, exc.code, exc.message)
                        return f"erro de protocolo WebSocket ({exc.message})"
                    self._try_close(sock, code if code not in (1005,) else 1000, "")
                    return f"o servidor encerrou a conexão (código {code})"
        return "encerrado"

    # ------------------------------------------------------------------ auxiliares
    def _peer(self) -> Addr:
        return (self._url.host, self._url.port) if self._url else ("", 0)

    def _send_control(self, sock: socket.socket, opcode: int, payload: bytes) -> None:
        frame = ws.encode_frame(opcode, payload[:125], os.urandom(4))
        with self._send_lock:
            sock.sendall(frame)

    def _try_close(self, sock: socket.socket, code: int, reason: str) -> None:
        try:
            self._send_control(sock, ws.OP_CLOSE, ws.encode_close(code, reason))
        except OSError:
            pass

    @staticmethod
    def _abort(sock: socket.socket | None) -> None:
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except (OSError, ValueError):
            pass
        try:
            sock.close()
        except OSError:
            pass
