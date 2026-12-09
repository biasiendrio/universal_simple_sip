"""``AccountRuntime``: conta + transporte + registrar + diálogos (spec v2, §4.3).

Um socket UDP por conta. Toda a lógica roda no reator; só ``_on_raw`` (callback do transporte)
é chamado de outra thread e apenas enfileira o datagrama via ``post_datagram``.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from typing import Any

from softphone.config.models import NETWORK_FIELDS, Account
from softphone.core.call_session import CallEnv, CallSession
from softphone.core.events import RegistrationChanged
from softphone.core.registrar import RegistrationManager
from softphone.core.transactions import SipEndpoint, TransactionLayer, build_request, build_response
from softphone.core.transport import Addr, AddressInUse, Transport, TransportError
from softphone.domain.enums import CallState, Direction, RegState
from softphone.domain.sip_message import SipMessage, new_call_id, new_tag
from softphone.domain.sip_uri import parse_name_addr

__all__ = ["AccountRuntime", "account_label", "network_changed"]

log = logging.getLogger("softphone.runtime")

ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS"
KEEPALIVE_FAILURES = 3


def account_label(a: Account) -> str:
    return a.label or f"{a.username}@{a.domain or a.server}"


def network_changed(old: Account, new: Account) -> bool:
    return any(getattr(old, f) != getattr(new, f) for f in NETWORK_FIELDS)


class AccountRuntime:
    def __init__(self, account: Account, password: str | None, *, env: CallEnv, manager: Any,
                 transport_factory: Callable[[Account], Transport],
                 post_datagram: Callable[[str, bytes, Addr], None],
                 sink: Callable[[Any], None]) -> None:
        self.account = copy.copy(account)
        self.account.password = None
        self.password = password
        self.env = env
        self.manager = manager
        self.transport_factory = transport_factory
        self.post_datagram = post_datagram
        self.sink = sink
        self.transport: Transport | None = None
        self.layer: TransactionLayer | None = None
        self.endpoint: SipEndpoint | None = None
        self.registrar: RegistrationManager | None = None
        self.dialogs: dict[str, CallSession] = {}
        self.reg_state = RegState.UNREGISTERED
        self.reg_code: int | None = None
        self.reg_reason = ""
        self._ka_timer = None
        self._ka_fail = 0
        self._ka_call_id = ""
        self._ka_cseq = 0
        self._ka_tag = new_tag()
        self._closing = False
        # False: ``open()`` só abre o socket (sem REGISTER). O serviço ajusta no registro único.
        self.register_on_open = True

    # ------------------------------------------------------------------ propriedades
    @property
    def id(self) -> str:
        return self.account.id

    @property
    def label(self) -> str:
        return account_label(self.account)

    @property
    def enabled(self) -> bool:
        return self.account.enabled

    @property
    def is_open(self) -> bool:
        return self.transport is not None

    @property
    def active_calls(self) -> int:
        return sum(1 for s in self.dialogs.values() if not s.is_ended)

    def _ev(self, text: str) -> None:
        self.env.tracer.event(text, self.id)

    # ------------------------------------------------------------------ ciclo de vida
    def open(self, register: bool | None = None) -> bool:
        """Abre o socket e, se ``register`` (padrão: ``register_on_open``), inicia o registro. Só com conta habilitada."""
        self._closing = False
        if not self.account.enabled:
            return False
        if self.transport is not None:
            return True
        transport = self.transport_factory(self.account)
        try:
            transport.start(lambda data, addr: self.post_datagram(self.id, data, addr))
        except AddressInUse:
            self._reg_sink(RegistrationChanged(self.id, RegState.FAILED, None, "porta em uso"))
            return False
        except (TransportError, OSError) as exc:
            self._reg_sink(RegistrationChanged(self.id, RegState.FAILED, None, f"erro de rede: {exc}"))
            return False
        self.transport = transport
        self.layer = TransactionLayer(transport, self.env.scheduler, self.env.timers, tracer=self.env.tracer,
                                      account_id=self.id, on_send_error=self._send_error)
        self.layer.on_request = self._on_request
        self.layer.on_stray_response = self._on_stray_response
        self.endpoint = SipEndpoint(transport, self.account)
        self.layer.endpoint = self.endpoint
        self.registrar = RegistrationManager(transport, self.env.scheduler, self.account, self._reg_sink, self.env.timers,
                                             layer=self.layer, endpoint=self.endpoint, password=self.password,
                                             user_agent=self.env.user_agent, tracer=self.env.tracer)
        self._ev(f"socket UDP aberto em {transport.local_addr[0]}:{transport.local_addr[1]}")
        if self.register_on_open if register is None else register:
            self.registrar.register()
        return True

    def handle_datagram(self, data: bytes, addr: Addr) -> None:
        if self.layer is not None:
            self.layer.on_datagram(data, addr)

    def close(self, on_done: Callable[[], None] | None = None, timeout: float = 2.0, force: bool = False) -> None:
        """unREGISTER (melhor esforço, até ``timeout``) e fecha o socket. ``force``: fecha já, sem unREGISTER."""
        if self.transport is None:
            self._reg_state_reset()
            if on_done:
                on_done()
            return
        self._closing = True
        self._cancel_keepalive()
        finished = {"done": False}

        def finalize() -> None:
            if finished["done"]:
                return
            finished["done"] = True
            for s in list(self.dialogs.values()):
                s.shutdown()
            if self.registrar:
                self.registrar.close()
            if self.layer:
                self.layer.close()
            if self.transport:
                self.transport.stop()
            self.transport = self.layer = self.endpoint = self.registrar = None
            self._reg_state_reset()
            if on_done:
                on_done()

        if not force and self.registrar is not None and self.registrar.state in (RegState.REGISTERED, RegState.REGISTERING, RegState.UNREGISTERING):
            self.env.scheduler.call_later(timeout, finalize, "close-timeout")
            self.registrar.unregister(finalize)
        else:
            finalize()

    def _reg_state_reset(self) -> None:
        if self.reg_state is not RegState.UNREGISTERED:
            self._reg_sink(RegistrationChanged(self.id, RegState.UNREGISTERED, None, ""))

    def register(self) -> None:
        if not self.account.enabled:
            return
        if self.transport is None:
            self.open(register=True)
        elif self.registrar is not None:
            self.registrar.register()

    def unregister(self, on_done: Callable[[], None] | None = None) -> None:
        if self.registrar is not None:
            self._cancel_keepalive()
            self.registrar.unregister(on_done)
        elif on_done:
            on_done()

    def update_account(self, new: Account, password: str | None) -> None:
        """Aplica uma conta alterada. Reabre o socket só se um campo de rede mudou."""
        old = self.account
        self.account = copy.copy(new)
        self.account.password = None
        self.password = password
        if self.endpoint is not None:
            self.endpoint.account = self.account
        if self.registrar is not None:
            self.registrar.update_account(self.account, password)
        if network_changed(old, self.account):
            self.close(on_done=self.open if self.account.enabled else None, timeout=1.0)
        elif self.registrar is not None and (old.register_expires != self.account.register_expires):
            self.registrar.register()
        if old.keepalive_s != self.account.keepalive_s:
            self._cancel_keepalive()
            if self.reg_state is RegState.REGISTERED:
                self._schedule_keepalive()

    # ------------------------------------------------------------------ diálogos
    def add_dialog(self, sip_call_id: str, session: CallSession) -> None:
        if sip_call_id:
            self.dialogs[sip_call_id] = session

    def remove_dialog(self, sip_call_id: str, session: CallSession | None = None) -> None:
        cur = self.dialogs.get(sip_call_id)
        if cur is not None and (session is None or cur is session):
            del self.dialogs[sip_call_id]

    def create_session(self, call_id: str, direction: Direction) -> CallSession:
        return CallSession(self.env, self, self.manager, call_id, direction)

    # ------------------------------------------------------------------ recepção
    def _send_error(self, exc: Exception) -> None:
        if self.registrar is not None and self.reg_state in (RegState.REGISTERED, RegState.REGISTERING):
            self.registrar.network_down("rede indisponível")

    def _to_tag(self, req: SipMessage) -> str:
        try:
            return parse_name_addr(req.get("To") or "").tag or ""
        except ValueError:
            return ""

    def _on_request(self, req: SipMessage, addr: Addr, st: Any) -> None:
        m = req.method
        sess = self.dialogs.get(req.call_id)
        to_tag = self._to_tag(req)
        ua = self.env.user_agent
        if m == "ACK":
            if sess is not None:
                sess.on_request(req, None, addr)
            return
        if st is None:
            return
        if m == "INVITE" and not to_tag:
            self.manager.on_new_invite(self, req, st, addr)
            return
        if m == "OPTIONS" and sess is None:
            st.respond(build_response(req, 200, extra=[("Allow", ALLOW)], user_agent=ua))
            return
        if m == "CANCEL":
            if sess is not None:
                sess.on_request(req, st, addr)
            else:
                st.respond(build_response(req, 481, user_agent=ua))
            return
        if sess is not None:
            if to_tag and to_tag != sess.local_tag:
                st.respond(build_response(req, 481, user_agent=ua))
                return
            sess.on_request(req, st, addr)
            return
        if m in ("BYE", "INFO", "UPDATE", "NOTIFY", "INVITE", "PRACK", "REFER", "MESSAGE"):
            st.respond(build_response(req, 481, user_agent=ua))
        else:
            st.respond(build_response(req, 405, extra=[("Allow", ALLOW)], user_agent=ua))

    def _on_stray_response(self, resp: SipMessage, addr: Addr) -> None:
        sess = self.dialogs.get(resp.call_id)
        if sess is not None:
            sess.on_response(resp, addr)

    # ------------------------------------------------------------------ registro / keep-alive
    def _reg_sink(self, ev: RegistrationChanged) -> None:
        self.reg_state, self.reg_code, self.reg_reason = ev.state, ev.code, ev.reason
        if ev.state is RegState.REGISTERED:
            self._ka_fail = 0
            self._schedule_keepalive()
        elif ev.state in (RegState.FAILED, RegState.UNREGISTERED, RegState.UNREGISTERING):
            self._cancel_keepalive()
        self.sink(ev)

    def _cancel_keepalive(self) -> None:
        if self._ka_timer is not None:
            self._ka_timer.cancel()
            self._ka_timer = None

    def _schedule_keepalive(self) -> None:
        self._cancel_keepalive()
        ka = self.account.keepalive_s
        if ka and ka > 0 and not self._closing:
            self._ka_timer = self.env.scheduler.call_later(ka, self._keepalive, "keepalive")

    def _keepalive(self) -> None:
        self._ka_timer = None
        ep, layer = self.endpoint, self.layer
        if self._closing or ep is None or layer is None or ep.server_addr is None or self.reg_state is not RegState.REGISTERED:
            return
        if not self._ka_call_id:
            self._ka_call_id = new_call_id(ep.local_ip)
        self._ka_cseq += 1
        req = build_request("OPTIONS", ep.registrar_uri, via=ep.via(), from_=f"<{ep.aor}>;tag={self._ka_tag}",
                            to=f"<{ep.registrar_uri}>", call_id=self._ka_call_id, cseq=self._ka_cseq,
                            contact=ep.contact_uri, user_agent=self.env.user_agent, extra=[("Allow", ALLOW)])
        layer.send_request(req, ep.server_addr, self._on_ka_response, self._on_ka_timeout)
        self._schedule_keepalive()

    def _on_ka_response(self, resp: SipMessage) -> None:
        if resp.status >= 200:
            self._ka_fail = 0

    def _on_ka_timeout(self) -> None:
        self._ka_fail += 1
        self._ev(f"keep-alive sem resposta ({self._ka_fail}/{KEEPALIVE_FAILURES})")
        if self._ka_fail >= KEEPALIVE_FAILURES and self.registrar is not None:
            self._ka_fail = 0
            self.registrar.refresh_now(f"{KEEPALIVE_FAILURES} falhas de keep-alive")
