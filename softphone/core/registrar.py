"""``RegistrationManager``: um por conta (spec v2, §4.4, §8.1 e §8.3).

Faz REGISTER com digest MD5, renova em 80% do ``expires`` concedido, repete com backoff
(5, 10, 20... até 120 s) depois de falhar e faz unREGISTER (``expires=0``). Roda no reator.

Construtor: ``RegistrationManager(transport, scheduler, account, sink, timers=None, *, layer=None,
endpoint=None, password=None, user_agent=..., tracer=None)``. Sem ``layer``, cria o seu próprio
``TransactionLayer`` (uso isolado em testes: alimente-o com ``on_datagram``).
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable
from typing import Any

from softphone.core.events import RegistrationChanged
from softphone.core.scheduler import Scheduler, SipTimers, Timer
from softphone.core.transactions import (
    NO_TRACER,
    ClientTransaction,
    SipEndpoint,
    TracerLike,
    TransactionLayer,
    build_request,
)
from softphone.core.transport import ResolveError, Transport
from softphone.domain import digest
from softphone.domain.enums import InvalidTransition, RegState
from softphone.domain.registration_fsm import RegEvent, backoff_delay, transition
from softphone.domain.sip_message import SipMessage, new_call_id, new_tag
from softphone.domain.sip_uri import parse_name_addr

__all__ = ["RegistrationManager"]

log = logging.getLogger("softphone.registrar")

MAX_423_RETRIES = 3


class RegistrationManager:
    def __init__(self, transport: Transport, scheduler: Scheduler, account: Any,
                 sink: Callable[[RegistrationChanged], None], timers: SipTimers | None = None, *,
                 layer: TransactionLayer | None = None, endpoint: SipEndpoint | None = None,
                 password: str | None = None, user_agent: str = "SoftphonePy/0.2",
                 tracer: TracerLike | None = None, rng: random.Random | None = None) -> None:
        self.transport = transport
        self.scheduler = scheduler
        self.account = account
        self.sink = sink
        self.timers = timers or SipTimers()
        self.tracer: TracerLike = tracer or NO_TRACER
        self.layer = layer or TransactionLayer(transport, scheduler, self.timers, tracer=self.tracer, account_id=account.id)
        self.endpoint = endpoint or SipEndpoint(transport, account)
        self.password = password
        self.user_agent = user_agent
        self._rng = rng or random.Random()
        self.state: RegState = RegState.UNREGISTERED
        self.code: int | None = None
        self.reason: str = ""
        self.expires_granted: int = 0
        self._call_id: str | None = None
        self._cseq = 0
        self._from_tag = new_tag()
        self._tx: ClientTransaction | None = None
        self._refresh: Timer | None = None
        self._retry: Timer | None = None
        self._attempt = 0  # tentativas de backoff
        self._auth_sent = False
        self._retries_423 = 0
        self._expires_req = account.register_expires
        self._unregistering = False
        self._on_unregistered: list[Callable[[], None]] = []
        self._pending_register = False
        self._stopped = False
        # Gancho do dono: chamado quando o timer de retry vence (estado FAILED). Se devolver True, o dono assumiu o
        # novo ciclo (ex.: tentar o WebSocket de novo) e o registrar não faz nada.
        self.on_retry: Callable[[], bool] | None = None

    # ------------------------------------------------------------------ API
    @property
    def attempt(self) -> int:
        """Tentativas de backoff já feitas (o dono pode carregá-las para um novo registrar)."""
        return self._attempt

    @attempt.setter
    def attempt(self, value: int) -> None:
        self._attempt = max(0, int(value))

    def on_datagram(self, data: bytes, addr: tuple[str, int]) -> None:
        """Conveniência para uso isolado: encaminha para a camada de transações."""
        self.layer.on_datagram(data, addr)

    def update_account(self, account: Any, password: str | None) -> None:
        self.account = account
        self.endpoint.account = account
        self.password = password
        self._expires_req = account.register_expires

    def register(self, *, keep_attempt: bool = False) -> None:
        """Inicia (ou renova) o registro. ``keep_attempt`` preserva o backoff (novo ciclo disparado pelo dono)."""
        if self._stopped:
            return
        self._cancel_timers()
        if self.state is RegState.UNREGISTERING:
            self._pending_register = True
            return
        if self.state is RegState.REGISTERING:
            return
        if not keep_attempt:
            self._attempt = 0
        self._start_cycle(RegEvent.REGISTER if self.state in (RegState.UNREGISTERED, RegState.FAILED) else RegEvent.REFRESH_TIMER)

    def unregister(self, on_done: Callable[[], None] | None = None) -> None:
        """Cancela o registro (``expires=0``). ``on_done`` roda ao terminar (200, timeout ou nada a fazer)."""
        self._cancel_timers()
        if on_done:
            self._on_unregistered.append(on_done)
        if self.state is RegState.UNREGISTERED:
            self._fire_done()
            return
        if self.state is RegState.UNREGISTERING:
            return
        if self.state is RegState.REGISTERED:
            self._transition(RegEvent.UNREGISTER)
            self._unregistering = True
            self._auth_sent = False
            self._send_register(0)
            return
        # REGISTERING ou FAILED: abandona a tentativa
        if self._tx:
            self._tx.cancel()
            self._tx = None
        self._set_state(RegState.UNREGISTERED, None, "")
        self._fire_done()

    def refresh_now(self, reason: str = "") -> None:
        """Força um novo REGISTER (ex.: 3 falhas de keep-alive)."""
        if self.state in (RegState.REGISTERED, RegState.FAILED):
            self._cancel_timers()
            if reason:
                self.tracer.event(f"re-REGISTER imediato: {reason}", self.account.id)
            self._attempt = 0
            self._start_cycle(RegEvent.REFRESH_TIMER if self.state is RegState.REGISTERED else RegEvent.REGISTER)

    def network_down(self, reason: str = "rede indisponível") -> None:
        if self._stopped or self.state in (RegState.UNREGISTERED, RegState.FAILED):
            return
        if self._tx:
            self._tx.cancel()
            self._tx = None
        self._cancel_timers()
        self._unregistering = False
        self._fail(None, reason, event=RegEvent.NETWORK_DOWN)

    def close(self) -> None:
        self._stopped = True
        self._cancel_timers()
        if self._tx:
            self._tx.cancel()
            self._tx = None

    # ------------------------------------------------------------------ internals
    def _cancel_timers(self) -> None:
        for t in (self._refresh, self._retry):
            if t:
                t.cancel()
        self._refresh = self._retry = None

    def _fire_done(self) -> None:
        cbs, self._on_unregistered = self._on_unregistered, []
        for cb in cbs:
            try:
                cb()
            except Exception:
                log.exception("callback de unregister")

    def _set_state(self, state: RegState, code: int | None, reason: str) -> None:
        changed = (state, code, reason) != (self.state, self.code, self.reason)
        self.state, self.code, self.reason = state, code, reason
        if changed:
            self.tracer.event(f"registro {state.value}" + (f" ({code})" if code else "") + (f" {reason}" if reason else ""), self.account.id)
            self.sink(RegistrationChanged(account_id=self.account.id, state=state, code=code, reason=reason))

    def _transition(self, event: RegEvent, code: int | None = None, reason: str = "") -> bool:
        try:
            new = transition(self.state, event)
        except InvalidTransition:
            return False
        self._set_state(new, code, reason)
        return True

    def _start_cycle(self, event: RegEvent) -> None:
        self._auth_sent = False
        self._retries_423 = 0
        self._expires_req = self.account.register_expires
        self._unregistering = False
        if not self._transition(event):
            self._set_state(RegState.REGISTERING, None, "")
        try:
            self.endpoint.resolve()
        except ResolveError:
            self._fail(None, "Não foi possível resolver o servidor")
            return
        self._call_id = new_call_id(self.endpoint.local_ip)
        self._cseq = self._rng.randint(1, 5000)
        self._send_register(self._expires_req)

    def _send_register(self, expires: int, auth: tuple[str, str] | None = None) -> None:
        ep = self.endpoint
        if ep.server_addr is None:
            self._fail(None, "Não foi possível resolver o servidor")
            return
        if self._call_id is None:
            self._call_id = new_call_id(ep.local_ip)
        self._cseq += 1
        a = self.account
        display = f'"{a.display_name}" ' if a.display_name else ""
        extra = [("Contact", f"<{ep.contact_uri}>;expires={expires}"), ("Expires", str(expires)),
                 ("Allow", "INVITE, ACK, CANCEL, BYE, OPTIONS")]
        if auth:
            extra.append(auth)
        req = build_request(
            "REGISTER", ep.registrar_uri, via=ep.via(), from_=f"{display}<{ep.aor}>;tag={self._from_tag}",
            to=f"<{ep.aor}>", call_id=self._call_id, cseq=self._cseq,
            user_agent=self.user_agent, extra=extra,
        )
        self._last_expires = expires
        self._tx = self.layer.send_request(req, ep.server_addr, self._on_response, self._on_timeout)

    def _on_timeout(self) -> None:
        self._tx = None
        if self.state is RegState.UNREGISTERING:
            self._set_state(RegState.UNREGISTERED, None, "")
            self._fire_done()
            return
        self._fail(None, "Sem resposta do servidor")

    def _on_response(self, resp: SipMessage) -> None:
        code = resp.status
        if code < 200:
            return
        self._tx = None
        if self.state is RegState.UNREGISTERING:
            if code in (401, 407) and not self._auth_sent:
                if self._answer_challenge(resp, 0):
                    return
            self._set_state(RegState.UNREGISTERED, None, "")
            self._unregistering = False
            self._fire_done()
            if self._pending_register:
                self._pending_register = False
                self.register()
            return
        if code == 200:
            self._on_ok(resp)
        elif code in (401, 407):
            if not self._answer_challenge(resp, self._expires_req):
                return
        elif code == 423:
            self._on_423(resp)
        else:
            self._fail(code, f"{code} {resp.reason}".strip())

    def _answer_challenge(self, resp: SipMessage, expires: int) -> bool:
        hdr_name = "WWW-Authenticate" if resp.status == 401 else "Proxy-Authenticate"
        raw = resp.get(hdr_name)
        if raw is None:
            self._fail(resp.status, "Desafio de autenticação ausente")
            return False
        try:
            ch = digest.parse_challenge(raw)
            if (ch.algorithm or "MD5").upper() not in ("MD5", "MD5-SESS"):
                raise digest.UnsupportedAlgorithm(ch.algorithm)
        except digest.UnsupportedAlgorithm as exc:
            self._fail(resp.status, f"algoritmo {exc.algorithm} não suportado")
            return False
        except digest.DigestError as exc:
            self._fail(resp.status, f"desafio inválido: {exc}")
            return False
        if self._auth_sent and not ch.stale:
            self._fail(resp.status, "credenciais inválidas")
            return False
        if self.password is None:
            self._fail(resp.status, "senha não configurada")
            return False
        self._auth_sent = True
        ep = self.endpoint
        try:
            value = digest.build_authorization(ch, username=ep.auth_user, password=self.password, method="REGISTER", uri=ep.registrar_uri)
        except digest.DigestError as exc:
            self._fail(resp.status, str(exc))
            return False
        header = "Authorization" if resp.status == 401 else "Proxy-Authorization"
        self._send_register(expires, (header, value))
        return True

    def _on_423(self, resp: SipMessage) -> None:
        self._retries_423 += 1
        mn = (resp.get("Min-Expires") or "").strip()
        if self._retries_423 > MAX_423_RETRIES or not mn.isdigit():
            self._fail(423, "423 Interval Too Brief")
            return
        self._expires_req = max(int(mn), 1)
        self._auth_sent = False
        self._send_register(self._expires_req)

    def _granted_expires(self, resp: SipMessage) -> int:
        ep = self.endpoint
        for c in resp.get_list("Contact"):
            try:
                na = parse_name_addr(c)
            except ValueError:
                continue
            if na.uri.user == self.account.username or na.uri.host == ep.local_ip:
                v = na.param("expires")
                if v and v.isdigit():
                    return int(v)
        h = (resp.get("Expires") or "").strip()
        if h.isdigit():
            return int(h)
        return self._expires_req

    def _on_ok(self, resp: SipMessage) -> None:
        granted = self._granted_expires(resp)
        self.expires_granted = granted
        self._attempt = 0
        if not self._transition(RegEvent.RESP_200, 200, "OK"):
            self._set_state(RegState.REGISTERED, 200, "OK")
        self._cancel_timers()
        if granted > 0:
            self._refresh = self.scheduler.call_later(granted * 0.8, self._on_refresh, "register-refresh")

    def _on_refresh(self) -> None:
        self._refresh = None
        if self.state is RegState.REGISTERED:
            self._attempt = 0
            self._start_cycle(RegEvent.REFRESH_TIMER)

    def _fail(self, code: int | None, reason: str, event: RegEvent | None = None) -> None:
        if self._tx:
            self._tx.cancel()
            self._tx = None
        was_unreg = self.state is RegState.UNREGISTERING
        if event is None:
            if self.state is RegState.REGISTERING:
                ev = RegEvent.TIMEOUT if code is None else RegEvent.RESP_4XX_5XX
            else:
                ev = RegEvent.NETWORK_DOWN
        else:
            ev = event
        if was_unreg:  # falha ao cancelar: considera cancelado
            self._set_state(RegState.UNREGISTERED, None, "")
            self._fire_done()
            return
        if not self._transition(ev, code, reason):
            self._set_state(RegState.FAILED, code, reason)
        self._schedule_retry()

    def _schedule_retry(self) -> None:
        if self._stopped:
            return
        if self._retry:
            self._retry.cancel()
        delay = backoff_delay(self._attempt)
        self._attempt += 1
        self._retry = self.scheduler.call_later(delay, self._on_retry, "register-retry")

    def _on_retry(self) -> None:
        self._retry = None
        if self.state is RegState.FAILED and not self._stopped:
            if self.on_retry is not None and self.on_retry():
                return
            self._start_cycle(RegEvent.RETRY_TIMER)
