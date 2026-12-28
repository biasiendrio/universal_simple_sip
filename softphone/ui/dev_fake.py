"""FakeSoftphoneService: implementa TODA a ``SoftphoneAPI`` v2 sem rede nem áudio (``--demo``).

Não importa Tk. Uma thread agendadora própria dispara o roteiro e as transições; os
comandos executam na hora (sob lock) e publicam eventos em ``events``. Segue as regras
do ``CallManager`` (spec §3.2) de forma simplificada: uma ativa, espera automática,
call waiting, sem retomada automática, limite ``max_calls``.
"""

from __future__ import annotations

import dataclasses
import heapq
import itertools
import queue
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from softphone.audio.base import AudioDevice
from softphone.config.models import (
    NETWORK_FIELDS,
    Account,
    AppSettings,
    AudioSettings,
    new_account_id,
    validate_account,
    validate_app_settings,
)
from softphone.config.secrets import SecretStorageInfo
from softphone.core.api import AccountError, AccountStatus
from softphone.core.events import (
    AccountsChanged,
    AudioFailure,
    AudioLevels,
    AudioLevelsChanged,
    CallStateChanged,
    ContactsChanged,
    HistoryChanged,
    IncomingCall,
    LogLine,
    RegistrationChanged,
    TransferFailed,
)
from softphone.domain.enums import CallState, Direction, EndReason, RegState
from softphone.domain.transfer import TransferTargetError, normalize_refer_target
from softphone.persistence.contacts_repo import ContactsRepository
from softphone.persistence.db import open_database
from softphone.persistence.history_repo import HistoryEntry, HistoryRepository

_PENDING = (CallState.DIALING, CallState.RINGING, CallState.ANSWERING)
_LIVE_FOR_LIMIT = tuple(s for s in CallState if s not in (CallState.ENDED, CallState.IDLE))
_SAFE_WHEN_BUSY = ("label", "display_name", "register_expires", "keepalive_s", "password")


@dataclasses.dataclass
class _Call:
    call_id: str
    account_id: str
    account_label: str
    direction: Direction
    number: str
    name: str
    state: CallState
    started_at: float = dataclasses.field(default_factory=time.time)
    connected_at: float | None = None
    muted: bool = False
    remote_hold: bool = False
    is_active: bool = False
    early_media: bool = False
    reason: str = ""
    code: int | None = None
    transfer_state: str = ""
    transfer_target: str = ""
    transfer_detail: str = ""


class _Scheduler:
    """Agenda simples (heap) numa thread daemon. ``stop()`` interrompe e faz join."""

    def __init__(self) -> None:
        self._heap: list[tuple[float, int, Callable[[], None]]] = []
        self._cond = threading.Condition()
        self._counter = itertools.count()
        self._stopped = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="fake-softphone", daemon=True)
            self._thread.start()

    def after(self, delay: float, fn: Callable[[], None]) -> None:
        with self._cond:
            if self._stopped:
                return
            heapq.heappush(self._heap, (time.monotonic() + max(0.0, delay), next(self._counter), fn))
            self._cond.notify()

    def stop(self, timeout: float = 1.0) -> None:
        with self._cond:
            self._stopped = True
            self._heap.clear()
            self._cond.notify_all()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._stopped and not (self._heap and self._heap[0][0] <= time.monotonic()):
                    wait = None if not self._heap else max(0.0, self._heap[0][0] - time.monotonic())
                    self._cond.wait(wait)
                if self._stopped:
                    return
                _, _, fn = heapq.heappop(self._heap)
            try:
                fn()
            except Exception:  # o roteiro nunca derruba a thread
                pass


class FakeSoftphoneService:
    """Serviço de demonstração (conforme ``SoftphoneAPI``)."""

    def __init__(self, *, speed: float = 1.0, autoplay: bool = True) -> None:
        self.events: queue.Queue = queue.Queue()
        self._speed = max(0.1, float(speed))
        self._autoplay = autoplay
        self._lock = threading.RLock()
        self._sched = _Scheduler()
        self._started = False
        self._stopped = False
        self._tmp = tempfile.TemporaryDirectory(prefix="softphone-demo-")
        self._home = Path(self._tmp.name)
        conn = open_database(":memory:")
        self.history = HistoryRepository(conn)
        self.contacts = ContactsRepository(conn)
        self._conn = conn
        self._calls: dict[str, _Call] = {}
        self._order: list[str] = []
        self._reg: dict[str, tuple[RegState, int | None, str]] = {}
        self._path: dict[str, tuple[str, str]] = {}  # conta -> (caminho "", "ws" ou "sip", nota)
        self._passwords: dict[str, str] = {}
        self._trace_on = False
        self._trace: list[str] = []
        self._levels = AudioLevels()
        self._settings = AppSettings(
            accounts=[
                Account(
                    id="acc-demo0001", label="Escritório", display_name="Ana Demo",
                    username="1001", domain="pbx-a.demo.local", register_expires=300,
                ),
                Account(
                    id="acc-demo0002", label="Filial", display_name="Ana Demo",
                    username="2001", domain="pbx-b.demo.local", register_expires=300,
                ),
            ],
            default_account_id="acc-demo0001",
            audio=AudioSettings(backend="auto", ringtone=True),
        )
        self._passwords = {"acc-demo0001": "demo", "acc-demo0002": "demo"}
        self._seed_data()

    # ------------------------------------------------------------ util
    def _t(self, seconds: float) -> float:
        return seconds / self._speed

    def _emit(self, event: object) -> None:
        self.events.put(event)

    def _log(self, text: str, account_id: str = "") -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"{stamp} INFO {text}"
        self._trace.append(line)
        del self._trace[:-500]
        if self._trace_on:
            self._emit(LogLine(line, account_id))

    def _seed_data(self) -> None:
        from softphone.persistence.contacts_repo import Contact

        for name, number, acc in (
            ("Maria Souza", "1002", None),
            ("Suporte Técnico", "600", "acc-demo0002"),
            ("João Pereira", "1003", "acc-demo0001"),
        ):
            self.contacts.add(Contact(name=name, number=number, account_id=acc))
        now = time.time()
        for i, (direction, number, name, acc, label, dur, reason) in enumerate(
            (
                ("out", "1002", "Maria Souza", "acc-demo0001", "Escritório", 125, "LOCAL_HANGUP"),
                ("in", "1003", "João Pereira", "acc-demo0002", "Filial", 42, "REMOTE_HANGUP"),
                ("missed", "4799", "", "acc-demo0001", "Escritório", 0, "MISSED"),
                ("in", "555", "", None, "", 8, "REMOTE_HANGUP"),
            )
        ):
            started = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 3600 * (i + 1)))
            self.history.add(
                HistoryEntry(
                    direction=direction, remote_number=number, remote_name=name, started_at=started,
                    duration_s=dur, end_reason=reason, account_id=acc, account_label=label,
                )
            )

    def _acc(self, account_id: str | None) -> Account | None:
        for a in self._settings.accounts:
            if a.id == account_id:
                return a
        return None

    def _label(self, acc: Account) -> str:
        return acc.label or f"{acc.username}@{acc.domain or acc.server}"

    def _snapshot(self, c: _Call) -> CallStateChanged:
        return CallStateChanged(
            account_id=c.account_id, call_id=c.call_id, state=c.state, direction=c.direction,
            remote_number=c.number, remote_name=c.name, connected_at=c.connected_at,
            end_reason=None, code=c.code, reason=c.reason, muted=c.muted,
            on_hold=c.state == CallState.HELD, remote_hold=c.remote_hold, is_active=c.is_active,
            early_media=c.early_media, account_label=c.account_label,
            sip_call_id=f"{c.call_id[:12]}@demo",
            transfer_state=c.transfer_state, transfer_target=c.transfer_target,
            transfer_detail=c.transfer_detail,
        )

    def _publish(self, c: _Call) -> None:
        self._emit(self._snapshot(c))

    def _set_state(self, c: _Call, state: CallState, *, active: bool | None = None) -> None:
        c.state = state
        if active is not None:
            c.is_active = active
        self._publish(c)

    def _active(self) -> _Call | None:
        for c in self._calls.values():
            if c.is_active:
                return c
        return None

    def _live(self) -> list[_Call]:
        return [c for c in self._calls.values() if c.state in _LIVE_FOR_LIMIT]

    def _fail_call(self, call_id: str, account_id: str, number: str, reason: str) -> None:
        c = _Call(call_id, account_id, "", Direction.OUT, number, "", CallState.ENDED, reason=reason)
        ev = dataclasses.replace(
            self._snapshot(c), end_reason=EndReason.FAILED, is_active=False
        )
        self._emit(ev)
        self._log(f"Chamada para {number} falhou: {reason}", account_id)

    def _end(self, c: _Call, reason: EndReason, code: int | None = None, text: str = "") -> None:
        if c.state == CallState.ENDED or c.call_id not in self._calls:
            return
        c.state, c.is_active, c.reason, c.code = CallState.ENDED, False, text, code
        c.transfer_state, c.transfer_detail = "", ""
        if reason != EndReason.TRANSFERRED:
            c.transfer_target = ""
        self._emit(dataclasses.replace(self._snapshot(c), end_reason=reason))
        del self._calls[c.call_id]
        duration = int(time.time() - c.connected_at) if c.connected_at else 0
        if reason == EndReason.MISSED or (reason == EndReason.BUSY and c.direction == Direction.IN):
            direction = "missed"
        else:
            direction = "in" if c.direction == Direction.IN else "out"
        self.history.add(
            HistoryEntry(
                direction=direction, remote_number=c.number, remote_name=c.name,
                started_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(c.started_at)),
                duration_s=duration, end_reason=reason.value, code=code,
                account_id=c.account_id or None, account_label=c.account_label,
            )
        )
        self._emit(HistoryChanged())
        self._log(f"Chamada {c.call_id[:8]} encerrada ({reason.value})", c.account_id)
        # sem retomada automática da chamada em espera (R5)

    def _hold_locally(self, c: _Call) -> None:
        c.is_active = False
        self._set_state(c, CallState.HELD)
        self._log(f"re-INVITE sendonly para {c.number}", c.account_id)

    # ------------------------------------------------------------ ciclo de vida
    def start(self) -> None:
        with self._lock:
            if self._started or self._stopped:
                return
            self._started = True
        self._sched.start()
        for acc in self._settings.accounts:
            if acc.enabled and self._auto_register(acc.id):  # registro único: só a conta ativa
                self._register_now(acc.id, delay=0.4)
        if self._autoplay:
            self._schedule_script()

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        self._sched.stop(1.0)
        try:
            self._conn.close()
        except Exception:
            pass
        try:
            self._tmp.cleanup()
        except Exception:
            pass

    # ------------------------------------------------------------ contas
    def _active_account_id(self) -> str | None:
        """Conta ativa: ``default_account_id`` se existir e estiver habilitada; senão a primeira habilitada."""
        with self._lock:
            enabled = [a.id for a in self._settings.accounts if a.enabled]
            default = self._settings.default_account_id
        if default in enabled:
            return default
        return enabled[0] if enabled else None

    def _auto_register(self, account_id: str) -> bool:
        return not self._settings.single_registration or account_id == self._active_account_id()

    def list_accounts(self) -> list[Account]:
        with self._lock:
            return [dataclasses.replace(a, password=None) for a in self._settings.accounts]

    def get_account(self, account_id: str) -> Account | None:
        with self._lock:
            acc = self._acc(account_id)
            return dataclasses.replace(acc, password=None) if acc else None

    def _calls_of(self, account_id: str) -> int:
        return sum(1 for c in self._live() if c.account_id == account_id)

    def set_account(self, account: Account) -> str:
        with self._lock:
            acc = dataclasses.replace(account)
            if isinstance(acc.ws_url, str):
                acc.ws_url = acc.ws_url.strip()
            existing = self._acc(acc.id) if acc.id else None
            errors = validate_account(acc, list(self._settings.accounts))
            if errors:
                raise AccountError(" ".join(errors))
            if existing and self._calls_of(existing.id):
                for f in dataclasses.fields(Account):
                    if f.name in _SAFE_WHEN_BUSY or f.name == "id":
                        continue
                    if getattr(acc, f.name) != getattr(existing, f.name):
                        raise AccountError("Encerre as chamadas da conta antes")
            if not acc.id:
                acc.id = new_account_id()
            if not acc.label:
                acc.label = f"{acc.username}@{acc.domain or acc.server}"
            if acc.password is not None:
                if acc.password:
                    self._passwords[acc.id] = acc.password
                else:
                    self._passwords.pop(acc.id, None)
            acc.password = None
            if existing:
                idx = self._settings.accounts.index(existing)
                self._settings.accounts[idx] = acc
                network = any(getattr(existing, f) != getattr(acc, f) for f in NETWORK_FIELDS)
            else:
                self._settings.accounts.append(acc)
                network = True
            if self._settings.default_account_id is None and acc.enabled:
                self._settings.default_account_id = acc.id
        self._emit(AccountsChanged())
        if network and self._started:
            if acc.enabled:
                if self._auto_register(acc.id):
                    self._register_now(acc.id, delay=0.3)
            else:
                self._set_reg(acc.id, RegState.UNREGISTERED)
        return acc.id

    def remove_account(self, account_id: str) -> None:
        with self._lock:
            acc = self._acc(account_id)
            if acc is None:
                return
            if self._calls_of(account_id):
                raise AccountError("Encerre as chamadas da conta antes")
            self._settings.accounts.remove(acc)
            self._passwords.pop(account_id, None)
            self._reg.pop(account_id, None)
            self._path.pop(account_id, None)
            if self._settings.default_account_id == account_id:
                self._settings.default_account_id = next(
                    (a.id for a in self._settings.accounts if a.enabled), None
                )
            self.contacts.clear_account(account_id)
        self._emit(AccountsChanged())
        self._emit(ContactsChanged())

    def set_default_account(self, account_id: str | None) -> None:
        with self._lock:
            if account_id is not None and self._acc(account_id) is None:
                raise AccountError("Conta inexistente")
            self._settings.default_account_id = account_id
        self._emit(AccountsChanged())

    def get_default_account_id(self) -> str | None:
        with self._lock:
            return self._settings.default_account_id

    def get_account_statuses(self) -> list[AccountStatus]:
        with self._lock:
            out = []
            for a in self._settings.accounts:
                state, code, reason = self._reg.get(a.id, (RegState.UNREGISTERED, None, ""))
                out.append(
                    AccountStatus(
                        account_id=a.id, state=state, code=code, reason=reason,
                        has_password=a.id in self._passwords,
                        is_default=a.id == self._settings.default_account_id,
                        active_calls=self._calls_of(a.id),
                        path=self._path.get(a.id, ("", ""))[0], path_note=self._path.get(a.id, ("", ""))[1],
                    )
                )
            return out

    def _set_reg(self, account_id: str, state: RegState, code: int | None = None, reason: str = "",
                 path: str = "", path_note: str = "") -> None:
        with self._lock:
            if self._acc(account_id) is None or self._stopped:
                return
            self._reg[account_id] = (state, code, reason)
            self._path[account_id] = (path, path_note)
        self._emit(RegistrationChanged(account_id, state, code, reason, path, path_note))

    def _ws_sim(self, account_id: str) -> tuple[str, str]:
        """Caminho simulado: sem ``ws_url`` nada; com ``ws_url`` "ws", e "sip" com nota se o endereço contém "falha"."""
        acc = self._acc(account_id)
        url = (acc.ws_url if acc else "") or ""
        if not url.strip():
            return "", ""
        if "falha" in url.lower():
            return "sip", "WebSocket indisponível: conexão recusada"
        return "ws", ""

    def _register_now(self, account_id: str, delay: float = 0.4) -> None:
        has_ws = bool(self._ws_sim(account_id)[0])
        self._set_reg(account_id, RegState.REGISTERING, path="ws" if has_ws else "")
        self._log("REGISTER enviado", account_id)

        def done() -> None:
            acc = self._acc(account_id)
            if acc is None or not acc.enabled:
                return
            if self._reg.get(account_id, (None,))[0] != RegState.REGISTERING:
                return
            self._log("REGISTER 200 OK", account_id)
            path, note = self._ws_sim(account_id)
            self._set_reg(account_id, RegState.REGISTERED, 200, "OK", path, note)

        self._sched.after(self._t(delay * 2 + 0.3 * len(self._reg)), done)

    def register(self, account_id: str | None = None) -> None:
        """Como o serviço real: no registro único, desregistra as demais, grava a padrão e registra ``account_id``."""
        with self._lock:
            single = self._settings.single_registration
            if single:
                chosen = self._acc(account_id) if account_id else self._acc(self._active_account_id())
                if chosen is None or not chosen.enabled:
                    return
                changed = bool(account_id) and self._settings.default_account_id != chosen.id
                if changed:
                    self._settings.default_account_id = chosen.id
                others = [
                    a.id for a in self._settings.accounts
                    if a.id != chosen.id and self._reg.get(a.id, (RegState.UNREGISTERED,))[0]
                    in (RegState.REGISTERED, RegState.REGISTERING, RegState.FAILED)
                ]
                ids = [chosen.id]
            else:
                changed, others = False, []
                ids = [account_id] if account_id else [a.id for a in self._settings.accounts if a.enabled]
        for aid in others:
            self.unregister(aid)
        for aid in ids:
            acc = self._acc(aid)
            if acc and acc.enabled:
                self._register_now(aid)
        if changed:
            self._emit(AccountsChanged())

    def unregister(self, account_id: str | None = None) -> None:
        with self._lock:
            ids = [account_id] if account_id else [a.id for a in self._settings.accounts if a.enabled]
        for aid in ids:
            if not self._acc(aid):
                continue
            self._set_reg(aid, RegState.UNREGISTERING)
            self._sched.after(
                self._t(0.4), lambda aid=aid: self._set_reg(aid, RegState.UNREGISTERED)
            )

    # ------------------------------------------------------------ chamadas
    def _resolve_account(self, account_id: str | None) -> Account | None:
        accounts = self._settings.accounts
        if account_id:
            acc = self._acc(account_id)
            if acc:
                return acc
        default = self._acc(self._settings.default_account_id)
        if default and default.enabled:
            return default
        for a in accounts:
            if a.enabled and self._reg.get(a.id, (None,))[0] == RegState.REGISTERED:
                return a
        return next((a for a in accounts if a.enabled), None)

    def call(self, number: str, account_id: str | None = None) -> str:
        call_id = uuid.uuid4().hex
        number = (number or "").strip()
        with self._lock:
            acc = self._resolve_account(account_id)
            if acc is None:
                self._fail_call(call_id, "", number, "Nenhuma conta habilitada")
                return call_id
            if len(self._live()) >= self._settings.max_calls:
                self._fail_call(call_id, acc.id, number, "Limite de chamadas atingido")
                return call_id
            if any(c.state in _PENDING for c in self._calls.values()):
                self._fail_call(call_id, acc.id, number, "Aguarde a chamada em andamento")
                return call_id
            current = self._active()
            if current is not None and current.state == CallState.CONNECTED:
                self._hold_locally(current)
            contact = self.contacts.find_by_number(number)
            c = _Call(
                call_id, acc.id, self._label(acc), Direction.OUT, number,
                contact.name if contact else "", CallState.DIALING, is_active=True,
            )
            self._calls[call_id] = c
            self._publish(c)
            self._log(f"INVITE para {number} pela conta {self._label(acc)}", acc.id)
        self._sched.after(self._t(1.2), lambda: self._progress_out(call_id))
        return call_id

    def _progress_out(self, call_id: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None or c.state != CallState.DIALING:
                return
            if c.number == "486":
                self._end(c, EndReason.BUSY, 486, "Ocupado")
                return
            c.early_media = False
            self._set_state(c, CallState.RINGING)
        self._sched.after(self._t(2.5), lambda: self._connect_out(call_id))

    def _connect_out(self, call_id: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None or c.state != CallState.RINGING:
                return
            c.connected_at = time.time()
            self._set_state(c, CallState.CONNECTED)
            self._log(f"200 OK / ACK: chamada {c.number} conectada", c.account_id)

    def simulate_incoming(self, number: str, name: str = "", account_id: str | None = None) -> str | None:
        """Chamada de entrada simulada (call waiting se houver ativa)."""
        with self._lock:
            acc = self._acc(account_id) or self._resolve_account(None)
            if acc is None:
                return None
            call_id = uuid.uuid4().hex
            if len(self._live()) >= self._settings.max_calls:
                self.history.add(
                    HistoryEntry(
                        direction="missed", remote_number=number, remote_name=name,
                        started_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                        end_reason=EndReason.BUSY.value, code=486,
                        account_id=acc.id, account_label=self._label(acc),
                    )
                )
                self._emit(HistoryChanged())
                self._log(f"INVITE de {number} recusado com 486 (limite)", acc.id)
                return None
            waiting = self._active() is not None
            c = _Call(call_id, acc.id, self._label(acc), Direction.IN, number, name, CallState.INCOMING)
            self._calls[call_id] = c
            self._log(f"INVITE recebido de {number}: 180 Ringing" + (" (call waiting)" if waiting else ""), acc.id)
            self._emit(
                IncomingCall(
                    account_id=acc.id, call_id=call_id, remote_uri=f"sip:{number}@demo",
                    remote_name=name, remote_number=number, waiting=waiting,
                    account_label=self._label(acc),
                )
            )
            self._publish(c)
            return call_id

    def answer(self, call_id: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None or c.state != CallState.INCOMING:
                return
            current = self._active()
            if current is not None:
                if current.state == CallState.CONNECTED:
                    self._hold_locally(current)
                elif current.state in (CallState.DIALING, CallState.RINGING):
                    current.is_active = False
                    self._end(current, EndReason.LOCAL_HANGUP, None, "Cancelada para atender")
            c.is_active = True
            self._set_state(c, CallState.ANSWERING)
        self._sched.after(self._t(0.4), lambda: self._ack(call_id))

    def _ack(self, call_id: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None or c.state != CallState.ANSWERING:
                return
            c.connected_at = time.time()
            self._set_state(c, CallState.CONNECTED)

    def reject(self, call_id: str, code: int | None = None) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None or c.state != CallState.INCOMING:
                return
            self._end(c, EndReason.REJECTED_LOCAL, code or self._settings.reject_code, "Rejeitada")

    def hangup(self, call_id: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None:
                return
            if c.state == CallState.INCOMING:
                self._end(c, EndReason.REJECTED_LOCAL, self._settings.reject_code, "Rejeitada")
            elif c.state in (CallState.DIALING, CallState.RINGING):
                self._set_state(c, CallState.CANCELLING)
                self._sched.after(self._t(0.3), lambda: self._finish(call_id, EndReason.CANCELLED, 487))
            elif c.state in (CallState.CONNECTED, CallState.HELD, CallState.ANSWERING):
                self._set_state(c, CallState.TERMINATING)
                self._sched.after(self._t(0.3), lambda: self._finish(call_id, EndReason.LOCAL_HANGUP, 200))

    def _finish(self, call_id: str, reason: EndReason, code: int | None) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is not None:
                self._end(c, reason, code)

    def hangup_all(self) -> None:
        with self._lock:
            ids = list(self._calls)
        for cid in ids:
            self.hangup(cid)

    def set_mute(self, call_id: str, on: bool) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None or c.muted == bool(on):
                return
            c.muted = bool(on)
            self._publish(c)

    def set_hold(self, call_id: str, on: bool) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None:
                return
            if c.transfer_state:
                return
            if on:
                if c.state == CallState.CONNECTED:
                    self._hold_locally(c)
                return
            self._resume_locked(c)

    def switch_to(self, call_id: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is not None:
                self._resume_locked(c)

    def _resume_locked(self, c: _Call) -> None:
        if c.transfer_state:
            self._log(f"Retomar ignorado: transferência em andamento ({c.call_id[:8]})", c.account_id)
            return
        if c.state != CallState.HELD:
            self._log(f"Retomar ignorado: chamada {c.call_id[:8]} não está em espera", c.account_id)
            return
        current = self._active()
        if current is not None and current is not c:
            if current.state == CallState.CONNECTED:
                self._hold_locally(current)
            else:
                self._emit(AudioFailure("Termine ou cancele a chamada atual", c.call_id))
                return
        self._set_state(c, CallState.CONNECTED, active=True)
        self._log(f"re-INVITE sendrecv para {c.number}", c.account_id)

    def transfer(self, call_id: str, target: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)

            def fail(shown: str, code: int | None, reason: str) -> None:
                self._emit(TransferFailed(call_id=call_id, target=shown, code=code, reason=reason,
                                          account_id=c.account_id if c else ""))

            shown = target if isinstance(target, str) else ""
            if c is None or c.state not in (CallState.CONNECTED, CallState.HELD):
                fail(shown, None, "A chamada não está conectada")
                return
            if c.transfer_state:
                fail(shown, None, "Já há uma transferência em andamento")
                return
            acc = self._acc(c.account_id)
            try:
                uri = normalize_refer_target(target, acc.domain if acc and acc.domain else "demo.local")
            except TransferTargetError as exc:
                fail(shown, None, str(exc))
                return
            c.transfer_state, c.transfer_target, c.transfer_detail = "REQUESTED", uri, ""
            self._publish(c)
            self._log(f"REFER enviado para {uri}", c.account_id)
            declined = uri.split(":", 1)[-1].split("@", 1)[0] == "999"

            def still() -> _Call | None:
                cur = self._calls.get(call_id)
                return cur if cur is not None and cur.transfer_target == uri and cur.transfer_state else None

            def accepted() -> None:
                with self._lock:
                    cur = still()
                    if cur is None:
                        return
                    if declined:
                        cur.transfer_state, cur.transfer_target, cur.transfer_detail = "", "", ""
                        self._publish(cur)
                        fail(uri, 603, "603 Decline")
                        return
                    cur.transfer_state, cur.transfer_detail = "ACCEPTED", "180 Ringing"
                    self._publish(cur)
                    self._sched.after(self._t(1.0), done)

            def done() -> None:
                with self._lock:
                    cur = still()
                    if cur is not None:
                        self._end(cur, EndReason.TRANSFERRED, None, "Transferida")

            self._sched.after(self._t(0.4), accepted)

    def send_dtmf(self, call_id: str, digit: str) -> None:
        with self._lock:
            c = self._calls.get(call_id)
            if c is None or not c.is_active or c.state != CallState.CONNECTED:
                self._log(f"DTMF {digit} ignorado (sem chamada ativa conectada)")
                return
            self._log(f"DTMF {digit} enviado (RFC 2833)", c.account_id)

    def list_calls(self) -> list[CallStateChanged]:
        with self._lock:
            return [self._snapshot(self._calls[i]) for i in self._calls]

    # ------------------------------------------------------------ áudio / config
    def get_audio_settings(self) -> AudioSettings:
        with self._lock:
            return dataclasses.replace(self._settings.audio)

    def set_audio_settings(self, s: AudioSettings) -> None:
        with self._lock:
            self._settings.audio = dataclasses.replace(s)

    def get_audio_levels(self) -> AudioLevels:
        with self._lock:
            return self._levels

    def set_volume(self, direction: str, percent: int, *, commit: bool = True) -> None:
        if direction not in ("output", "input"):
            raise AccountError('A direção deve ser "output" ou "input".')
        if not isinstance(percent, int) or isinstance(percent, bool) or not 0 <= percent <= 100:
            raise AccountError("O volume deve ser um inteiro entre 0 e 100.")
        with self._lock:
            key = f"{direction}_volume"
            if getattr(self._levels, key) == percent:
                return
            self._levels = dataclasses.replace(self._levels, **{key: percent})
            new = self._levels
        self._emit(AudioLevelsChanged(new))

    def set_muted(self, direction: str, on: bool) -> None:
        if direction not in ("output", "input"):
            raise AccountError('A direção deve ser "output" ou "input".')
        if not isinstance(on, bool):
            raise AccountError("O mudo deve ser verdadeiro ou falso.")
        with self._lock:
            key = f"{direction}_muted"
            if getattr(self._levels, key) == on:
                return
            self._levels = dataclasses.replace(self._levels, **{key: on})
            new = self._levels
        self._emit(AudioLevelsChanged(new))

    def list_audio_devices(self) -> tuple[list[AudioDevice], list[AudioDevice]]:
        return (
            [AudioDevice("mic-demo", "Microfone (demo)", True), AudioDevice("headset-in", "Headset (demo)")],
            [AudioDevice("spk-demo", "Alto-falante (demo)", True), AudioDevice("headset-out", "Headset (demo)")],
        )

    def get_active_audio_backend(self) -> str:
        return "null (demo)"

    def get_app_settings(self) -> AppSettings:
        with self._lock:
            return dataclasses.replace(
                self._settings,
                accounts=[dataclasses.replace(a, password=None) for a in self._settings.accounts],
                audio=dataclasses.replace(self._settings.audio),
            )

    def set_app_settings(self, s: AppSettings) -> None:
        errors = validate_app_settings(s)
        if errors:
            raise ValueError(" ".join(errors))
        with self._lock:
            self._settings.max_calls = s.max_calls
            self._settings.reject_code = s.reject_code
            self._settings.single_registration = s.single_registration
            self._settings.theme = s.theme
            self._settings.ui_font = s.ui_font
            self._settings.digit_font = s.digit_font
            self._settings.close_to_tray = s.close_to_tray
            self._settings.audio = dataclasses.replace(s.audio)
            self._trace_on = bool(s.sip_trace)
            self._settings.sip_trace = self._trace_on

    def get_secret_storage_info(self) -> SecretStorageInfo:
        return SecretStorageInfo(kind="file", location=str(self._home / "secrets.json"), encrypted=False)

    def set_sip_trace(self, on: bool) -> None:
        with self._lock:
            self._trace_on = bool(on)
            self._settings.sip_trace = self._trace_on
        self._log(f"SIP trace {'ligado' if on else 'desligado'}")

    def get_sip_trace_path(self) -> Path:
        return self._home / "logs" / "sip-trace.log"

    def get_sip_trace_buffer(self) -> list[str]:
        with self._lock:
            return list(self._trace)

    # ------------------------------------------------------------ roteiro
    def _say(self, text: str) -> None:
        self._log(f"[roteiro demo] {text}")

    def _schedule_script(self) -> None:
        """Roteiro: registro, saída, call waiting, espera, alternar e encerrar (tempos em s)."""
        state: dict[str, str] = {}
        s = self._sched

        def place() -> None:
            self._say("ligando para 600 (conta padrão)")
            state["first"] = self.call("600")

        def waiting() -> None:
            first = self._calls.get(state.get("first", ""))
            if first is None or first.state != CallState.CONNECTED:
                self._say("1ª chamada não está conectada; call waiting adiado")
                s.after(self._t(3.0), waiting)
                return
            self._say("chega uma chamada em espera na conta ativa")
            state["second"] = self.simulate_incoming("1002", "Maria Souza") or ""

        def auto_answer() -> None:
            c = self._calls.get(state.get("second", ""))
            if c is not None and c.state == CallState.INCOMING:
                self._say("atendendo a 2ª chamada (a 1ª fica em espera)")
                self.answer(c.call_id)

        def switch_back() -> None:
            first = self._calls.get(state.get("first", ""))
            if first is not None and first.state == CallState.HELD:
                self._say("alternando de volta para a 1ª chamada")
                self.switch_to(first.call_id)

        def finish() -> None:
            self._say("encerrando as chamadas")
            self.hangup_all()

        s.after(self._t(3.5), place)
        s.after(self._t(12.0), waiting)
        s.after(self._t(18.0), auto_answer)
        s.after(self._t(25.0), switch_back)
        s.after(self._t(31.0), finish)
