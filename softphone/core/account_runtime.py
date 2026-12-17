"""``AccountRuntime``: conta + transporte + registrar + diálogos (spec v2, §4.3).

Uma "pilha" (transporte + transações + registrar) por conta: UDP, ou WebSocket quando a conta tem ``ws_url``
(spec 2026-12-17). Com ``ws_url`` cada ciclo de registro novo tenta o WebSocket primeiro e, se falhar antes do
primeiro REGISTERED (conexão, TLS, handshake, 4xx/5xx, timeout), cai para SIP/UDP pelo domínio. Toda a lógica roda
no reator; só os callbacks do transporte (datagrama e evento de conexão) vêm de outra thread e apenas enfileiram
(``post_datagram`` / ``post_cmd``).
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import re
from collections.abc import Callable
from typing import Any

from softphone.config.models import NETWORK_FIELDS, Account
from softphone.core.call_session import CallEnv, CallSession
from softphone.core.events import RegistrationChanged
from softphone.core.registrar import RegistrationManager
from softphone.core.transactions import SipEndpoint, TransactionLayer, build_request, build_response
from softphone.core.transport import Addr, AddressInUse, Transport, TransportError
from softphone.domain.enums import CallState, Direction, RegState
from softphone.domain.registration_fsm import backoff_delay
from softphone.domain.sip_message import SipMessage, new_call_id, new_tag
from softphone.domain.sip_uri import parse_name_addr
from softphone.domain.websocket import WsUrlError, parse_ws_url

__all__ = ["AccountRuntime", "account_label", "network_changed"]

log = logging.getLogger("softphone.runtime")

ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS"
KEEPALIVE_FAILURES = 3
WS_WATCHDOG = 15.0  # segundos para o WebSocket chegar a REGISTERED antes de cair para SIP
MAX_REASON = 160
WS_REASON_MAX = 70


def account_label(a: Account) -> str:
    return a.label or f"{a.username}@{a.domain or a.server}"


def _short(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def network_changed(old: Account, new: Account) -> bool:
    return any(getattr(old, f) != getattr(new, f) for f in NETWORK_FIELDS)


class AccountRuntime:
    def __init__(self, account: Account, password: str | None, *, env: CallEnv, manager: Any,
                 transport_factory: Callable[[Account], Transport],
                 post_datagram: Callable[[str, bytes, Addr], None],
                 sink: Callable[[Any], None], post_cmd: Callable[[Callable[[], None]], None] | None = None,
                 ws_transport_factory: Callable[[Account], Transport] | None = None) -> None:
        self.account = copy.copy(account)
        self.account.password = None
        self.password = password
        self.env = env
        self.manager = manager
        self.transport_factory = transport_factory
        self.post_datagram = post_datagram
        self.sink = sink
        # Leva uma função ao reator (eventos do transporte vêm de outra thread). Sem ela, executa na hora (testes).
        self.post_cmd = post_cmd or (lambda fn: fn())
        self.ws_transport_factory = ws_transport_factory or self._default_ws_transport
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
        # caminho de registro (só com ws_url): "" | "ws" | "sip"
        self.path = ""
        self.path_note = ""
        self._gen = 0  # troca a cada pilha; eventos/datagramas de pilhas antigas são ignorados
        self._ws_probing = False  # tentando o WebSocket e ainda sem o primeiro REGISTERED
        self._ws_dead = False
        self._ws_reason = ""  # motivo curto da falha do WebSocket (para a mensagem combinada)
        self._attempt_carry = 0
        self._watchdog = None
        self._fallback_timer = None
        self._cycle_timer = None
        self._last_pub: RegistrationChanged | None = None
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

    def _default_ws_transport(self, account: Account) -> Transport:
        from softphone.core.ws_transport import WsTransport  # import tardio: só quem usa WebSocket paga

        return WsTransport(account.ws_url, name=account.id, user_agent=self.env.user_agent)

    def _ws_configured(self) -> bool:
        return bool((self.account.ws_url or "").strip())

    # ------------------------------------------------------------------ ciclo de vida
    def open(self, register: bool | None = None) -> bool:
        """Abre a pilha e, se ``register`` (padrão: ``register_on_open``), inicia o registro. Só com conta habilitada.

        Com ``ws_url`` e registro, tenta o WebSocket primeiro (sem bloquear); sem registro abre só o socket UDP."""
        self._closing = False
        if not self.account.enabled:
            return False
        if self.transport is not None:
            return True
        return self._begin_cycle(self.register_on_open if register is None else register, 0)

    def _begin_cycle(self, register: bool, carry: int) -> bool:
        """Novo ciclo de registro: WebSocket primeiro (se configurado), senão UDP."""
        self._cancel_cycle_timers()
        self._attempt_carry = carry
        self._ws_reason = ""
        self._ws_dead = False
        if register and self._ws_configured():
            return self._start_ws()
        self.path = self.path_note = ""
        err = self._build_stack("udp")
        if err is not None:
            self._reg_sink(RegistrationChanged(self.id, RegState.FAILED, None, err))
            return False
        if register:
            self._start_registrar()
        return True

    def _start_registrar(self) -> None:
        reg = self.registrar
        if reg is None:
            return
        if self._attempt_carry:
            reg.attempt = self._attempt_carry
            reg.register(keep_attempt=True)
        else:
            reg.register()

    def _build_stack(self, kind: str) -> str | None:
        """Cria transporte, transações, endpoint e registrar ("ws" ou "udp"). Devolve ``None`` ou o motivo da falha."""
        self._gen += 1
        gen = self._gen
        if kind == "ws":
            try:
                transport = self.ws_transport_factory(self.account)
            except Exception as exc:
                return f"erro ao preparar o WebSocket: {exc}"
            transport.set_event_handler(lambda k, d, g=gen: self.post_cmd(lambda: self._on_ws_event(g, k, d)))
        else:
            transport = self.transport_factory(self.account)

        def deliver(data: bytes, addr: Addr, g: int = gen) -> None:
            if g == self._gen:
                self.post_datagram(self.id, data, addr)

        try:
            transport.start(deliver)
        except AddressInUse:
            return "porta em uso"
        except (TransportError, OSError) as exc:
            return f"erro de rede: {exc}"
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
        self.registrar.on_retry = self._on_registrar_retry
        if kind == "ws":
            try:
                where = parse_ws_url(self.account.ws_url).display
            except WsUrlError:
                where = "?"
            self._ev(f"abrindo WebSocket para {where}")
        else:
            self._ev(f"socket UDP aberto em {transport.local_addr[0]}:{transport.local_addr[1]}")
        return None

    def _teardown_stack(self) -> None:
        """Derruba transporte, transações e registrar (sem unREGISTER). Não mexe nos diálogos."""
        self._cancel_keepalive()
        self._cancel_watchdog()
        if self.registrar:
            self.registrar.close()
        if self.layer:
            self.layer.close()
        if self.transport:
            self.transport.stop()
        self.transport = self.layer = self.endpoint = self.registrar = None
        self._gen += 1

    # ------------------------------------------------------------------ WebSocket primeiro, SIP de reserva
    def _start_ws(self) -> bool:
        self.path, self.path_note = "ws", ""
        self._ws_probing = True
        self._reg_sink(RegistrationChanged(self.id, RegState.REGISTERING))
        err = self._build_stack("ws")
        if err is not None:
            self._ws_fallback(err)
            return self.transport is not None
        gen = self._gen
        self._watchdog = self.env.scheduler.call_later(WS_WATCHDOG, lambda: self._on_watchdog(gen), "ws-watchdog")
        return True

    def _on_watchdog(self, gen: int) -> None:
        self._watchdog = None
        if gen == self._gen and self._ws_probing and not self._closing:
            self._ws_fallback("tempo esgotado")

    def _cancel_watchdog(self) -> None:
        if self._watchdog is not None:
            self._watchdog.cancel()
            self._watchdog = None

    def _cancel_cycle_timers(self) -> None:
        self._cancel_watchdog()
        for name in ("_fallback_timer", "_cycle_timer"):
            t = getattr(self, name)
            if t is not None:
                t.cancel()
                setattr(self, name, None)

    def _on_ws_event(self, gen: int, kind: str, detail: str) -> None:
        if gen != self._gen or self.transport is None or self._closing:
            return
        if kind == "connected":
            if self._ws_probing:
                self._ev("WebSocket conectado")
                self._start_registrar()
            return
        if kind not in ("failed", "closed"):
            return
        self._ws_dead = True
        reason = _short(detail or "conexão encerrada", WS_REASON_MAX)
        if self._ws_probing:
            self._schedule_fallback(reason)
            return
        self._ev(f"WebSocket encerrado: {reason}")
        if self.registrar is not None and self.reg_state in (RegState.REGISTERED, RegState.REGISTERING):
            self.registrar.network_down("conexão WebSocket encerrada")

    def _schedule_fallback(self, reason: str) -> None:
        """Derruba o WebSocket fora da pilha de chamadas do registrar/transporte (``call_later(0)``)."""
        if self._fallback_timer is not None:
            return
        gen = self._gen

        def run() -> None:
            self._fallback_timer = None
            if gen == self._gen and self._ws_probing and not self._closing:
                self._ws_fallback(reason)

        self._fallback_timer = self.env.scheduler.call_later(0, run, "ws-fallback")

    def _ws_fallback(self, reason: str) -> None:
        self._cancel_watchdog()
        reason = _short(reason, WS_REASON_MAX)
        if self.active_calls > 0:  # nunca troca de caminho com chamada ativa
            self._ws_probing = False
            self._reg_sink(RegistrationChanged(self.id, RegState.FAILED, None, f"WebSocket: {reason}"))
            return
        self._ev(f"WebSocket indisponível ({reason}); usando SIP/UDP pelo domínio")
        self._teardown_stack()
        self._ws_probing = False
        self.path, self.path_note, self._ws_reason = "sip", f"WebSocket indisponível: {reason}", reason
        err = self._build_stack("udp")
        if err is not None:
            self._reg_sink(RegistrationChanged(self.id, RegState.FAILED, None, err))
            self._schedule_cycle_retry()
            return
        self._start_registrar()

    def _schedule_cycle_retry(self) -> None:
        if self._cycle_timer is not None:
            self._cycle_timer.cancel()
        delay = backoff_delay(self._attempt_carry)
        self._attempt_carry += 1
        self._cycle_timer = self.env.scheduler.call_later(delay, self._on_cycle_retry, "ws-cycle-retry")

    def _on_cycle_retry(self) -> None:
        self._cycle_timer = None
        if self._closing or not self.account.enabled or self.transport is not None:
            return
        self._begin_cycle(True, self._attempt_carry)

    def _restart_cycle(self, carry: int) -> None:
        """Derruba a pilha atual e começa um ciclo novo (WebSocket primeiro). Nunca com chamadas ativas."""
        self._ws_probing = False
        self._teardown_stack()
        self._begin_cycle(True, carry)

    def _on_registrar_retry(self) -> bool:
        """Retry do registrar: com ``ws_url`` isso é um ciclo novo, que tenta o WebSocket de novo."""
        if self._closing or not self._ws_configured() or self.active_calls > 0:
            return False
        if self.path == "ws" and not self._ws_dead:
            return False  # conexão viva: o registrar tenta de novo nela
        self._restart_cycle(self.registrar.attempt if self.registrar else 0)
        return True

    def handle_datagram(self, data: bytes, addr: Addr) -> None:
        if self.layer is not None:
            self.layer.on_datagram(data, addr)

    def close(self, on_done: Callable[[], None] | None = None, timeout: float = 2.0, force: bool = False) -> None:
        """unREGISTER (melhor esforço, até ``timeout``) e fecha o socket. ``force``: fecha já, sem unREGISTER."""
        self._ws_probing = False
        self._cancel_cycle_timers()
        if self.transport is None:
            self.path = self.path_note = ""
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
            self._teardown_stack()
            self.path = self.path_note = ""
            self._ws_reason = ""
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
            return
        if self._ws_probing:
            return  # já tentando o WebSocket
        if self._ws_configured() and self.active_calls == 0 and not (self.path == "ws" and not self._ws_dead):
            self._restart_cycle(0)  # ciclo novo: WebSocket primeiro
        elif self.registrar is not None:
            self.registrar.register()

    def unregister(self, on_done: Callable[[], None] | None = None) -> None:
        if self._ws_probing:  # desistiu durante a tentativa: fica só com o socket UDP aberto
            self._ws_probing = False
            self._cancel_cycle_timers()
            self._teardown_stack()
            self.path = self.path_note = ""
            self._reg_sink(RegistrationChanged(self.id, RegState.UNREGISTERED, None, ""))
            self._build_stack("udp")
            if on_done:
                on_done()
            return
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
        if self._ws_probing:
            if ev.state is RegState.FAILED:
                # falha antes do 1º REGISTERED: não vai à UI; cai para SIP (derrubada diferida)
                self._schedule_fallback(_short(ev.reason or (f"HTTP {ev.code}" if ev.code else "falha no registro"), WS_REASON_MAX))
                return
            if ev.state is RegState.REGISTERED:
                self._ws_probing = False
                self._cancel_watchdog()
        self._publish(ev)

    def _publish(self, ev: RegistrationChanged) -> None:
        if self.path == "sip" and ev.state is RegState.FAILED and self._ws_reason:
            ev = dataclasses.replace(ev, reason=_short(f"WebSocket: {self._ws_reason}; SIP: {ev.reason}", MAX_REASON))
        if (ev.path, ev.path_note) != (self.path, self.path_note):
            ev = dataclasses.replace(ev, path=self.path, path_note=self.path_note)
        if self.path and ev.state is RegState.REGISTERING and ev == self._last_pub:
            return
        self._last_pub = ev
        self.reg_state, self.reg_code, self.reg_reason = ev.state, ev.code, ev.reason
        if ev.state is RegState.REGISTERED:
            self._ka_fail = 0
            self._attempt_carry = 0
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
        reliable = bool(self.transport is not None and self.transport.reliable)  # WS: o ping/pong dispensa o OPTIONS
        if ka and ka > 0 and not self._closing and not reliable:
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
            if self._ws_configured() and self.path == "sip" and self.active_calls == 0:
                gen = self._gen  # ciclo novo (tenta o WebSocket de novo), fora desta pilha de chamadas
                self._ev(f"{KEEPALIVE_FAILURES} falhas de keep-alive: novo ciclo de registro")

                def again() -> None:
                    if gen == self._gen and not self._closing:
                        self._restart_cycle(0)

                self.env.scheduler.call_later(0, again, "ws-new-cycle")
                return
            self.registrar.refresh_now(f"{KEEPALIVE_FAILURES} falhas de keep-alive")
