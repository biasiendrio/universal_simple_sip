"""``FakeSipServer``: UAS/UAC SIP em UDP no loopback para os testes E2E (spec v2, §11.2).

- Thread com socket UDP em ``127.0.0.1:0``; várias instâncias coexistem (uma por conta).
- Registrar com digest MD5 (valida com ``domain.digest`` E com ``independent_digest``).
- Rotas por número destino: answer | busy | ring_then_answer | no_answer | early_media_then_answer | not_found.
- Um socket RTP por chamada (porta própria), com eco do payload de áudio e captura de DTMF RFC 2833.
- Injeção de falhas: ``drop_next``, ``reject_next_reinvite``, ``respond_491_once``, ``challenge_invites``.
- Nunca usa porta fixa, nunca fala com a rede externa.
"""

from __future__ import annotations

import random
import re
import socket
import threading
import time
import uuid
from collections import deque
from typing import Any

from softphone.domain import digest as sd_digest
from softphone.domain.rtp import RtpError, build_rtp, parse_dtmf, parse_rtp
from softphone.domain.sdp import build_sdp, parse_sdp
from softphone.domain.sip_message import REASONS, SipMessage, parse_message
from softphone.domain.sip_uri import parse_name_addr

from tests.helpers import independent_digest

DEFAULT_ROUTES = {"100": "answer", "101": "busy", "102": "ring_then_answer", "103": "no_answer",
                  "104": "early_media_then_answer", "105": "not_found"}


def _tag() -> str:
    return uuid.uuid4().hex[:8]


class FakeCall:
    """Uma chamada vista pelo servidor. ``role``: ``uas`` (cliente ligou) ou ``uac`` (servidor ligou)."""

    def __init__(self, server: "FakeSipServer", role: str, sip_call_id: str) -> None:
        self.server = server
        self.role = role
        self.sip_call_id = sip_call_id
        self.state = "new"
        self.local_tag = _tag()
        self.remote_tag = ""
        self.peer: tuple[str, int] = ("127.0.0.1", 0)
        self.local_hdr = ""   # From das nossas requisições em diálogo
        self.remote_hdr = ""  # To das nossas requisições em diálogo
        self.remote_target = ""
        self.cseq = 100
        self.invite: SipMessage | None = None
        self.invite_branch = ""
        self.responses: list[SipMessage] = []      # respostas do cliente a requisições nossas (UAC)
        self.reinvite_results: list[int] = []      # status das re-INVITEs que NÓS enviamos
        self.sdp_offers: list[dict] = []           # SDPs recebidos do cliente (INVITE + re-INVITEs)
        self.sess_id = random.randint(1000, 99999)
        self.sess_version = 0
        self.held_by_remote_dir = "sendrecv"       # direção que o cliente pediu
        self.acks = 0
        self.byes_received = 0
        self.rtp_pkts: list[Any] = []
        self.rtp_received: list[bytes] = []        # payloads de áudio (PT 0/8)
        self.dtmf: list[str] = []
        self._dtmf_ts: set[int] = set()
        self.echo = True
        self.remote_rtp_addr: tuple[str, int] | None = None
        self._rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._rtp.bind(("127.0.0.1", 0))
        self._rtp.settimeout(0.05)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._rtp_thread = threading.Thread(target=self._rtp_loop, daemon=True, name=f"fake-rtp-{server.name}")
        self._rtp_thread.start()

    # ------------------------------------------------------------ RTP
    @property
    def local_rtp_port(self) -> int:
        return self._rtp.getsockname()[1]

    @property
    def remote_rtp_port(self) -> int:
        return self.remote_rtp_addr[1] if self.remote_rtp_addr else 0

    def _rtp_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._rtp.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                pkt = parse_rtp(data)
            except RtpError:
                continue
            with self._lock:
                self.rtp_pkts.append(pkt)
                if pkt.payload_type in (0, 8):
                    self.rtp_received.append(pkt.payload)
                elif pkt.payload_type == 101:
                    try:
                        ev = parse_dtmf(pkt.payload)
                    except RtpError:
                        ev = None
                    if ev is not None and ev.digit and pkt.timestamp not in self._dtmf_ts:
                        self._dtmf_ts.add(pkt.timestamp)
                        self.dtmf.append(ev.digit)
            if self.echo and pkt.payload_type in (0, 8):
                try:
                    self._rtp.sendto(data, addr)
                except OSError:
                    pass

    def rtp_send(self, payload: bytes, pt: int = 0, seq: int = 1, ts: int = 160, ssrc: int = 0x1234,
                 marker: bool = False) -> None:
        if self.remote_rtp_addr is None:
            raise RuntimeError("porta RTP remota desconhecida")
        self._rtp.sendto(build_rtp(pt, seq, ts, ssrc, payload, marker), self.remote_rtp_addr)

    def rtp_count(self) -> int:
        with self._lock:
            return len(self.rtp_received)

    # ------------------------------------------------------------ SDP
    def _sdp(self, direction: str = "sendrecv") -> bytes:
        self.sess_version += 1
        return build_sdp(ip="127.0.0.1", port=self.local_rtp_port, sess_id=self.sess_id, version=self.sess_version,
                         direction=direction, payload_types=[0], dtmf_pt=101).encode()

    def note_offer(self, msg: SipMessage) -> dict | None:
        if not msg.body:
            return None
        sd = parse_sdp(msg.body)
        au = sd.audio()
        if au is None:
            return None
        ip = au.connection or sd.connection or "127.0.0.1"
        info = {"port": au.port, "direction": au.direction or sd.direction or "sendrecv", "ip": ip,
                "origin_id": sd.sess_id, "origin_version": sd.sess_version, "method": msg.method,
                "cseq": msg.cseq[0], "body": msg.body.decode(errors="replace")}
        self.sdp_offers.append(info)
        self.remote_rtp_addr = (ip, au.port)
        self.held_by_remote_dir = info["direction"]
        return info

    # ------------------------------------------------------------ envio em diálogo
    def _send_in_dialog(self, method: str, body: bytes = b"", extra: tuple = (),
                        content_type: str = "application/sdp") -> SipMessage:
        s = self.server
        self.cseq += 1
        m = SipMessage(method=method, uri=self.remote_target or f"sip:x@{self.peer[0]}:{self.peer[1]}")
        m.add("Via", f"SIP/2.0/UDP 127.0.0.1:{s.addr[1]};branch=z9hG4bK{uuid.uuid4().hex[:12]}")
        m.add("Max-Forwards", "70")
        m.add("From", self.local_hdr)
        m.add("To", self.remote_hdr)
        m.add("Call-ID", self.sip_call_id)
        m.add("CSeq", f"{self.cseq} {method}")
        m.add("Contact", f"<sip:srv@127.0.0.1:{s.addr[1]}>")
        for k, v in extra:
            m.add(k, v)
        if body:
            m.add("Content-Type", content_type)
            m.body = body
        s._send(m, self.peer)
        return m

    def notify_refer(self, status_line: str | None = "SIP/2.0 200 OK", state: str = "active",
                     event: str = "refer") -> SipMessage:
        """NOTIFY de ``Event: refer`` (RFC 3515) com ``message/sipfrag``. ``status_line=None`` envia sem corpo."""
        body = (status_line + "\r\n").encode() if status_line else b""
        return self._send_in_dialog("NOTIFY", body, extra=(("Event", event), ("Subscription-State", state)),
                                    content_type="message/sipfrag;version=2.0")

    def bye(self) -> None:
        self.state = "ended"
        self._send_in_dialog("BYE")

    def reinvite(self, direction: str = "sendrecv") -> SipMessage:
        return self._send_in_dialog("INVITE", self._sdp(direction))

    def hold(self, direction: str = "sendonly") -> SipMessage:
        return self.reinvite(direction)

    def resume(self) -> SipMessage:
        return self.reinvite("sendrecv")

    def cancel(self) -> None:
        """UAC: CANCEL do INVITE inicial (só tem efeito antes da resposta final)."""
        s = self.server
        inv = self.invite
        assert inv is not None
        m = SipMessage(method="CANCEL", uri=inv.uri)
        m.add("Via", inv.get("Via"))
        m.add("Max-Forwards", "70")
        m.add("From", inv.get("From"))
        m.add("To", inv.get("To"))
        m.add("Call-ID", inv.call_id)
        m.add("CSeq", f"{inv.cseq[0]} CANCEL")
        s._send(m, self.peer)
        self.state = "cancelling"

    # ------------------------------------------------------------ UAS: resposta ao INVITE inicial
    def _resp(self, status: int, *, body: bytes = b"", tag: bool = True, extra: tuple = ()) -> SipMessage:
        assert self.invite is not None
        return self.server._resp(self.invite, status, tag=self.local_tag if tag else None, body=body, extra=extra)

    def answer(self, direction: str = "sendrecv") -> None:
        """UAS: 200 OK com SDP ao INVITE inicial."""
        if self.state not in ("ringing", "early"):
            return
        self.state = "answered"
        self.server._send(self._resp(200, body=self._sdp(direction),
                                     extra=(("Contact", f"<sip:srv@127.0.0.1:{self.server.addr[1]}>"),)), self.peer)

    def close(self) -> None:
        self._stop.set()
        if self._timer is not None:
            self._timer.cancel()
        self._rtp_thread.join(1.0)
        try:
            self._rtp.close()
        except OSError:
            pass

    def wait_state(self, state: str, timeout: float = 3.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.state == state:
                return
            time.sleep(0.005)
        raise AssertionError(f"chamada em '{self.state}', esperado '{state}'")

    def wait_status(self, status: int, timeout: float = 3.0, method: str = "INVITE") -> SipMessage:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for r in list(self.responses):
                if r.status == status and r.cseq[1] == method:
                    return r
            time.sleep(0.005)
        raise AssertionError(f"sem {status} {method}; recebidos {[r.status for r in self.responses]}")

    def wait_rtp(self, n: int = 3, timeout: float = 3.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.rtp_count() >= n:
                return
            time.sleep(0.005)
        raise AssertionError(f"RTP recebido {self.rtp_count()} < {n}")


class FakeSipServer:
    def __init__(self, users: dict[str, str] | None = None, realm: str = "fake", require_auth: bool = True,
                 proxy_auth: bool = False, routes: dict[str, str] | None = None, support_hold: bool = True,
                 name: str = "A", ring_delay: float = 0.1) -> None:
        self.users = dict(users if users is not None else {"1001": "pw"})
        self.realm = realm
        self.require_auth = require_auth
        self.proxy_auth = proxy_auth
        self.routes = dict(DEFAULT_ROUTES)
        self.routes.update(routes or {})
        self.support_hold = support_hold
        self.name = name
        self.ring_delay = ring_delay
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.settimeout(0.05)
        self.addr: tuple[str, int] = self._sock.getsockname()
        self.received: list[SipMessage] = []
        self.received_from: list[tuple[SipMessage, tuple[str, int]]] = []
        self.sent: list[SipMessage] = []
        self.registrations: dict[str, tuple[tuple[str, int], int]] = {}
        self.register_contacts: dict[str, str] = {}
        self.register_log: list[dict] = []
        self.calls: dict[str, FakeCall] = {}
        self.invite_sdps: list[dict] = []
        self.digest_ok = 0
        self.digest_bad = 0
        self.digest_mismatch: list[str] = []      # domain.digest != cálculo independente
        self.auth_headers: list[str] = []         # valores crus de Authorization/Proxy-Authorization recebidos
        self.passwords_seen: list[str] = []
        self._nonces: set[str] = set()
        self._drop: dict[str, int] = {}
        self._reject_reinvite: deque[int] = deque()
        self._491_once = False
        self.challenge_invites = 0
        self.refer_response: int = 202            # status devolvido ao REFER (0 = não responde)
        self.refer_challenge = 0                  # quantos REFER sem credencial recebem 401/407
        self.refers: list[SipMessage] = []        # REFER recebidos (inclui os reenviados com credencial)
        self._seen: dict[tuple[str, str], SipMessage | None] = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"fake-sip-{name}")

    # ------------------------------------------------------------ ciclo de vida
    def start(self) -> "FakeSipServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(1.0)
        for c in list(self.calls.values()):
            c.close()
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> "FakeSipServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    # ------------------------------------------------------------ controles de falha
    def drop_next(self, method: str, n: int = 1) -> None:
        with self._lock:
            self._drop[method.upper()] = self._drop.get(method.upper(), 0) + n

    def reject_next_reinvite(self, code: int = 488, n: int = 1) -> None:
        for _ in range(n):
            self._reject_reinvite.append(code)

    def respond_491_once(self) -> None:
        self._491_once = True

    # ------------------------------------------------------------ consultas
    def requests(self, method: str) -> list[SipMessage]:
        with self._lock:
            return [m for m in self.received if m.is_request and m.method == method]

    def wait_for(self, method: str, count: int = 1, timeout: float = 3.0, pred=None) -> SipMessage:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                ms = [m for m in self.received if m.is_request and m.method == method and (pred is None or pred(m))]
            if len(ms) >= count:
                return ms[count - 1]
            time.sleep(0.005)
        got = [(m.method or m.status) for m in self.received]
        raise AssertionError(f"servidor {self.name}: sem {method} #{count}; recebido {got}")

    def wait_registered(self, user: str = "1001", timeout: float = 3.0) -> tuple[tuple[str, int], int]:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if user in self.registrations:
                return self.registrations[user]
            time.sleep(0.005)
        raise AssertionError(f"{user} não registrou em {self.name}")

    def call_for(self, sip_call_id: str) -> FakeCall:
        return self.calls[sip_call_id]

    def wait_call(self, to_user: str | None = None, timeout: float = 3.0, nth: int = 0) -> FakeCall:
        """Primeira (ou n-ésima) chamada UAS (originada pelo cliente), opcionalmente filtrando o destino."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                cs = [c for c in self.calls.values() if c.role == "uas" and c.invite is not None
                      and (to_user is None or f"sip:{to_user}@" in (c.invite.uri or ""))]
            if len(cs) > nth:
                return cs[nth]
            time.sleep(0.005)
        raise AssertionError(f"servidor {self.name}: nenhuma chamada recebida (destino {to_user})")

    # ------------------------------------------------------------ envio
    def _send(self, msg: SipMessage | bytes, addr: tuple[str, int]) -> None:
        raw = msg.serialize() if isinstance(msg, SipMessage) else msg
        if isinstance(msg, SipMessage):
            with self._lock:
                self.sent.append(msg)
        try:
            self._sock.sendto(raw, addr)
        except OSError:
            pass

    def _resp(self, req: SipMessage, status: int, *, tag: str | None = None, body: bytes = b"",
              extra: tuple = ()) -> SipMessage:
        r = SipMessage(status=status, reason=REASONS.get(status, ""))
        for v in req.get_all("Via"):
            r.add("Via", v)
        r.add("From", req.get("From") or "")
        to = req.get("To") or ""
        if tag and "tag=" not in to.lower():
            to += f";tag={tag}"
        r.add("To", to)
        r.add("Call-ID", req.call_id)
        r.add("CSeq", req.get("CSeq") or "")
        for k, v in extra:
            r.add(k, v)
        if body:
            r.add("Content-Type", "application/sdp")
            r.body = body
        return r

    # ------------------------------------------------------------ laço
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                msg = parse_message(data)
            except Exception:
                continue
            with self._lock:
                self.received.append(msg)
                self.received_from.append((msg, addr))
            try:
                if msg.is_response:
                    self._on_response(msg, addr)
                else:
                    self._on_request(msg, addr)
            except Exception:  # um bug do fake não pode passar em silêncio
                import traceback

                traceback.print_exc()

    # ------------------------------------------------------------ requisições
    def _on_request(self, m: SipMessage, addr: tuple[str, int]) -> None:
        meth = m.method
        with self._lock:
            n = self._drop.get(meth, 0)
            if n > 0:
                self._drop[meth] = n - 1
                return
        key = (m.branch, meth)
        if m.branch and meth != "ACK":
            if key in self._seen:  # retransmissão: reenvia a última resposta
                last = self._seen[key]
                if last is not None:
                    self._send(last, addr)
                return
            self._seen[key] = None
        if meth == "REGISTER":
            self._on_register(m, addr)
        elif meth == "OPTIONS":
            self._reply(m, addr, self._resp(m, 200, tag="opt", extra=(("Allow", "INVITE, ACK, BYE, CANCEL, OPTIONS"),)))
        elif meth == "INVITE":
            self._on_invite(m, addr)
        elif meth == "ACK":
            c = self.calls.get(m.call_id)
            if c is not None:
                c.acks += 1
                if c.state == "answered":
                    c.state = "confirmed"
        elif meth == "BYE":
            c = self.calls.get(m.call_id)
            self._reply(m, addr, self._resp(m, 200 if c else 481))
            if c is not None:
                c.byes_received += 1
                c.state = "ended"
        elif meth == "CANCEL":
            self._on_cancel(m, addr)
        elif meth == "REFER":
            self._on_refer(m, addr)
        else:
            self._reply(m, addr, self._resp(m, 405))

    def _on_refer(self, m: SipMessage, addr: tuple[str, int]) -> None:
        c = self.calls.get(m.call_id)
        with self._lock:
            self.refers.append(m)
        if c is None:
            self._reply(m, addr, self._resp(m, 481))
            return
        hdr = "Proxy-Authorization" if self.proxy_auth else "Authorization"
        if self.refer_challenge > 0 and not m.get(hdr):
            self.refer_challenge -= 1
            self._challenge(m, addr)
            return
        if self.refer_challenge >= 0 and m.get(hdr) and self.users and not self._check_auth(m):
            self._challenge(m, addr)
            return
        if not self.refer_response:
            return  # sem resposta: o cliente deve estourar o timer F
        self._reply(m, addr, self._resp(m, self.refer_response, tag=c.local_tag))

    def _reply(self, req: SipMessage, addr: tuple[str, int], resp: SipMessage) -> None:
        self._seen[(req.branch, req.method)] = resp
        self._send(resp, addr)

    # ------------------------------------------------------------ digest
    def _challenge(self, m: SipMessage, addr: tuple[str, int], *, stale: bool = False) -> None:
        nonce = uuid.uuid4().hex[:16]
        self._nonces.add(nonce)
        hdr = "Proxy-Authenticate" if self.proxy_auth else "WWW-Authenticate"
        code = 407 if self.proxy_auth else 401
        val = f'Digest realm="{self.realm}", nonce="{nonce}", algorithm=MD5, qop="auth"' + (", stale=true" if stale else "")
        self._reply(m, addr, self._resp(m, code, tag=_tag(), extra=((hdr, val),)))

    def _check_auth(self, m: SipMessage) -> bool:
        hdr = "Proxy-Authorization" if self.proxy_auth else "Authorization"
        raw = m.get(hdr)
        if not raw:
            return False
        with self._lock:
            self.auth_headers.append(raw)
        p = sd_digest.parse_auth_params(raw)
        user = p.get("username", "")
        pw = self.users.get(user)
        if pw is None or p.get("nonce") not in self._nonces:
            self.digest_bad += 1
            return False
        kw = dict(username=user, realm=self.realm, password=pw, method=m.method, uri=p.get("uri", ""),
                  nonce=p["nonce"], qop=p.get("qop"), nc=p.get("nc", "00000001"), cnonce=p.get("cnonce", ""))
        mine = sd_digest.compute_response(**kw)
        indep = independent_digest(user, self.realm, pw, m.method, p.get("uri", ""), p["nonce"], p.get("nc", "00000001"),
                                   p.get("cnonce", ""), p.get("qop"))
        if mine != indep:
            self.digest_mismatch.append(f"{m.method}: domain={mine} independente={indep}")
        if p.get("response") == indep:
            self.digest_ok += 1
            return True
        self.digest_bad += 1
        return False

    # ------------------------------------------------------------ REGISTER
    def _on_register(self, m: SipMessage, addr: tuple[str, int]) -> None:
        user = parse_name_addr(m.get("To") or m.get("From") or "").uri.user
        if self.require_auth:
            if not self._check_auth(m):
                self.register_log.append({"user": user, "auth": bool(m.get("Authorization") or m.get("Proxy-Authorization")),
                                          "result": "challenge"})
                self._challenge(m, addr)
                return
        expires = m.get("Expires")
        contact = m.get("Contact") or ""
        exp = int(expires) if expires and expires.isdigit() else 3600
        mm = re.search(r"expires=(\d+)", contact)
        if mm:
            exp = int(mm.group(1))
        with self._lock:
            if exp == 0:
                self.registrations.pop(user, None)
            else:
                self.registrations[user] = (addr, exp)
                self.register_contacts[user] = contact
        self.register_log.append({"user": user, "auth": bool(m.get("Authorization") or m.get("Proxy-Authorization")),
                                  "result": "ok", "expires": exp, "contact": contact})
        base = contact.split(";")[0].strip()
        self._reply(m, addr, self._resp(m, 200, tag=_tag(), extra=(("Contact", f"{base};expires={exp}"),
                                                                    ("Expires", str(exp)))))

    # ------------------------------------------------------------ INVITE (UAS)
    def _on_invite(self, m: SipMessage, addr: tuple[str, int]) -> None:
        existing = self.calls.get(m.call_id)
        to_tag = parse_name_addr(m.get("To") or "").tag
        if existing is not None and to_tag:
            self._on_reinvite(existing, m, addr)
            return
        if self.challenge_invites > 0 and not (m.get("Authorization") or m.get("Proxy-Authorization")):
            self.challenge_invites -= 1
            self._challenge(m, addr)
            return
        if self.challenge_invites >= 0 and (m.get("Authorization") or m.get("Proxy-Authorization")) \
                and self.users and not self._check_auth(m):
            self._challenge(m, addr)
            return
        target = parse_name_addr(f"<{m.uri}>").uri.user
        route = self.routes.get(target, "answer")
        call = FakeCall(self, "uas", m.call_id)
        call.invite = m
        call.invite_branch = m.branch
        call.peer = addr
        frm = parse_name_addr(m.get("From") or "")
        call.remote_tag = frm.tag or ""
        call.local_hdr = f"{(m.get('To') or '').split(';tag=')[0]};tag={call.local_tag}"
        call.remote_hdr = m.get("From") or ""
        contact = m.get("Contact")
        call.remote_target = parse_name_addr(contact.split(",")[0]).uri.__str__() if contact else m.uri
        info = call.note_offer(m)
        if info is not None:
            with self._lock:
                self.invite_sdps.append({"call_id": m.call_id, **info})
        with self._lock:
            self.calls[m.call_id] = call
        self._send(self._resp(m, 100), addr)
        contact_hdr = ("Contact", f"<sip:srv@127.0.0.1:{self.addr[1]}>")
        if route == "busy":
            call.state = "busy"
            self._reply(m, addr, self._resp(m, 486, tag=call.local_tag))
            return
        if route == "not_found":
            call.state = "failed"
            self._reply(m, addr, self._resp(m, 404, tag=call.local_tag))
            return
        if route == "early_media_then_answer":
            call.state = "early"
            self._send(self._resp(m, 183, tag=call.local_tag, body=call._sdp("sendrecv"), extra=(contact_hdr,)), addr)
        else:
            call.state = "ringing"
            self._send(self._resp(m, 180, tag=call.local_tag, extra=(contact_hdr,)), addr)
        if route == "answer":
            call.answer()
        elif route in ("ring_then_answer", "early_media_then_answer"):
            t = threading.Timer(self.ring_delay, call.answer)
            t.daemon = True
            call._timer = t
            t.start()
        # no_answer: toca até o teste chamar call.answer() ou o cliente cancelar

    def _on_cancel(self, m: SipMessage, addr: tuple[str, int]) -> None:
        c = self.calls.get(m.call_id)
        if c is None or c.invite is None:
            self._reply(m, addr, self._resp(m, 481))
            return
        self._reply(m, addr, self._resp(m, 200))
        if c.state in ("ringing", "early"):
            if c._timer is not None:
                c._timer.cancel()
            c.state = "cancelled"
            self._send(self._resp(c.invite, 487, tag=c.local_tag), c.peer)

    def _on_reinvite(self, c: FakeCall, m: SipMessage, addr: tuple[str, int]) -> None:
        if self._491_once:
            self._491_once = False
            self._reply(m, addr, self._resp(m, 491, tag=c.local_tag))
            return
        if self._reject_reinvite:
            code = self._reject_reinvite.popleft()
            self._reply(m, addr, self._resp(m, code, tag=c.local_tag))
            return
        if self.challenge_invites > 0 and not (m.get("Authorization") or m.get("Proxy-Authorization")):
            self.challenge_invites -= 1
            self._challenge(m, addr)
            return
        info = c.note_offer(m)
        offered = info["direction"] if info else "sendrecv"
        if self.support_hold:
            ans = {"sendonly": "recvonly", "inactive": "inactive", "recvonly": "sendonly"}.get(offered, "sendrecv")
        else:
            ans = "sendrecv"
        if m.get("Contact"):
            c.remote_target = str(parse_name_addr(m.get("Contact").split(",")[0]).uri)
        self._reply(m, addr, self._resp(m, 200, tag=c.local_tag, body=c._sdp(ans),
                                        extra=(("Contact", f"<sip:srv@127.0.0.1:{self.addr[1]}>"),)))

    # ------------------------------------------------------------ chamada de entrada (servidor -> cliente)
    def send_invite_to(self, addr: tuple[str, int], from_user: str = "2000", to_user: str = "1001",
                       with_sdp: bool = True, display: str = "Caller") -> FakeCall:
        cid = uuid.uuid4().hex + "@fake"
        c = FakeCall(self, "uac", cid)
        c.peer = addr
        branch = "z9hG4bK" + uuid.uuid4().hex[:12]
        c.local_hdr = f'"{display}" <sip:{from_user}@127.0.0.1>;tag={c.local_tag}'
        c.remote_hdr = f"<sip:{to_user}@127.0.0.1>"
        c.remote_target = f"sip:{to_user}@127.0.0.1:{addr[1]}"
        m = SipMessage(method="INVITE", uri=f"sip:{to_user}@127.0.0.1:{addr[1]}")
        m.add("Via", f"SIP/2.0/UDP 127.0.0.1:{self.addr[1]};branch={branch}")
        m.add("Max-Forwards", "70")
        m.add("From", c.local_hdr)
        m.add("To", c.remote_hdr)
        m.add("Call-ID", cid)
        m.add("CSeq", "1 INVITE")
        c.cseq = 1
        m.add("Contact", f"<sip:{from_user}@127.0.0.1:{self.addr[1]}>")
        if with_sdp:
            m.add("Content-Type", "application/sdp")
            m.body = c._sdp("sendrecv")
            c.remote_rtp_addr = None
        c.invite = m
        c.invite_branch = branch
        c.state = "calling"
        with self._lock:
            self.calls[cid] = c
        self._send(m, addr)
        return c

    # ------------------------------------------------------------ respostas do cliente a requisições nossas
    def _on_response(self, r: SipMessage, addr: tuple[str, int]) -> None:
        c = self.calls.get(r.call_id)
        if c is None:
            return
        c.responses.append(r)
        method = r.cseq[1]
        if method == "INVITE":
            if c.role == "uac" and c.invite is not None and r.cseq[0] == c.invite.cseq[0]:
                to = parse_name_addr(r.get("To") or "")
                if to.tag:
                    c.remote_tag = to.tag
                    c.remote_hdr = r.get("To")
                contact = r.get("Contact")
                if contact:
                    c.remote_target = str(parse_name_addr(contact.split(",")[0]).uri)
                if r.status == 180:
                    c.state = "ringing"
                elif r.status < 200:
                    pass
                elif r.status < 300:
                    c.state = "confirmed"
                    c.note_offer(r)
                    self._ack(c, r, addr)
                else:
                    c.state = "busy" if r.status == 486 else ("cancelled" if r.status == 487 else "failed")
                    self._ack(c, r, addr)
            elif r.status >= 200:  # re-INVITE nosso
                c.reinvite_results.append(r.status)
                if r.status < 300:
                    c.note_offer(r)
                self._ack(c, r, addr)
        elif method == "BYE":
            if r.status >= 200:
                c.state = "ended"

    def _ack(self, c: FakeCall, r: SipMessage, addr: tuple[str, int]) -> None:
        ack = SipMessage(method="ACK", uri=c.remote_target or f"sip:x@{addr[0]}:{addr[1]}")
        ack.add("Via", f"SIP/2.0/UDP 127.0.0.1:{self.addr[1]};branch=z9hG4bK{uuid.uuid4().hex[:12]}")
        ack.add("Max-Forwards", "70")
        ack.add("From", c.local_hdr)
        ack.add("To", r.get("To") or c.remote_hdr)
        ack.add("Call-ID", c.sip_call_id)
        ack.add("CSeq", f"{r.cseq[0]} ACK")
        self._send(ack, addr)
