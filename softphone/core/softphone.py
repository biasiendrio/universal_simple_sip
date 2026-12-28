"""``SoftphoneService``: implementa ``SoftphoneAPI`` (spec v2, §3.4 e §4.7).

Reator de thread única alimentado por fila: comandos da API, datagramas dos transportes e
timers do ``Scheduler``. Os comandos só enfileiram; ``set_account``/``remove_account`` validam
de forma síncrona (``AccountError``) e aplicam a persistência e a rede no reator.
"""

from __future__ import annotations

import copy
import dataclasses
import logging
import queue
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from softphone.audio.base import AudioBackend, AudioDevice
from softphone.audio.null_backend import NullBackend
from softphone.config.models import (
    NETWORK_FIELDS,
    Account,
    AppSettings,
    AudioSettings,
    new_account_id,
    account_warnings,
    validate_account,
    validate_app_settings,
)
from softphone.config.paths import db_path
from softphone.config.secrets import SecretStorageInfo, SecretStore, create_secret_store, password_key
from softphone.config.store import ConfigStore
from softphone.core.account_runtime import AccountRuntime, account_label
from softphone.core.api import AccountError, AccountStatus
from softphone.core.call_manager import CallManager
from softphone.core.call_session import CallEnv
from softphone.core.events import (
    AccountsChanged,
    AudioLevels,
    AudioLevelsChanged,
    CallStateChanged,
    ContactsChanged,
    LogLine,
)
from softphone.core.rtp_ports import RtpPortAllocator
from softphone.core.scheduler import Scheduler, SipTimers
from softphone.core.siptrace import SipTracer
from softphone.core.transport import Addr, Transport, UdpTransport
from softphone.domain.enums import RegState
from softphone.persistence import db as dbmod
from softphone.persistence.contacts_repo import ContactsRepository
from softphone.persistence.history_repo import HistoryRepository

__all__ = ["SoftphoneService", "SipTimers"]

log = logging.getLogger("softphone.service")

DTMF_DIGITS = set("0123456789*#ABCD")
LOOP_CAP = 0.1


def _default_transport(account: Account) -> Transport:
    return UdpTransport(port=account.local_port)


class SoftphoneService:
    def __init__(self, *, settings_dir: Path, transport_factory: Callable[[Account], Transport] | None = None,
                 audio_backend: AudioBackend | None = None, clock: Callable[[], float] = time.monotonic,
                 timers: SipTimers | None = None, rtp_port_range: tuple[int, int] | None = (40000, 40199),
                 user_agent: str = "SoftphonePy/0.2", stop_timeout: float = 3.0,
                 secret_store: SecretStore | None = None,
                 backend_factory: Callable[[str, Callable[[str], None]], AudioBackend] | None = None,
                 media_factory: Callable[..., Any] | None = None, keyring_module: Any = None,
                 ws_transport_factory: Callable[[Account], Transport] | None = None) -> None:
        self.settings_dir = Path(settings_dir)
        self.stop_timeout = stop_timeout
        self.events: queue.Queue = queue.Queue()
        self._lock = threading.RLock()
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._started = False
        self._stopped = False
        self._stopping = False
        self._stop_done = threading.Event()
        self._stop_deadline = 0.0
        self._stop_pending = 0
        self.scheduler = Scheduler(clock)
        self.timers = timers or SipTimers()
        self.transport_factory = transport_factory or _default_transport
        self.ws_transport_factory = ws_transport_factory  # None: o AccountRuntime usa o WsTransport real
        self._backend_factory = backend_factory
        # persistência
        self._config = ConfigStore(self.settings_dir)
        self._settings: AppSettings = self._config.load()
        self._secrets: SecretStore = secret_store or create_secret_store(self.settings_dir, keyring_module=keyring_module, log=self._log_text)
        self._passwords: dict[str, str] = {}
        for a in self._settings.accounts:
            pw = self._secrets.get(password_key(a.id))
            if pw is not None:
                self._passwords[a.id] = pw
        self._injected_backend = audio_backend
        # níveis globais: imutável, trocado por atribuição (a thread de mídia lê sem lock); mudos sempre zerados
        self._settings.audio.output_muted = False
        self._settings.audio.input_muted = False
        self._volume_dirty = False  # volume mudou com commit=False e ainda não foi gravado
        self._levels = AudioLevels(output_volume=self._settings.audio.output_volume,
                                   input_volume=self._settings.audio.input_volume)
        self._conn = dbmod.open_database(db_path(self.settings_dir))
        try:
            self._init_runtime(audio_backend, backend_factory, rtp_port_range, media_factory, user_agent)
        except BaseException:
            try:
                self._conn.close()
            except Exception:
                pass
            tracer = getattr(self, "tracer", None)
            if tracer is not None:
                try:
                    tracer.close()
                except Exception:
                    pass
            raise

    def _init_runtime(self, audio_backend: AudioBackend | None, backend_factory: Callable[..., AudioBackend] | None,
                      rtp_port_range: tuple[int, int] | None, media_factory: Callable[..., Any] | None,
                      user_agent: str) -> None:
        self.history = HistoryRepository(self._conn)
        self.contacts = ContactsRepository(self._conn)
        # rastreio (antes do áudio: o backend_factory já loga via _log_text)
        self.tracer = SipTracer(self.settings_dir, sink=self.events.put)
        self.tracer.set_stream(self._settings.sip_trace)
        # áudio
        if audio_backend is None:
            if backend_factory is not None:
                audio_backend = backend_factory(self._settings.audio.backend, self._log_text)
            else:
                audio_backend = NullBackend()
        self._backend: AudioBackend = audio_backend
        # núcleo
        self.allocator = RtpPortAllocator(rtp_port_range)
        env_kwargs: dict[str, Any] = {}
        if media_factory is not None:
            env_kwargs["media_factory"] = media_factory
        self.env = CallEnv(scheduler=self.scheduler, timers=self.timers, tracer=self.tracer, allocator=self.allocator,
                           get_backend=lambda: self._backend, get_audio_settings=lambda: self._settings.audio,
                           get_app_settings=lambda: self._settings, get_levels=lambda: self._levels, emit=self._emit, user_agent=user_agent, **env_kwargs)
        self.manager = CallManager(self.env, get_runtimes=self._runtimes_in_order,
                                   get_default_id=lambda: self._settings.default_account_id, history=self.history)
        self._runtimes: dict[str, AccountRuntime] = {}
        for a in self._settings.accounts:
            self._make_runtime(a)

    # ================================================================== infraestrutura
    def _emit(self, ev: Any) -> None:
        self.events.put(ev)

    def _log_text(self, text: str, account_id: str = "") -> None:
        tracer = getattr(self, "tracer", None)  # pode faltar durante o __init__ (log do cofre de segredos)
        if tracer is not None:
            tracer.event(text, account_id)
        self._emit(LogLine(text=text, account_id=account_id))

    def _post(self, fn: Callable[[], None]) -> None:
        self._q.put(("cmd", fn))

    def _post_datagram(self, account_id: str, data: bytes, addr: Addr) -> None:
        self._q.put(("dgram", account_id, data, addr))

    def _make_runtime(self, a: Account) -> AccountRuntime:
        rt = AccountRuntime(a, self._passwords.get(a.id), env=self.env, manager=self.manager,
                            transport_factory=self.transport_factory, post_datagram=self._post_datagram, sink=self._emit,
                            post_cmd=self._post, ws_transport_factory=self.ws_transport_factory)
        rt.register_on_open = self._auto_register(a.id)
        self._runtimes[a.id] = rt
        return rt

    # ------------------------------------------------------------------ registro único
    def _active_account_id(self) -> str | None:
        """Conta ativa: ``default_account_id`` se existir e estiver habilitada; senão a primeira habilitada."""
        with self._lock:
            enabled = [a.id for a in self._settings.accounts if a.enabled]
            default = self._settings.default_account_id
        if default in enabled:
            return default
        return enabled[0] if enabled else None

    def _auto_register(self, account_id: str) -> bool:
        """``True`` se ``open()`` da conta deve registrar sozinha (sempre fora do modo de registro único)."""
        return not self._settings.single_registration or account_id == self._active_account_id()

    def _sync_register_flags(self) -> None:
        for rt in list(self._runtimes.values()):
            rt.register_on_open = self._auto_register(rt.id)

    def _runtimes_in_order(self) -> list[AccountRuntime]:
        with self._lock:
            ids = [a.id for a in self._settings.accounts]
        return [self._runtimes[i] for i in ids if i in self._runtimes]

    def _persist(self) -> None:
        try:
            with self._lock:
                snapshot = copy.deepcopy(self._settings)
            for a in snapshot.accounts:
                a.password = None
            self._config.save(snapshot)
        except Exception as exc:
            self._log_text(f"Falha ao gravar a configuração: {exc}")

    # ================================================================== reator
    def _loop(self) -> None:
        while True:
            timeout = self.scheduler.timeout(LOOP_CAP)
            timeout = LOOP_CAP if timeout is None else min(timeout, LOOP_CAP)
            if self._stopping:
                timeout = min(timeout, 0.01)
            try:
                item = self._q.get(timeout=timeout)
            except queue.Empty:
                item = None
            try:
                if item is not None:
                    kind = item[0]
                    if kind == "stop":
                        break
                    if kind == "cmd":
                        item[1]()
                    elif kind == "dgram":
                        rt = self._runtimes.get(item[1])
                        if rt is not None:
                            rt.handle_datagram(item[2], item[3])
                self.scheduler.run_due()
                if self._stopping:
                    self._check_stop()
            except Exception as exc:  # o reator não morre calado
                log.exception("erro no reator")
                self._log_text(f"Erro interno: {exc!r}")
        # esvazia o que sobrou sem executar

    def start(self) -> None:
        with self._lock:
            if self._started or self._stopped:
                return
            self._started = True
        self._thread = threading.Thread(target=self._loop, name="softphone-reactor", daemon=True)
        self._thread.start()
        self._post(self._open_all)

    def _open_all(self) -> None:
        self._sync_register_flags()
        for rt in list(self._runtimes.values()):
            if rt.enabled:
                rt.open()  # no registro único, só a conta ativa registra; as demais só abrem o socket

    def stop(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            started = self._started
        deadline = time.monotonic() + self.stop_timeout
        if started and self._thread is not None:
            self._stop_deadline = deadline
            self._post(self._begin_stop)
            self._stop_done.wait(max(0.0, deadline - time.monotonic()) + 0.5)
            self._q.put(("stop",))
            self._thread.join(timeout=max(0.2, deadline - time.monotonic()))
        self.allocator.close_all()
        self.tracer.close()
        try:
            self._conn.close()
        except Exception:
            pass

    def _begin_stop(self) -> None:
        self._stopping = True
        self.manager.terminate_all()
        rts = list(self._runtimes.values())
        self._stop_pending = len(rts)

        def done() -> None:
            self._stop_pending -= 1

        for rt in rts:
            rt.unregister(done)

    def _check_stop(self) -> None:
        if not self._stopping:
            return
        if (self.manager.idle and self._stop_pending <= 0) or time.monotonic() >= self._stop_deadline:
            self._stopping = False
            self.manager.shutdown()
            for rt in list(self._runtimes.values()):
                rt.close(force=True)
            self._stop_done.set()

    # ================================================================== contas
    def _copy_account(self, a: Account) -> Account:
        c = copy.copy(a)
        c.password = None
        return c

    def list_accounts(self) -> list[Account]:
        with self._lock:
            return [self._copy_account(a) for a in self._settings.accounts]

    def get_account(self, account_id: str) -> Account | None:
        with self._lock:
            for a in self._settings.accounts:
                if a.id == account_id:
                    return self._copy_account(a)
        return None

    def set_account(self, account: Account) -> str:
        new = copy.copy(account)
        password = new.password
        new.password = None
        if not new.id:
            new.id = new_account_id()
        new.username = (new.username or "").strip()
        new.domain = (new.domain or "").strip()
        new.server = (new.server or "").strip()
        new.ws_url = (new.ws_url or "").strip() if isinstance(new.ws_url, str) else new.ws_url
        if not new.label:
            new.label = f"{new.username}@{new.domain or new.server}"
        with self._lock:
            idx = next((i for i, a in enumerate(self._settings.accounts) if a.id == new.id), None)
            others = [a for a in self._settings.accounts if a.id != new.id]
            errors = validate_account(new, others)
            if errors:
                raise AccountError(" ".join(errors))
            old = self._settings.accounts[idx] if idx is not None else None
            if old is not None and self.manager.active_calls_for(old.id) > 0:
                if any(getattr(old, f) != getattr(new, f) for f in NETWORK_FIELDS):
                    raise AccountError("Encerre as chamadas da conta antes")
            if idx is None:
                self._settings.accounts.append(new)
            else:
                self._settings.accounts[idx] = new
            if password is not None:
                if password == "":
                    self._passwords.pop(new.id, None)
                else:
                    self._passwords[new.id] = password
            pw_now = self._passwords.get(new.id)
        self._post(lambda: self._apply_account(new, pw_now, password, old is None))
        return new.id

    def _apply_account(self, a: Account, pw_now: str | None, pw_change: str | None, created: bool) -> None:
        for warning in account_warnings(a):
            self._log_text(warning, a.id)
        key = password_key(a.id)
        try:
            if pw_change is not None:
                if pw_change == "":
                    self._secrets.delete(key)
                else:
                    self._secrets.set(key, pw_change)
        except Exception as exc:
            self._log_text(f"Falha ao gravar a senha: {exc}", a.id)
        self._persist()
        self._sync_register_flags()
        rt = self._runtimes.get(a.id)
        if rt is None:
            rt = self._make_runtime(a)
            if a.enabled and self._started:
                rt.open()
        else:
            was_failed = rt.reg_state is RegState.FAILED
            rt.update_account(a, pw_now)
            if a.enabled and not rt.is_open and self._started:
                rt.open()
            elif pw_change is not None and was_failed and rt.is_open and self._auto_register(a.id):
                rt.register()
        self._emit(AccountsChanged())

    def remove_account(self, account_id: str) -> None:
        with self._lock:
            acc = next((a for a in self._settings.accounts if a.id == account_id), None)
            if acc is None:
                return
            if self.manager.active_calls_for(account_id) > 0:
                raise AccountError("Encerre as chamadas da conta antes")
            self._settings.accounts = [a for a in self._settings.accounts if a.id != account_id]
            if self._settings.default_account_id == account_id:
                self._settings.default_account_id = None
            self._passwords.pop(account_id, None)
        self._post(lambda: self._apply_remove(account_id))

    def _apply_remove(self, account_id: str) -> None:
        self._sync_register_flags()
        rt = self._runtimes.get(account_id)  # continua no dicionário até o unREGISTER terminar (recebe respostas)

        def finish() -> None:
            self._runtimes.pop(account_id, None)
            try:
                self._secrets.delete(password_key(account_id))
            except Exception as exc:
                self._log_text(f"Falha ao apagar a senha: {exc}", account_id)
            try:
                self.contacts.clear_account(account_id)
                self._emit(ContactsChanged())
            except Exception as exc:
                self._log_text(f"Falha ao limpar contatos da conta: {exc}", account_id)
            self._persist()
            self._emit(AccountsChanged())

        self._persist()
        self._emit(AccountsChanged())
        if rt is not None:
            rt.close(on_done=finish, timeout=min(2.0, self.stop_timeout))
        else:
            finish()

    def set_default_account(self, account_id: str | None) -> None:
        with self._lock:
            if account_id is not None and not any(a.id == account_id for a in self._settings.accounts):
                raise AccountError("Conta inexistente")
            self._settings.default_account_id = account_id

        def run() -> None:
            self._sync_register_flags()
            self._persist()
            self._emit(AccountsChanged())

        self._post(run)

    def get_default_account_id(self) -> str | None:
        return self._settings.default_account_id

    def get_account_statuses(self) -> list[AccountStatus]:
        with self._lock:
            accounts = list(self._settings.accounts)
            default = self._settings.default_account_id
            passwords = set(k for k, v in self._passwords.items() if v)
        out = []
        for a in accounts:
            rt = self._runtimes.get(a.id)
            state = rt.reg_state if rt else RegState.UNREGISTERED
            out.append(AccountStatus(account_id=a.id, state=state, code=rt.reg_code if rt else None,
                                     reason=rt.reg_reason if rt else "", has_password=a.id in passwords,
                                     is_default=a.id == default, active_calls=self.manager.active_calls_for(a.id),
                                     path=rt.path if rt else "", path_note=rt.path_note if rt else ""))
        return out

    def register(self, account_id: str | None = None) -> None:
        """``None`` = todas as habilitadas; no registro único, só a conta ativa.

        No registro único, ``register(id)`` desregistra as demais contas (só o REGISTER ``expires=0``: o
        socket e as chamadas em andamento delas continuam), grava ``default_account_id = id`` e registra ``id``.
        """
        def run() -> None:
            if self._settings.single_registration:
                self._register_single(account_id)
                return
            for rt in self._targets(account_id):
                if rt.enabled:
                    rt.register()
        self._post(run)

    def _register_single(self, account_id: str | None) -> None:
        if account_id is not None:
            with self._lock:
                chosen = next((a for a in self._settings.accounts if a.id == account_id), None)
            if chosen is None or not chosen.enabled:
                return
            target_id = account_id
        else:
            target_id = self._active_account_id()
            if target_id is None:
                return
        with self._lock:
            changed = account_id is not None and self._settings.default_account_id != target_id
            if changed:
                self._settings.default_account_id = target_id
        self._sync_register_flags()
        for rt in self._runtimes_in_order():
            if rt.id != target_id and rt.reg_state in (RegState.REGISTERED, RegState.REGISTERING, RegState.FAILED):
                rt.unregister()
        target = self._runtimes.get(target_id)
        if target is not None:
            target.register()
        if changed:
            self._persist()
            self._emit(AccountsChanged())

    def unregister(self, account_id: str | None = None) -> None:
        def run() -> None:
            for rt in self._targets(account_id):
                rt.unregister()
        self._post(run)

    def _targets(self, account_id: str | None) -> list[AccountRuntime]:
        rts = self._runtimes_in_order()
        if account_id is None:
            return [r for r in rts if r.enabled]
        return [r for r in rts if r.id == account_id]

    # ================================================================== chamadas
    def call(self, number: str, account_id: str | None = None) -> str:
        call_id = uuid.uuid4().hex
        self._post(lambda: self.manager.call(call_id, number, account_id))
        return call_id

    def answer(self, call_id: str) -> None:
        self._post(lambda: self.manager.answer(call_id))

    def reject(self, call_id: str, code: int | None = None) -> None:
        self._post(lambda: self.manager.reject(call_id, code))

    def hangup(self, call_id: str) -> None:
        self._post(lambda: self.manager.hangup(call_id))

    def hangup_all(self) -> None:
        self._post(self.manager.hangup_all)

    def set_mute(self, call_id: str, on: bool) -> None:
        self._post(lambda: self.manager.set_mute(call_id, on))

    def set_hold(self, call_id: str, on: bool) -> None:
        self._post(lambda: self.manager.set_hold(call_id, on))

    def switch_to(self, call_id: str) -> None:
        self._post(lambda: self.manager.switch_to(call_id))

    def send_dtmf(self, call_id: str, digit: str) -> None:
        d = (digit or "").upper()
        if len(d) != 1 or d not in DTMF_DIGITS:
            self._post(lambda: self.tracer.event(f"DTMF inválido ignorado: {digit!r}", call_id=call_id))
            return
        self._post(lambda: self.manager.send_dtmf(call_id, d))

    def transfer(self, call_id: str, target: str) -> None:
        self._post(lambda: self.manager.transfer(call_id, target))

    def list_calls(self) -> list[CallStateChanged]:
        return self.manager.list_calls()

    # ================================================================== áudio, configurações, trace
    def get_audio_settings(self) -> AudioSettings:
        with self._lock:
            return copy.copy(self._settings.audio)

    def set_audio_settings(self, s: AudioSettings) -> None:
        with self._lock:
            lv = self._levels
            new_audio = copy.copy(s)  # os níveis do objeto recebido são ignorados: valem os atuais
            new_audio.output_volume, new_audio.input_volume = lv.output_volume, lv.input_volume
            new_audio.output_muted, new_audio.input_muted = lv.output_muted, lv.input_muted
            errors = validate_app_settings(AppSettings(audio=new_audio))
            if errors:
                raise AccountError(" ".join(errors))
            changed = s.backend != self._settings.audio.backend and self._injected_backend is None
            self._settings.audio = new_audio

        def run() -> None:
            if changed and self._backend_factory is not None:
                self._backend = self._backend_factory(s.backend, self._log_text)
                self._log_text(f"Backend de áudio efetivo: {self._backend.name}")
            self._persist()

        self._post(run)

    def get_audio_levels(self) -> AudioLevels:
        return self._levels

    @staticmethod
    def _check_direction(direction: str) -> None:
        if direction not in ("output", "input"):
            raise AccountError('A direção deve ser "output" ou "input".')

    def set_volume(self, direction: str, percent: int, *, commit: bool = True) -> None:
        self._check_direction(direction)
        if not isinstance(percent, int) or isinstance(percent, bool) or not 0 <= percent <= 100:
            raise AccountError("O volume deve ser um inteiro entre 0 e 100.")
        key = f"{direction}_volume"
        with self._lock:
            old = self._levels
            changed = getattr(old, key) != percent
            if changed:
                self._levels = dataclasses.replace(old, **{key: percent})
                setattr(self._settings.audio, key, percent)
            new = self._levels
        if changed:
            self._emit(AudioLevelsChanged(new))
        if commit and (changed or self._volume_dirty):
            self._volume_dirty = False
            self._post(self._persist)
        elif changed:
            self._volume_dirty = True

    def set_muted(self, direction: str, on: bool) -> None:
        self._check_direction(direction)
        if not isinstance(on, bool):
            raise AccountError("O mudo deve ser verdadeiro ou falso.")
        key = f"{direction}_muted"
        with self._lock:
            old = self._levels
            if getattr(old, key) == on:
                return
            self._levels = dataclasses.replace(old, **{key: on})
            new = self._levels
        self._emit(AudioLevelsChanged(new))

    def list_audio_devices(self) -> tuple[list[AudioDevice], list[AudioDevice]]:
        b = self._backend
        try:
            return list(b.list_inputs()), list(b.list_outputs())
        except Exception as exc:
            self._log_text(f"Falha ao listar dispositivos de áudio: {exc}")
            return [], []

    def get_active_audio_backend(self) -> str:
        return self._backend.name

    def get_app_settings(self) -> AppSettings:
        with self._lock:
            s = copy.deepcopy(self._settings)
        for a in s.accounts:
            a.password = None
        return s

    def set_app_settings(self, s: AppSettings) -> None:
        errors = validate_app_settings(s)
        if errors:
            raise AccountError(" ".join(errors))
        with self._lock:
            turned_on = s.single_registration and not self._settings.single_registration
            self._settings.max_calls = s.max_calls
            self._settings.reject_code = s.reject_code
            self._settings.sip_trace = s.sip_trace
            self._settings.single_registration = s.single_registration
            self._settings.theme = s.theme
            self._settings.ui_font = s.ui_font
            self._settings.digit_font = s.digit_font
            self._settings.close_to_tray = s.close_to_tray
        self.tracer.set_stream(s.sip_trace)

        def run() -> None:
            self._sync_register_flags()
            if turned_on and self._started:  # passou a valer: só a conta ativa fica registrada
                self._register_single(None)
            self._persist()

        self._post(run)

    def get_secret_storage_info(self) -> SecretStorageInfo:
        return self._secrets.info()

    def set_sip_trace(self, on: bool) -> None:
        with self._lock:
            self._settings.sip_trace = bool(on)
        self.tracer.set_stream(on)
        self._post(self._persist)

    def get_sip_trace_path(self) -> Path:
        return self.tracer.get_path()

    def get_sip_trace_buffer(self) -> list[str]:
        return self.tracer.get_buffer()
