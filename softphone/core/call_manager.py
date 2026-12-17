"""``CallManager``: política de várias chamadas (spec v2, §3.2 e §4.5). Roda no reator.

Dono das sessões, da chamada ativa (``current``), do limite, das regras R1 a R14, dos toques,
do bipe de espera, do histórico e da emissão de ``CallStateChanged``/``IncomingCall``.
``is_active`` é sempre calculado: ``call_id == current`` **e** estado em DIALING/RINGING/
ANSWERING/CONNECTED, o que garante a invariante I1 em qualquer instante do fluxo de eventos.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from softphone.core.call_session import ACTIVE_STATES, CallEnv, CallSession
from softphone.core.events import (
    AudioFailure,
    CallStateChanged,
    HistoryChanged,
    IncomingCall,
    LogLine,
    TransferFailed,
)
from softphone.core.media import MODE_ATTACHED, MODE_DETACHED, MODE_RECVONLY
from softphone.core.transactions import build_response
from softphone.core.transport import Addr
from softphone.domain.enums import CallState, Direction, EndReason, RegState
from softphone.domain.sip_message import SipMessage
from softphone.domain.sip_uri import parse_name_addr
from softphone.persistence.history_repo import HistoryEntry

if TYPE_CHECKING:
    from softphone.core.account_runtime import AccountRuntime

__all__ = ["CallManager"]

log = logging.getLogger("softphone.manager")
S = CallState

BEEP_PERIOD = 4.0


class CallManager:
    def __init__(self, env: CallEnv, *, get_runtimes: Callable[[], "list[AccountRuntime]"],
                 get_default_id: Callable[[], str | None], history: Any) -> None:
        self.env = env
        self.get_runtimes = get_runtimes
        self.get_default_id = get_default_id
        self.history = history
        self.sessions: dict[str, CallSession] = {}
        self.current: str | None = None
        self._snap_lock = threading.Lock()
        self._snaps: dict[str, CallStateChanged] = {}
        self._announced: set[str] = set()
        self._tone: str | None = None
        self._beep_timer = None
        self._beeping = False
        self._refreshing = False

    # ================================================================== utilidades
    def _emit(self, ev: Any) -> None:
        self.env.emit(ev)

    def _ev(self, text: str, account_id: str = "", call_id: str = "") -> None:
        self.env.tracer.event(text, account_id, call_id)

    def _logline(self, text: str, account_id: str = "") -> None:
        self._ev(text, account_id)
        self._emit(LogLine(text=text, account_id=account_id))

    @property
    def max_calls(self) -> int:
        return self.env.get_app_settings().max_calls

    def _live(self) -> list[CallSession]:
        return [s for s in self.sessions.values() if not s.is_ended]

    def _current_session(self) -> CallSession | None:
        s = self.sessions.get(self.current) if self.current else None
        return s if s is not None and s.state in ACTIVE_STATES else None

    def _is_active(self, s: CallSession) -> bool:
        return s.call_id == self.current and s.state in ACTIVE_STATES

    def _runtime_by_id(self, account_id: str) -> "AccountRuntime | None":
        for r in self.get_runtimes():
            if r.id == account_id:
                return r
        return None

    def _build_event(self, s: CallSession) -> CallStateChanged:
        return CallStateChanged(
            account_id=s.account_id, call_id=s.call_id, state=s.state, direction=s.direction,
            remote_number=s.remote_number, remote_name=s.remote_name, connected_at=s.connected_at,
            end_reason=s.end_reason, code=s.code, reason=s.reason, muted=s.muted,
            on_hold=s.state is S.HELD, remote_hold=s.remote_hold, is_active=self._is_active(s),
            early_media=s.early_media, account_label=s.runtime.label, sip_call_id=s.sip_call_id,
            transfer_state=s.transfer_state, transfer_target=s.transfer_target,
            transfer_detail=s.transfer_detail,
        )

    def _emit_state(self, s: CallSession) -> None:
        ev = self._build_event(s)
        with self._snap_lock:
            prev = self._snaps.get(s.call_id)
            if prev == ev:
                return
            if s.state is S.ENDED:
                self._snaps.pop(s.call_id, None)
            else:
                self._snaps[s.call_id] = ev
        self._emit(ev)

    def list_calls(self) -> list[CallStateChanged]:
        with self._snap_lock:
            return list(self._snaps.values())

    def active_calls_for(self, account_id: str) -> int:
        with self._snap_lock:
            return sum(1 for e in self._snaps.values() if e.account_id == account_id)

    # ================================================================== callbacks das sessões
    def session_changed(self, s: CallSession) -> None:
        if s.state is S.INCOMING and s.call_id not in self._announced:
            self._announced.add(s.call_id)
            cur = self._current_session()
            self._emit(IncomingCall(account_id=s.account_id, call_id=s.call_id, remote_uri=s.remote_uri,
                                    remote_name=s.remote_name, remote_number=s.remote_number,
                                    waiting=cur is not None, account_label=s.runtime.label))
        self._emit_state(s)
        self._refresh()

    def session_ended(self, s: CallSession) -> None:
        self.sessions.pop(s.call_id, None)
        self._announced.discard(s.call_id)
        if self.current == s.call_id:
            self.current = None  # sem retomada automática (R5)
        self._emit_state(s)
        self._record_history(s)
        self._refresh()

    def _record_history(self, s: CallSession) -> None:
        if s.direction is Direction.OUT:
            direction = "out"
        else:
            direction = "in" if (s.connected_at is not None or s.end_reason is EndReason.REJECTED_LOCAL) else "missed"
        duration = max(0, int(time.time() - s.connected_at)) if s.connected_at else 0
        entry = HistoryEntry(
            direction=direction, remote_number=s.remote_number, remote_name=s.remote_name,
            started_at=datetime.fromtimestamp(s.created_at, timezone.utc).isoformat(), duration_s=duration,
            end_reason=s.end_reason.value if s.end_reason else "", code=s.code,
            account_id=s.account_id, account_label=s.runtime.label,
        )
        try:
            self.history.add(entry)
        except Exception as exc:
            self._logline(f"Falha ao gravar o histórico: {exc}", s.account_id)
            return
        self._emit(HistoryChanged())

    # ================================================================== foco, mídia, toques
    def _refresh(self) -> None:
        if self._refreshing:
            return
        self._refreshing = True
        try:
            cur = self.sessions.get(self.current) if self.current else None
            if cur is not None and cur.state not in ACTIVE_STATES:
                self.current = None
            for s in list(self.sessions.values()):
                self._emit_state(s)
                s.set_media_mode(self._media_mode(s))
            self._update_tones()
            self._update_beep()
        finally:
            self._refreshing = False

    def _media_mode(self, s: CallSession) -> str:
        if s.call_id != self.current:
            return MODE_DETACHED
        if s.state is S.CONNECTED:
            return MODE_RECVONLY if s.remote_hold else MODE_ATTACHED
        if s.state in (S.DIALING, S.RINGING) and s.early_media:
            return MODE_RECVONLY
        return MODE_DETACHED

    def _update_tones(self) -> None:
        sessions = list(self.sessions.values())
        cur = self._current_session()
        want: str | None = None
        if any(s.state is S.INCOMING for s in sessions) and cur is None:
            want = "ring"
        elif cur is not None and cur.state is S.RINGING and not cur.early_media:
            want = "ringback"
        if want and not self.env.get_audio_settings().ringtone:
            want = None
        if want == self._tone:
            return
        backend = self.env.get_backend()
        try:
            if self._tone and backend is not None:
                backend.stop_ringtone()
            if want and backend is not None:
                backend.start_ringtone(self.env.get_audio_settings().output_id, want)
        except Exception as exc:
            self._emit(AudioFailure(message=f"Falha no toque ({want}): {exc}"))
        self._ev(f"toque: {self._tone or '-'} -> {want or '-'}")
        self._tone = want

    def _update_beep(self) -> None:
        cur = self._current_session()
        should = cur is not None and cur.state is S.CONNECTED and any(s.state is S.INCOMING for s in self.sessions.values())
        if should and self._beep_timer is None:
            self._beep()
        elif not should and self._beep_timer is not None:
            self._beep_timer.cancel()
            self._beep_timer = None

    def _beep(self) -> None:
        self._beep_timer = None
        cur = self._current_session()
        if cur is None or cur.state is not S.CONNECTED or not any(s.state is S.INCOMING for s in self.sessions.values()):
            return
        try:
            from softphone.audio.tones import waiting_beep

            cur.inject_tone(waiting_beep())
        except Exception as exc:
            log.warning("bipe de espera: %s", exc)
        self._beep_timer = self.env.scheduler.call_later(BEEP_PERIOD, self._beep, "waiting-beep")

    # ================================================================== R1: ligar
    def resolve_account(self, account_id: str | None) -> "tuple[AccountRuntime | None, str]":
        runtimes = [r for r in self.get_runtimes() if r.enabled]
        if account_id:
            for r in runtimes:
                if r.id == account_id:
                    return r, "conta escolhida"
            return None, "Conta indisponível ou desabilitada"
        default = self.get_default_id()
        if default:
            for r in runtimes:
                if r.id == default:
                    return r, "conta padrão"
        for r in runtimes:
            if r.reg_state is RegState.REGISTERED:
                return r, "primeira conta registrada"
        if runtimes:
            return runtimes[0], "primeira conta habilitada"
        return None, "Nenhuma conta habilitada"

    def _fail_call(self, call_id: str, number: str, account_id: str, label: str, text: str) -> None:
        self._ev(f"chamada para {number} falhou: {text}", account_id, call_id)
        self._emit(CallStateChanged(account_id=account_id, call_id=call_id, state=S.ENDED, direction=Direction.OUT,
                                    remote_number=number, remote_name="", end_reason=EndReason.FAILED, reason=text,
                                    account_label=label))

    def call(self, call_id: str, number: str, account_id: str | None) -> None:
        if not (number or "").strip():
            self._fail_call(call_id, number or "", account_id or "", "", "Informe o número")
            return
        rt, why = self.resolve_account(account_id)
        if rt is None:
            self._fail_call(call_id, number, account_id or "", "", why)
            return
        self._ev(f"chamada para {number}: {why} ({rt.label})", rt.id, call_id)
        if len(self._live()) >= self.max_calls:
            self._fail_call(call_id, number, rt.id, rt.label, f"Limite de {self.max_calls} chamada(s) simultânea(s) atingido")
            return
        if any(s.state in (S.DIALING, S.RINGING, S.ANSWERING) for s in self.sessions.values()):
            self._fail_call(call_id, number, rt.id, rt.label, "Aguarde a chamada em andamento")
            return
        if not rt.is_open:
            self._fail_call(call_id, number, rt.id, rt.label, rt.reg_reason or "Conta sem conexão")
            return
        if rt.reg_state is not RegState.REGISTERED:
            self._logline(f"Ligando pela conta {rt.label}, que não está registrada ({rt.reg_state.value})", rt.id)
        cur = self._current_session()
        if cur is not None and cur.state is S.CONNECTED:
            cur.set_hold(True)  # re-INVITE sendonly antes do INVITE da nova
        s = rt.create_session(call_id, Direction.OUT)
        self.sessions[call_id] = s
        self.current = call_id
        s.start_outgoing(number)
        self._refresh()

    # ================================================================== R2: INVITE recebido
    def on_new_invite(self, rt: "AccountRuntime", req: SipMessage, st: Any, addr: Addr) -> None:
        if len(self._live()) >= self.max_calls:
            st.respond(build_response(req, 486, to_tag=uuid.uuid4().hex[:10], user_agent=self.env.user_agent))
            self._ev(f"INVITE recusado com 486: limite de {self.max_calls} chamadas", rt.id)
            self._record_busy(rt, req)
            return
        call_id = uuid.uuid4().hex
        s = rt.create_session(call_id, Direction.IN)
        self.sessions[call_id] = s
        s.accept_incoming(req, st, addr)
        self._refresh()

    def _record_busy(self, rt: "AccountRuntime", req: SipMessage) -> None:
        number, name = "", ""
        try:
            frm = parse_name_addr(req.get("From") or "")
            number, name = frm.uri.user or frm.uri.host, frm.display_name
        except ValueError:
            pass
        try:
            self.history.add(HistoryEntry(direction="missed", remote_number=number, remote_name=name,
                                          started_at=datetime.now(timezone.utc).isoformat(),
                                          end_reason=EndReason.BUSY.value, code=486, account_id=rt.id,
                                          account_label=rt.label))
        except Exception as exc:
            self._logline(f"Falha ao gravar o histórico: {exc}", rt.id)
            return
        self._emit(HistoryChanged())

    # ================================================================== R3-R9: comandos
    def answer(self, call_id: str) -> None:
        t = self.sessions.get(call_id)
        if t is None or t.state is not S.INCOMING:
            self._ev("answer ignorado (chamada inexistente ou não está tocando)", call_id=call_id)
            return
        cur = self._current_session()
        if cur is not None and cur is not t:
            if cur.state is S.CONNECTED:
                cur.set_hold(True)
            elif cur.state in (S.DIALING, S.RINGING, S.ANSWERING):
                cur.hangup()  # não dá para segurar uma chamada não atendida (R3)
        self.current = call_id
        t.answer()
        self._refresh()

    def reject(self, call_id: str, code: int | None = None) -> None:
        s = self.sessions.get(call_id)
        if s is None:
            return
        if s.state is S.INCOMING:
            s.reject(code or self.env.get_app_settings().reject_code)
        else:
            s.hangup()
        self._refresh()

    def hangup(self, call_id: str) -> None:
        s = self.sessions.get(call_id)
        if s is None:
            return
        s.hangup()
        self._refresh()

    def hangup_all(self) -> None:
        for s in list(self.sessions.values()):
            s.hangup()
        self._refresh()

    def set_mute(self, call_id: str, on: bool) -> None:
        s = self.sessions.get(call_id)
        if s is not None and not s.is_ended:
            s.set_mute(on)

    def set_hold(self, call_id: str, on: bool) -> None:
        if not on:
            self.switch_to(call_id)
            return
        s = self.sessions.get(call_id)
        if s is None:
            return
        if s.state is S.HELD:
            return
        if s.state is not S.CONNECTED:
            self._ev(f"espera ignorada em {s.state.value}", s.account_id, call_id)
            return
        if not s.set_hold(True):
            self._ev("espera ignorada (transferência em andamento)", s.account_id, call_id)
            return
        if self.current == call_id:
            self.current = None
        self._refresh()

    def transfer(self, call_id: str, target: str) -> None:
        s = self.sessions.get(call_id)
        if s is None or s.is_ended:
            self._emit(TransferFailed(call_id=call_id, target=str(target or ""), reason="Chamada inexistente"))
            return
        s.transfer(target)
        self._refresh()

    def switch_to(self, call_id: str) -> None:
        t = self.sessions.get(call_id)
        if t is None or t.state is not S.HELD:
            self._ev("retomada ignorada: a chamada não está em espera", call_id=call_id)
            return
        if t.transfer_state:
            self._ev("retomada ignorada: transferência em andamento", t.account_id, call_id)
            return
        cur = self._current_session()
        if cur is not None and cur is not t:
            if cur.state is S.CONNECTED:
                cur.set_hold(True)
            else:
                self._emit(AudioFailure(message="Termine ou cancele a chamada atual", call_id=call_id))
                return
        self.current = call_id
        t.set_hold(False)
        self._refresh()

    def send_dtmf(self, call_id: str, digit: str) -> None:
        s = self.sessions.get(call_id)
        if s is None or call_id != self.current or s.state is not S.CONNECTED:
            self._ev(f"DTMF {digit!r} ignorado: só vale na chamada ativa conectada", call_id=call_id)
            return
        s.send_dtmf(digit)

    # ================================================================== R14: parada
    def terminate_all(self) -> None:
        """INCOMING recebe 480; as demais, BYE/CANCEL."""
        for s in list(self.sessions.values()):
            if s.state is S.INCOMING:
                s.reject(480)
            else:
                s.hangup()
        self._refresh()

    def shutdown(self) -> None:
        for s in list(self.sessions.values()):
            s.shutdown()
        if self._beep_timer:
            self._beep_timer.cancel()
            self._beep_timer = None
        backend = self.env.get_backend()
        if self._tone and backend is not None:
            try:
                backend.stop_ringtone()
            except Exception:
                pass
        self._tone = None

    @property
    def idle(self) -> bool:
        return not self._live()
