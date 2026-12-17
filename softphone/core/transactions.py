"""Camada de transações SIP (RFC 3261 §17) sobre um ``Transport`` e o ``Scheduler``.

Também reúne os construtores de mensagens (``build_request``/``build_response``) e o
``SipEndpoint`` (identidade de rede resolvida de uma conta), usados por registrar e sessões.

Roda inteira na thread do reator; não usa socket (só o ``Transport``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from typing import Any, Protocol

from softphone.core.scheduler import Scheduler, SipTimers, Timer
from softphone.core.transport import Addr, ResolveError, Transport, TransportError
from softphone.domain.sip_message import (
    REASONS,
    SipMessage,
    SipParseError,
    new_branch,
    parse_message,
)

__all__ = ["TransactionLayer", "ClientTransaction", "ServerTransaction", "SipEndpoint", "build_request",
           "build_response", "TracerLike", "DISPATCH_NEW", "NO_TRACER"]

log = logging.getLogger("softphone.transactions")

DISPATCH_NEW = "new"


class TracerLike(Protocol):
    def message(self, direction: str, account_id: str, local: Addr | None, remote: Addr, raw: bytes) -> None: ...

    def event(self, text: str, account_id: str = "", call_id: str = "") -> None: ...


class _NoTracer:
    def message(self, direction, account_id, local, remote, raw) -> None:  # noqa: D401
        pass

    def event(self, text, account_id="", call_id="") -> None:
        pass


NO_TRACER = _NoTracer()


# --------------------------------------------------------------------------- endpoint
class SipEndpoint:
    """Identidade de rede de uma conta: servidor resolvido, IP local, Contact e Via."""

    def __init__(self, transport: Transport, account: Any) -> None:
        self.transport = transport
        self.account = account
        self.server_addr: Addr | None = None
        self.local_ip: str = transport.local_addr[0]

    # conta
    @property
    def domain(self) -> str:
        a = self.account
        return (a.domain or a.server or "").strip()

    @property
    def server_host(self) -> str:
        a = self.account
        return (a.server or a.domain or "").strip()

    @property
    def local_port(self) -> int:
        return self.transport.local_addr[1]

    @property
    def aor(self) -> str:
        return f"sip:{self.account.username}@{self.domain}"

    @property
    def registrar_uri(self) -> str:
        return f"sip:{self.domain}"

    @property
    def proto(self) -> str:
        return (getattr(self.transport, "via_proto", "UDP") or "UDP").upper()

    @property
    def invalid_host(self) -> str:
        """Host estável por conta para Via/Contact em WebSocket (RFC 7118 §5): ``<id>.invalid``."""
        label = re.sub(r"[^a-z0-9-]+", "-", str(getattr(self.account, "id", "") or "ua").lower()).strip("-") or "ua"
        return f"{label}.invalid"

    @property
    def contact_uri(self) -> str:
        if self.proto in ("WS", "WSS"):
            return f"sip:{self.account.username}@{self.invalid_host};transport=ws"
        return f"sip:{self.account.username}@{self.local_ip}:{self.local_port};transport=udp"

    @property
    def auth_user(self) -> str:
        return self.account.auth_user or self.account.username

    def resolve(self) -> Addr:
        """Resolve o servidor e descobre o IP local. Levanta ``ResolveError``."""
        host = self.server_host
        try:
            addr = self.transport.resolve(host, int(self.account.port))
        except ResolveError:
            self.server_addr = None
            raise
        self.server_addr = addr
        self.local_ip = self.transport.local_ip_for(addr)
        return addr

    def via(self, branch: str | None = None) -> str:
        if self.proto in ("WS", "WSS"):
            return f"SIP/2.0/{self.proto} {self.invalid_host};branch={branch or new_branch()}"
        return f"SIP/2.0/UDP {self.local_ip}:{self.local_port};rport;branch={branch or new_branch()}"

    def resolve_uri_host(self, host: str, port: int | None) -> Addr:
        """Resolve o próximo salto de um Route/Contact; cai no servidor da conta se falhar."""
        try:
            return self.transport.resolve(host, port or 5060)
        except ResolveError:
            if self.server_addr is not None:
                return self.server_addr
            raise


# --------------------------------------------------------------------------- builders
def build_request(method: str, uri: str, *, via: str, from_: str, to: str, call_id: str, cseq: int,
                  contact: str | None = None, routes: Iterable[str] = (), user_agent: str = "",
                  extra: Iterable[tuple[str, str]] = (), body: bytes = b"", content_type: str | None = None) -> SipMessage:
    m = SipMessage(method=method, uri=uri)
    m.add("Via", via)
    m.add("Max-Forwards", "70")
    for r in routes:
        m.add("Route", r)
    m.add("From", from_)
    m.add("To", to)
    m.add("Call-ID", call_id)
    m.add("CSeq", f"{cseq} {method}")
    if contact:
        m.add("Contact", f"<{contact}>")
    if user_agent:
        m.add("User-Agent", user_agent)
    for k, v in extra:
        m.add(k, v)
    if body:
        m.add("Content-Type", content_type or "application/sdp")
        m.body = body
    return m


def build_response(req: SipMessage, status: int, *, to_tag: str | None = None, reason: str | None = None,
                   contact: str | None = None, extra: Iterable[tuple[str, str]] = (), body: bytes = b"",
                   content_type: str | None = None, record_route: bool = False, user_agent: str = "") -> SipMessage:
    r = SipMessage(status=status, reason=reason or REASONS.get(status, ""))
    for v in req.get_all("Via"):
        r.add("Via", v)
    if record_route:
        for rr in req.get_all("Record-Route"):
            r.add("Record-Route", rr)
    r.add("From", req.get("From") or "")
    to = req.get("To") or ""
    if to_tag and "tag=" not in to.lower():
        to = f"{to};tag={to_tag}"
    r.add("To", to)
    r.add("Call-ID", req.call_id)
    r.add("CSeq", req.get("CSeq") or "")
    if contact:
        r.add("Contact", f"<{contact}>")
    if user_agent:
        r.add("Server", user_agent)
    for k, v in extra:
        r.add(k, v)
    if body:
        r.add("Content-Type", content_type or "application/sdp")
        r.body = body
    return r


# --------------------------------------------------------------------------- layer
class ClientTransaction:
    def __init__(self, layer: "TransactionLayer", request: SipMessage, addr: Addr,
                 on_response: Callable[[SipMessage], None], on_timeout: Callable[[], None] | None) -> None:
        self.layer = layer
        self.request = request
        self.addr = addr
        self.on_response = on_response
        self.on_timeout = on_timeout
        self.method = request.method
        self.is_invite = request.method == "INVITE"
        self.branch = request.branch
        self.key = (self.branch, self.method)
        self.state = "calling" if self.is_invite else "trying"
        self._raw = request.serialize()
        self._timers: list[Timer] = []
        self._retx = 0
        self._interval = layer.timers.t1
        self._retx_timer: Timer | None = None
        self.last_response: SipMessage | None = None
        self.provisional_seen = False

    # ---- ciclo de vida
    def start(self) -> None:
        L = self.layer
        L.client[self.key] = self
        L.send_raw(self._raw, self.addr)
        if not L.reliable:  # transporte confiável: sem retransmissão (timers A/E); B/F continuam
            self._schedule_retx()
        self._timers.append(L.scheduler.call_later(64 * L.timers.t1, self._on_timeout, f"timeout-{self.method}"))

    def _schedule_retx(self) -> None:
        if self._retx_timer:
            self._retx_timer.cancel()
        self._retx_timer = self.layer.scheduler.call_later(self._interval, self._retransmit, f"retx-{self.method}")

    def _retransmit(self) -> None:
        if self.state not in ("calling", "trying", "proceeding") or (self.is_invite and self.state == "proceeding"):
            return
        L = self.layer
        self._retx += 1
        L.tracer.event(f"retransmit #{self._retx} {self.method} T1={self._interval:.3g}s", L.account_id)
        L.send_raw(self._raw, self.addr)
        self._interval = self._interval * 2 if self.is_invite else min(self._interval * 2, L.timers.t2)
        if self.state == "proceeding":  # não-INVITE em proceeding retransmite a cada T2
            self._interval = L.timers.t2
        self._schedule_retx()

    def _on_timeout(self) -> None:
        if self.state in ("completed", "terminated") or (self.is_invite and self.state == "proceeding"):
            return
        L = self.layer
        L.tracer.event(f"timeout {self.method} (64*T1={64 * L.timers.t1:.3g}s)", L.account_id)
        cb = self.on_timeout
        self.terminate()
        if cb:
            cb()

    def terminate(self) -> None:
        self.state = "terminated"
        for t in self._timers:
            t.cancel()
        self._timers.clear()
        if self._retx_timer:
            self._retx_timer.cancel()
        self.layer.client.pop(self.key, None)

    def cancel(self) -> None:
        """Aborta sem chamar callbacks."""
        self.terminate()

    # ---- respostas
    def handle_response(self, resp: SipMessage) -> None:
        code = resp.status
        if self.state in ("completed", "terminated"):
            if self.is_invite and self.state == "completed" and code >= 300:
                self._send_ack(resp)  # final retransmitida: reenvia o ACK
            return
        if code < 200:
            self.provisional_seen = True
            if self.is_invite:
                self.state = "proceeding"
                if self._retx_timer:
                    self._retx_timer.cancel()
                for t in self._timers:  # sem Timer B depois do 1xx (RFC 3261 §17.1.1)
                    t.cancel()
                self._timers.clear()
            else:
                self.state = "proceeding"
                self._interval = self.layer.timers.t2
            self.on_response(resp)
            return
        # final
        self.last_response = resp
        L = self.layer
        for t in self._timers:
            t.cancel()
        self._timers.clear()
        if self._retx_timer:
            self._retx_timer.cancel()
        if self.is_invite:
            if code < 300:
                self.state = "terminated"
                L.client.pop(self.key, None)
            else:
                self.state = "completed"
                self._send_ack(resp)
                if L.reliable:  # timer D = 0
                    self.terminate()
                else:
                    self._timers.append(L.scheduler.call_later(64 * L.timers.t1, self.terminate, "timerD"))
        else:
            self.state = "completed"
            if L.reliable:  # timer K = 0
                self.terminate()
            else:
                self._timers.append(L.scheduler.call_later(L.timers.t4, self.terminate, "timerK"))
        self.on_response(resp)

    def _send_ack(self, resp: SipMessage) -> None:
        req = self.request
        ack = SipMessage(method="ACK", uri=req.uri)
        ack.add("Via", req.get("Via") or "")
        ack.add("Max-Forwards", "70")
        for r in req.get_all("Route"):
            ack.add("Route", r)
        ack.add("From", req.get("From") or "")
        ack.add("To", resp.get("To") or req.get("To") or "")
        ack.add("Call-ID", req.call_id)
        ack.add("CSeq", f"{req.cseq[0]} ACK")
        self.layer.send_raw(ack.serialize(), self.addr)


class ServerTransaction:
    def __init__(self, layer: "TransactionLayer", request: SipMessage, addr: Addr) -> None:
        self.layer = layer
        self.request = request
        self.addr = addr
        self.is_invite = request.method == "INVITE"
        via = request.top_via
        self.key = (request.branch, via.host if via else "", request.method)
        self.state = "proceeding"
        self.last_response: SipMessage | None = None
        self._raw: bytes | None = None
        self._timers: list[Timer] = []
        self._interval = layer.timers.t1
        self._g: Timer | None = None

    def start(self) -> None:
        self.layer.server[self.key] = self

    def respond(self, resp: SipMessage) -> None:
        if self.state in ("terminated",):
            return
        L = self.layer
        self.last_response = resp
        self._raw = resp.serialize()
        L.send_raw(self._raw, self.addr)
        if resp.status < 200:
            return
        for t in self._timers:
            t.cancel()
        self._timers.clear()
        if self._g:
            self._g.cancel()
        if self.is_invite:
            if resp.status < 300:
                # 2xx: retransmissão é responsabilidade da sessão; mantemos o cache p/ INVITEs repetidos
                self.state = "accepted"
                self._timers.append(L.scheduler.call_later(64 * L.timers.t1, self.terminate, "timerL"))
            else:
                self.state = "completed"
                self._interval = L.timers.t1
                if not L.reliable:  # timer G só em transporte não confiável
                    self._g = L.scheduler.call_later(self._interval, self._retransmit_final, "timerG")
                self._timers.append(L.scheduler.call_later(64 * L.timers.t1, self._h_timeout, "timerH"))
        else:
            self.state = "completed"
            if L.reliable:  # timer J = 0
                self.terminate()
            else:
                self._timers.append(L.scheduler.call_later(64 * L.timers.t1, self.terminate, "timerJ"))

    def _retransmit_final(self) -> None:
        if self.state != "completed" or self._raw is None:
            return
        L = self.layer
        L.tracer.event(f"retransmit final {self.last_response.status if self.last_response else ''} (INVITE server)", L.account_id)
        L.send_raw(self._raw, self.addr)
        self._interval = min(self._interval * 2, L.timers.t2)
        self._g = L.scheduler.call_later(self._interval, self._retransmit_final, "timerG")

    def _h_timeout(self) -> None:
        self.terminate()

    def on_retransmit(self) -> None:
        if self.last_response is not None and self._raw is not None:
            self.layer.send_raw(self._raw, self.addr)

    def on_ack(self) -> None:
        if self.state == "completed":
            self.state = "confirmed"
            if self._g:
                self._g.cancel()
            for t in self._timers:
                t.cancel()
            if self.layer.reliable:  # timer I = 0
                self.terminate()
                return
            self._timers = [self.layer.scheduler.call_later(self.layer.timers.t4, self.terminate, "timerI")]

    def terminate(self) -> None:
        self.state = "terminated"
        for t in self._timers:
            t.cancel()
        self._timers.clear()
        if self._g:
            self._g.cancel()
        self.layer.server.pop(self.key, None)


class TransactionLayer:
    def __init__(self, transport: Transport, scheduler: Scheduler, timers: SipTimers | None = None, *,
                 tracer: TracerLike | None = None, account_id: str = "",
                 on_send_error: Callable[[Exception], None] | None = None) -> None:
        self.transport = transport
        self.scheduler = scheduler
        self.timers = timers or SipTimers()
        self.tracer: TracerLike = tracer or NO_TRACER
        self.account_id = account_id
        self.on_send_error = on_send_error
        self.endpoint: SipEndpoint | None = None  # opcional: dá o IP local real ao trace
        self.client: dict[tuple[str, str], ClientTransaction] = {}
        self.server: dict[tuple[str, str, str], ServerTransaction] = {}
        # ganchos do dono (AccountRuntime)
        self.on_request: Callable[[SipMessage, Addr, ServerTransaction | None], None] = lambda r, a, s: None
        self.on_stray_response: Callable[[SipMessage, Addr], None] = lambda r, a: None

    @property
    def reliable(self) -> bool:
        return bool(getattr(self.transport, "reliable", False))

    def _local(self) -> Addr:
        ip, port = self.transport.local_addr
        if self.endpoint is not None and self.endpoint.local_ip:
            ip = self.endpoint.local_ip
        return (ip, port)

    # ---- envio
    def send_raw(self, data: bytes, addr: Addr) -> bool:
        try:
            self.transport.send(data, addr)
        except (TransportError, OSError) as exc:
            self.tracer.event(f"falha de envio para {addr[0]}:{addr[1]}: {exc}", self.account_id)
            if self.on_send_error:
                self.on_send_error(exc)
            return False
        try:
            self.tracer.message("SEND", self.account_id, self._local(), addr, data)
        except Exception:  # o trace nunca derruba o envio
            log.exception("falha no trace")
        return True

    def send_message(self, msg: SipMessage, addr: Addr) -> bool:
        return self.send_raw(msg.serialize(), addr)

    def send_request(self, request: SipMessage, addr: Addr, on_response: Callable[[SipMessage], None],
                     on_timeout: Callable[[], None] | None = None) -> ClientTransaction:
        tx = ClientTransaction(self, request, addr, on_response, on_timeout)
        tx.start()
        return tx

    def new_server_transaction(self, request: SipMessage, addr: Addr) -> ServerTransaction:
        st = ServerTransaction(self, request, addr)
        st.start()
        return st

    # ---- recepção
    def on_datagram(self, data: bytes, addr: Addr) -> None:
        try:
            self.tracer.message("RECV", self.account_id, self._local(), addr, data)
        except Exception:
            log.exception("falha no trace")
        try:
            msg = parse_message(data)
        except SipParseError as exc:
            if data.strip():
                self.tracer.event(f"datagrama descartado de {addr[0]}:{addr[1]}: {exc}", self.account_id)
            return
        if msg.is_response:
            self._on_response(msg, addr)
        else:
            self._on_request(msg, addr)

    def _on_response(self, resp: SipMessage, addr: Addr) -> None:
        try:
            method = resp.cseq[1]
        except SipParseError:
            return
        tx = self.client.get((resp.branch, method))
        if tx is not None:
            tx.handle_response(resp)
        else:
            self.on_stray_response(resp, addr)

    def _on_request(self, req: SipMessage, addr: Addr) -> None:
        via = req.top_via
        host = via.host if via else ""
        if req.method == "ACK":
            st = self.server.get((req.branch, host, "INVITE"))
            if st is not None and st.state in ("completed", "confirmed"):
                st.on_ack()
                return
            self.on_request(req, addr, None)
            return
        key = (req.branch, host, req.method)
        existing = self.server.get(key) if req.branch.startswith("z9hG4bK") else None
        if existing is not None:
            existing.on_retransmit()
            return
        st = self.new_server_transaction(req, addr)
        self.on_request(req, addr, st)

    # ---- encerramento
    def close(self) -> None:
        for tx in list(self.client.values()):
            tx.terminate()
        for st in list(self.server.values()):
            st.terminate()
