"""``CallSession``: uma chamada (diálogo + FSM + SDP + mídia). Spec v2, §4.5 e §8.

Roda toda na thread do reator. Pertence a um ``AccountRuntime`` (socket, camada de transações,
endpoint) e avisa o ``CallManager`` por ``session_changed``/``session_ended``. O manager é quem
decide o foco (chamada ativa) e o modo de mídia; a sessão só aplica (``set_media_mode``).

Transições que a FSM da §8.2 não lista são tratadas aqui sem emitir estado inválido:
180 depois de 183 (continua RINGING), CANCELLING + final diferente de 487, BYE cruzado,
2xx retransmitido (reenvia o ACK).
"""

from __future__ import annotations

import logging
import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from softphone.audio.base import AudioBackend
from softphone.config.models import AppSettings, AudioSettings
from softphone.audio.tones import dtmf_beep
from softphone.core.events import AudioFailure, AudioLevels, DtmfReceived, TransferFailed
from softphone.core.media import MODE_ATTACHED, MODE_DETACHED, MODE_RECVONLY, MediaStream
from softphone.core.rtp_ports import PortExhausted, RtpPortAllocator
from softphone.core.scheduler import Scheduler, SipTimers, Timer
from softphone.core.transactions import TracerLike, build_request, build_response
from softphone.core.transport import Addr, ResolveError
from softphone.domain import digest
from softphone.domain.call_fsm import CallEvent, transition
from softphone.domain.enums import CallState, Direction, EndReason, InvalidTransition
from softphone.domain.sdp import (
    Negotiated,
    SdpError,
    answer_direction,
    build_sdp,
    negotiate,
    new_session_id,
    parse_sdp,
)
from softphone.domain.sip_message import SipMessage, new_branch, new_call_id, new_tag
from softphone.domain.transfer import (
    TransferTargetError,
    is_refer_event,
    normalize_refer_target,
    parse_sipfrag,
    parse_subscription_state,
)
from softphone.domain.sip_uri import SipUri, SipUriError, dial_uri, format_uri, parse_name_addr, parse_uri, user_part_for_dial

__all__ = ["CallSession", "CallEnv", "ACTIVE_STATES"]

log = logging.getLogger("softphone.call")
S = CallState
E = CallEvent

ACTIVE_STATES = (S.DIALING, S.RINGING, S.ANSWERING, S.CONNECTED)
ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS"


@dataclass
class CallEnv:
    """Dependências compartilhadas por sessões, runtimes e manager."""

    scheduler: Scheduler
    timers: SipTimers
    tracer: TracerLike
    allocator: RtpPortAllocator
    get_backend: Callable[[], AudioBackend | None]
    get_audio_settings: Callable[[], AudioSettings]
    get_app_settings: Callable[[], AppSettings]
    emit: Callable[[Any], None]
    user_agent: str = "SoftphonePy/0.2"
    media_factory: Callable[..., MediaStream] = MediaStream
    get_levels: Callable[[], AudioLevels] = AudioLevels


class CallSession:
    def __init__(self, env: CallEnv, runtime: Any, manager: Any, call_id: str, direction: Direction) -> None:
        self.env = env
        self.runtime = runtime
        self.manager = manager
        self.call_id = call_id
        self.direction = direction
        self.state: CallState = S.IDLE
        self.created_at = time.time()
        # exibição
        self.remote_number = ""
        self.remote_name = ""
        self.remote_uri = ""
        self.connected_at: float | None = None
        self.end_reason: EndReason | None = None
        self.code: int | None = None
        self.reason = ""
        self.muted = False
        self.remote_hold = False
        self.early_media = False
        # diálogo
        self.sip_call_id = ""
        self.local_tag = new_tag()
        self.from_hdr = ""  # nosso lado (com tag)
        self.to_hdr = ""  # lado remoto (com tag quando conhecida)
        self.local_cseq = 0
        self.remote_cseq: int | None = None
        self.remote_target = ""
        self.route_set: list[str] = []
        self._peer_addr: Addr | None = None
        # SDP / mídia
        self.sess_id = new_session_id()
        self.sdp_version = 0
        self.neg: Negotiated | None = None
        self._offer_neg: Negotiated | None = None  # oferta do INVITE recebido
        self._no_offer = False
        self.sock = None
        self.rtp_port = 0
        self.media: MediaStream | None = None
        self._last_sent_direction = "sendrecv"
        self._dtmf_warned = False
        # INVITE
        self._invite_req: SipMessage | None = None
        self._invite_addr: Addr | None = None
        self._invite_tx = None
        self._server_tx = None
        self.cancel_pending = False
        self._cancel_sent = False
        self.provisional_seen = False
        self._pending_end: tuple[EndReason, int | None, str] | None = None
        # re-INVITE local
        self._reinv: dict | None = None
        self._reinv_dirty = False
        self._acks: dict[int, tuple[bytes, Addr]] = {}
        # retransmissão de 2xx (UAS)
        self._retx200: dict[int, dict] = {}
        self._timers: list[Timer] = []
        self._bye_tx = None
        # transferência cega (REFER)
        self.transfer_state = ""  # "", "REQUESTED", "ACCEPTED"
        self.transfer_target = ""
        self.transfer_detail = ""
        self._xfer: dict | None = None
        self._done = False  # _finish já rodou (a FSM pode chegar a ENDED um instante antes)

    # ================================================================== utilidades
    @property
    def account_id(self) -> str:
        return self.runtime.account.id

    @property
    def ep(self):
        return self.runtime.endpoint

    @property
    def layer(self):
        return self.runtime.layer

    @property
    def is_ended(self) -> bool:
        return self._done

    def _ev(self, text: str) -> None:
        self.env.tracer.event(text, self.account_id, self.call_id)

    def _later(self, delay: float, fn: Callable[[], None], name: str = "") -> Timer:
        t = self.env.scheduler.call_later(delay, fn, name)
        self._timers.append(t)
        return t

    def _fsm(self, event: CallEvent, trigger: str = "") -> bool:
        old = self.state
        try:
            new = transition(old, event)
        except InvalidTransition:
            self._ev(f"transição ignorada: {event.value} em {old.value}")
            return False
        self.state = new
        if new is not old:
            self._ev(f"{old.value} -> {new.value}" + (f" ({trigger})" if trigger else f" ({event.value})"))
        return True

    def _changed(self) -> None:
        self.manager.session_changed(self)

    def _failure(self, msg: str) -> None:
        self.env.emit(AudioFailure(message=msg, call_id=self.call_id))

    def _next_version(self) -> int:
        self.sdp_version += 1
        return self.sdp_version

    def _sdp(self, direction: str, *, answer: bool = False) -> bytes:
        neg = self.neg or self._offer_neg
        if neg is not None:
            pts = [neg.payload_type]
            dtmf = neg.dtmf_pt
        else:
            pts, dtmf = [0, 8], 101
        text = build_sdp(ip=self.ep.local_ip, port=self.rtp_port, sess_id=self.sess_id, version=self._next_version(),
                         direction=direction, payload_types=pts, dtmf_pt=dtmf)
        return text.encode("ascii")

    def _alloc_rtp(self) -> bool:
        try:
            self.sock = self.env.allocator.acquire()
        except PortExhausted as exc:
            self._ev(f"sem porta RTP: {exc}")
            return False
        self.rtp_port = self.sock.getsockname()[1]
        self._ev(f"porta RTP alocada {self.rtp_port}")
        return True

    def _ensure_media(self) -> None:
        if self.media is not None or self.sock is None:
            return
        st = self.env.get_audio_settings()
        self.media = self.env.media_factory(
            self.sock, self.env.get_backend(), st.input_id, st.output_id,
            on_failure=self._failure,
            on_dtmf=lambda d: self.env.emit(DtmfReceived(call_id=self.call_id, digit=d, account_id=self.account_id)),
            on_log=lambda t: self._ev(t), name=self.call_id[:8], levels=self.env.get_levels,
        )
        self.media.set_mute(self.muted)
        self._apply_neg_to_media()
        self.media.start()

    def _apply_neg_to_media(self) -> None:
        if self.media is not None and self.neg is not None:
            n = self.neg
            self.media.set_remote(n.remote_ip, n.remote_port, n.payload_type, n.dtmf_pt)

    def set_media_mode(self, mode: str) -> None:
        if self.media is not None:
            if mode == MODE_ATTACHED and not self.media.audio_open and self.media.mode == MODE_DETACHED:
                self._ev("áudio local anexado")
            self.media.set_mode(mode)

    def inject_tone(self, pcm: bytes) -> None:
        if self.media is not None:
            self.media.inject_tone(pcm)

    # ================================================================== saída
    def start_outgoing(self, number: str) -> None:
        ep, acct = self.ep, self.runtime.account
        self.remote_number = user_part_for_dial(number)
        user = self.remote_number
        to_uri = dial_uri(user, ep.domain)
        self.remote_uri = to_uri
        if ep.server_addr is None:
            try:
                ep.resolve()
            except ResolveError:
                self._abort_start("Não foi possível resolver o servidor")
                return
        if not self._alloc_rtp():
            self._abort_start("Sem portas RTP livres")
            return
        self.sip_call_id = new_call_id(ep.local_ip)
        self.runtime.add_dialog(self.sip_call_id, self)
        self.local_cseq = 1
        display = f'"{acct.display_name}" ' if acct.display_name else ""
        self.from_hdr = f"{display}<{ep.aor}>;tag={self.local_tag}"
        self.to_hdr = f"<{to_uri}>"
        self._fsm(E.DIAL)
        req = build_request(
            "INVITE", to_uri, via=ep.via(), from_=self.from_hdr, to=self.to_hdr, call_id=self.sip_call_id,
            cseq=self.local_cseq, contact=ep.contact_uri, user_agent=self.env.user_agent,
            extra=[("Allow", ALLOW)], body=self._sdp("sendrecv"), content_type="application/sdp",
        )
        self._invite_req = req
        self._invite_addr = ep.server_addr
        self._invite_tx = self.layer.send_request(req, ep.server_addr, self._on_invite_response, self._on_invite_timeout)
        # rede de segurança: ligação que fica em 1xx para sempre
        self._later(180.0, self._ring_timeout, "ring-timeout")
        self._changed()

    def _abort_start(self, text: str) -> None:
        self.state = S.DIALING  # só para a FSM exibir a falha de forma coerente
        self._finish(EndReason.FAILED, None, text)

    def _ring_timeout(self) -> None:
        if self.state in (S.DIALING, S.RINGING):
            self._ev("tempo máximo de toque excedido")
            self.hangup()

    # ---------------------------------------------------------------- respostas ao INVITE
    def _on_invite_timeout(self) -> None:
        self._invite_tx = None
        if self.state in (S.DIALING, S.RINGING):
            self._fsm(E.TIMEOUT, "timeout")
            self._finish(EndReason.TIMEOUT, None, "Sem resposta do servidor")
        elif self.state is S.CANCELLING:
            self._fsm(E.TIMEOUT, "timeout")
            self._finish(EndReason.CANCELLED, None, "Cancelada")

    def _on_invite_response(self, resp: SipMessage) -> None:
        if self.state is S.ENDED:
            return
        code = resp.status
        if code < 200:
            self._on_provisional(resp)
        elif code < 300:
            self._on_invite_2xx(resp)
        else:
            self._on_invite_failure(resp)

    def _on_provisional(self, resp: SipMessage) -> None:
        self.provisional_seen = True
        code = resp.status
        if self.state is S.CANCELLING:
            if self.cancel_pending:
                self.cancel_pending = False
                self._send_cancel()
            return
        if code == 100:
            return
        if self.state is S.DIALING:
            self._fsm(E.RESP_180_183, str(code))
        # 180 -> 183 (ou 180 repetido): continua RINGING, sem evento inválido
        to = parse_name_addr(resp.get("To") or "<sip:x@x>") if resp.get("To") else None
        if to is not None and to.tag and not self.remote_tag_known:
            self._set_remote_tag(to.tag)
        changed = True
        if resp.body and "sdp" in (resp.get("Content-Type") or "").lower():
            try:
                neg = negotiate(parse_sdp(resp.body))
            except SdpError:
                neg = None
            if neg is not None and neg.remote_port:
                self.neg = neg
                self._ensure_media()
                self._apply_neg_to_media()
                if not self.early_media:
                    self.early_media = True
                    self._ev(f"early media de {neg.remote_ip}:{neg.remote_port} ({neg.codec})")
        if changed:
            self._changed()

    @property
    def remote_tag_known(self) -> bool:
        return "tag=" in self.to_hdr.lower()

    def _set_remote_tag(self, tag: str) -> None:
        base = self.to_hdr.split(";tag=")[0]
        self.to_hdr = f"{base};tag={tag}"

    def _establish_uac_dialog(self, resp: SipMessage) -> None:
        to = resp.get("To") or self.to_hdr
        self.to_hdr = to
        contact = resp.get("Contact")
        if contact:
            try:
                self.remote_target = format_uri(parse_name_addr(contact.split(",")[0]).uri)
            except SipUriError:
                self.remote_target = self.remote_uri
        else:
            self.remote_target = self.remote_uri
        self.route_set = list(reversed(resp.get_list("Record-Route")))

    def _on_invite_2xx(self, resp: SipMessage) -> None:
        cseq = resp.cseq[0]
        if self.state is S.CANCELLING:
            self._establish_uac_dialog(resp)
            self._send_ack_2xx(cseq)
            self._pending_end = (EndReason.CANCELLED, None, "Cancelada")
            if self._fsm(E.RESP_2XX, "2xx após CANCEL"):
                self._send_bye()
                self._changed()
            return
        if self.state not in (S.DIALING, S.RINGING):
            # 2xx retransmitido (ou fork tardio): reenvia o ACK
            ack = self._acks.get(cseq)
            if ack:
                self.layer.send_raw(ack[0], ack[1])
            return
        self._establish_uac_dialog(resp)
        neg: Negotiated | None = self.neg
        if resp.body:
            try:
                neg = negotiate(parse_sdp(resp.body)) or neg
            except SdpError:
                neg = self.neg
        self._send_ack_2xx(cseq)
        if neg is None:
            self._ev("200 sem SDP aceitável: encerrando")
            self._pending_end = (EndReason.FAILED, 488, "Sem codec compatível")
            self.state = S.CONNECTED
            self._fsm(E.HANGUP)
            self._send_bye()
            self._changed()
            return
        self.neg = neg
        self.remote_hold = neg.remote_hold
        self._fsm(E.RESP_2XX, "200")
        self.connected_at = time.time()
        self.code, self.reason = 200, "OK"
        self._ensure_media()
        self._apply_neg_to_media()
        self._last_sent_direction = "sendrecv"
        self._changed()

    def _on_invite_failure(self, resp: SipMessage) -> None:
        code = resp.status
        if code in (401, 407) and self.state in (S.DIALING, S.RINGING):
            if self._resend_with_auth(self._invite_req, resp, self._invite_addr, self._on_invite_response,
                                      self._on_invite_timeout, is_invite=True):
                return
            self._fsm(E.RESP_3XX_6XX, str(code))
            self._finish(EndReason.FAILED, code, "credenciais inválidas" if code else "")
            return
        if self.state is S.CANCELLING:
            self._fsm(E.RESP_487 if code == 487 else E.TIMEOUT, str(code))
            self._finish(EndReason.CANCELLED, code, "Cancelada")
            return
        if self.state not in (S.DIALING, S.RINGING):
            return
        self._fsm(E.RESP_3XX_6XX, str(code))
        text = f"{code} {resp.reason}".strip()
        if code in (486, 600):
            er = EndReason.BUSY
        elif code == 603:
            er = EndReason.REJECTED_REMOTE
        elif 300 <= code < 400:
            er, text = EndReason.FAILED, f"{text} (redirecionamento não suportado)"
        elif code == 488 and self.ep.proto in ("WS", "WSS"):
            er = EndReason.FAILED
            text = "488 O servidor exige áudio WebRTC (DTLS), que este aplicativo não suporta no WebSocket"
        else:
            er = EndReason.FAILED
        self._finish(er, code, text)

    def _send_cancel(self) -> None:
        req = self._invite_req
        if req is None or self._cancel_sent:
            return
        self._cancel_sent = True
        c = build_request(
            "CANCEL", req.uri, via=req.get("Via") or "", from_=req.get("From") or "", to=req.get("To") or "",
            call_id=req.call_id, cseq=req.cseq[0], routes=req.get_all("Route"), user_agent=self.env.user_agent,
        )
        self._ev("CANCEL enviado")
        self.layer.send_request(c, self._invite_addr, self._on_cancel_response, None)
        self._later(64 * self.env.timers.t1, self._cancel_giveup, "cancel-giveup")

    def _on_cancel_response(self, resp: SipMessage) -> None:
        if resp.status >= 400 and self.state is S.CANCELLING:  # 481: a chamada já não existe
            self._fsm(E.TIMEOUT, str(resp.status))
            self._finish(EndReason.CANCELLED, resp.status, "Cancelada")

    def _cancel_giveup(self) -> None:
        if self.state is S.CANCELLING:
            self._fsm(E.TIMEOUT, "sem 487")
            self._finish(EndReason.CANCELLED, None, "Cancelada")

    # ================================================================== entrada
    def accept_incoming(self, req: SipMessage, st: Any, addr: Addr) -> bool:
        """Cria o diálogo, responde 100/180. Devolve False se a chamada foi recusada de saída (488)."""
        ep = self.ep
        self._server_tx = st
        self._invite_req = req
        self._peer_addr = addr
        self.sip_call_id = req.call_id
        self.remote_cseq = req.cseq[0]
        try:
            frm = parse_name_addr(req.get("From") or "")
            self.remote_name = frm.display_name
            self.remote_uri = format_uri(frm.uri)
            self.remote_number = frm.uri.user or frm.uri.host
        except SipUriError:
            self.remote_uri = req.get("From") or ""
            self.remote_number = ""
        to_raw = req.get("To") or f"<{ep.aor}>"
        self.from_hdr = f"{to_raw.split(';tag=')[0]};tag={self.local_tag}"
        self.to_hdr = req.get("From") or ""
        contact = req.get("Contact")
        try:
            self.remote_target = format_uri(parse_name_addr(contact.split(",")[0]).uri) if contact else self.remote_uri
        except SipUriError:
            self.remote_target = self.remote_uri
        self.route_set = list(req.get_list("Record-Route"))
        self.local_cseq = random.randint(1, 1000)
        self.runtime.add_dialog(self.sip_call_id, self)
        self._ev(f"INVITE recebido de {self.remote_number} ({self.remote_uri})")
        if req.body:
            try:
                self._offer_neg = negotiate(parse_sdp(req.body))
            except SdpError:
                self._offer_neg = None
            if self._offer_neg is None:
                self.state = S.INCOMING
                st.respond(build_response(req, 488, to_tag=self.local_tag, user_agent=self.env.user_agent,
                                          extra=[("Warning", '304 softphone "Sem codec compatível (PCMU/PCMA)"')]))
                self._finish(EndReason.FAILED, 488, "Sem codec compatível")
                return False
            self.neg = self._offer_neg
        else:
            self._no_offer = True
        self._fsm(E.INVITE_RECEIVED)
        st.respond(build_response(req, 100, user_agent=self.env.user_agent))
        st.respond(build_response(req, 180, to_tag=self.local_tag, contact=ep.contact_uri, record_route=True,
                                  user_agent=self.env.user_agent))
        self._changed()
        return True

    def answer(self) -> bool:
        if self.state is not S.INCOMING or self._invite_req is None:
            return False
        req = self._invite_req
        if not self._alloc_rtp():
            self._server_tx.respond(build_response(req, 500, to_tag=self.local_tag, extra=[("Retry-After", "5")]))
            self._fsm(E.REJECT)
            self._finish(EndReason.FAILED, 500, "Sem portas RTP livres")
            return False
        if self.neg is not None:
            self._ensure_media()
        self._fsm(E.ANSWER)
        body = self._sdp("sendrecv", answer=True)
        resp = build_response(req, 200, to_tag=self.local_tag, contact=self.ep.contact_uri, record_route=True,
                              extra=[("Allow", ALLOW)], body=body, user_agent=self.env.user_agent)
        self._server_tx.respond(resp)
        self._start_200_retx(req.cseq[0], resp.serialize(), self._ack_timeout)
        self._changed()
        return True

    def reject(self, code: int = 486) -> None:
        if self.state is not S.INCOMING or self._invite_req is None:
            return
        self._server_tx.respond(build_response(self._invite_req, code, to_tag=self.local_tag, user_agent=self.env.user_agent))
        self._fsm(E.REJECT, str(code))
        self._finish(EndReason.REJECTED_LOCAL, code, f"Rejeitada ({code})")

    def _start_200_retx(self, cseq: int, raw: bytes, giveup: Callable[[], None]) -> None:
        t1, t2 = self.env.timers.t1, self.env.timers.t2
        state = {"raw": raw, "interval": t1, "timer": None, "giveup": giveup}
        self._retx200[cseq] = state

        def fire() -> None:
            if cseq not in self._retx200:
                return
            self.layer.send_raw(raw, self._peer_addr_for_reply())
            self._ev(f"retransmit 200 OK (CSeq {cseq}) T1={state['interval']:.3g}s")
            state["interval"] = min(state["interval"] * 2, t2)
            state["timer"] = self._later(state["interval"], fire, "retx-200")

        if not getattr(self.layer.transport, "reliable", False):  # transporte confiável: sem retransmitir o 200
            state["timer"] = self._later(t1, fire, "retx-200")
        self._later(64 * t1, lambda: self._give_up_200(cseq), "ack-timeout")

    def _peer_addr_for_reply(self) -> Addr:
        return self._peer_addr or self.ep.server_addr  # type: ignore[return-value]

    def _stop_200_retx(self, cseq: int) -> bool:
        st = self._retx200.pop(cseq, None)
        if st and st["timer"]:
            st["timer"].cancel()
        return st is not None

    def _give_up_200(self, cseq: int) -> None:
        st = self._retx200.pop(cseq, None)
        if st:
            st["giveup"]()

    def _ack_timeout(self) -> None:
        if self.state is S.ANSWERING:
            self._ev("ACK não recebido")
            self._fsm(E.TIMEOUT_ACK)
            self._send_bye(fire_and_forget=True)
            self._finish(EndReason.TIMEOUT, None, "ACK não recebido")

    # ================================================================== requisições em diálogo
    def on_request(self, req: SipMessage, st: Any, addr: Addr | None = None) -> None:
        """Requisição do par dentro do diálogo (ou CANCEL). ``st`` é None para ACK."""
        m = req.method
        if addr is not None and m != "ACK":
            self._peer_addr = self._peer_addr or addr
        if m == "ACK":
            self._on_ack(req)
        elif m == "BYE":
            self._on_bye(req, st)
        elif m == "CANCEL":
            self._on_cancel(req, st)
        elif m == "INVITE":
            self._on_reinvite(req, st)
        elif m == "OPTIONS":
            st.respond(build_response(req, 200, extra=[("Allow", ALLOW)], user_agent=self.env.user_agent))
        elif m == "NOTIFY":
            self._on_notify(req, st)
        elif m in ("INFO", "MESSAGE"):
            st.respond(build_response(req, 200, user_agent=self.env.user_agent))
        else:
            st.respond(build_response(req, 405, extra=[("Allow", ALLOW)], user_agent=self.env.user_agent))

    def _on_ack(self, req: SipMessage) -> None:
        cseq = req.cseq[0]
        had = self._stop_200_retx(cseq)
        if self.state is S.ANSWERING and had:
            if self._no_offer and req.body:
                try:
                    self.neg = negotiate(parse_sdp(req.body))
                except SdpError:
                    self.neg = None
                if self.neg is not None:
                    self._ensure_media()
                    self._apply_neg_to_media()
            self._fsm(E.ACK_RECEIVED)
            self.connected_at = time.time()
            self.code, self.reason = 200, "OK"
            self._ensure_media()
            self._last_sent_direction = "sendrecv"
            self._changed()

    def _on_bye(self, req: SipMessage, st: Any) -> None:
        st.respond(build_response(req, 200, user_agent=self.env.user_agent))
        if self.state in (S.CONNECTED, S.HELD, S.ANSWERING):
            transferred = self.transfer_state == "ACCEPTED"
            self._fsm(E.BYE_RECEIVED)
            if transferred:
                self._finish(EndReason.TRANSFERRED, None, "Transferida")
            else:
                self._finish(EndReason.REMOTE_HANGUP, None, "Encerrada pelo outro lado")
        elif self.state is S.TERMINATING:  # BYE cruzado
            er, code, text = self._pending_end or (EndReason.LOCAL_HANGUP, None, "")
            self._finish(er, code, text)
        elif self.state is S.INCOMING:
            self._server_tx.respond(build_response(self._invite_req, 487, to_tag=self.local_tag))
            self._fsm(E.CANCEL_RECEIVED)
            self._finish(EndReason.MISSED, 487, "Perdida")
        elif self.state in (S.DIALING, S.RINGING, S.CANCELLING):
            self._finish(EndReason.REMOTE_HANGUP, None, "Encerrada pelo outro lado")

    def _on_cancel(self, req: SipMessage, st: Any) -> None:
        st.respond(build_response(req, 200, to_tag=self.local_tag, user_agent=self.env.user_agent))
        if self.state is S.INCOMING:
            self._server_tx.respond(build_response(self._invite_req, 487, to_tag=self.local_tag, user_agent=self.env.user_agent))
            self._fsm(E.CANCEL_RECEIVED)
            self._finish(EndReason.MISSED, 487, "Perdida")
        # já atendida: o CANCEL não tem efeito (RFC 3261 §9.2)

    def _on_reinvite(self, req: SipMessage, st: Any) -> None:
        if self.state not in (S.CONNECTED, S.HELD):
            st.respond(build_response(req, 481 if self.state is S.ENDED else 491, to_tag=self.local_tag,
                                      user_agent=self.env.user_agent))
            return
        if self._reinv is not None:  # glare: temos uma re-INVITE pendente
            st.respond(build_response(req, 491, to_tag=self.local_tag, user_agent=self.env.user_agent))
            return
        remote_cseq = req.cseq[0]
        if self.remote_cseq is not None and remote_cseq < self.remote_cseq:
            st.respond(build_response(req, 500, to_tag=self.local_tag, user_agent=self.env.user_agent))
            return
        self.remote_cseq = remote_cseq
        contact = req.get("Contact")
        if contact:
            try:
                self.remote_target = format_uri(parse_name_addr(contact.split(",")[0]).uri)
            except SipUriError:
                pass
        neg: Negotiated | None = None
        if req.body:
            try:
                neg = negotiate(parse_sdp(req.body))
            except SdpError:
                neg = None
            if neg is None:
                st.respond(build_response(req, 488, to_tag=self.local_tag, user_agent=self.env.user_agent))
                return
            self.neg = neg
            was = self.remote_hold
            self.remote_hold = neg.remote_hold
            self._apply_neg_to_media()
            if was != self.remote_hold:
                self._ev("espera remota " + ("ligada" if self.remote_hold else "desligada") + f" ({neg.remote_direction})")
            direction = answer_direction(neg.remote_direction, self.state is S.HELD)
        else:
            direction = "sendonly" if self.state is S.HELD else "sendrecv"
        body = self._sdp(direction, answer=True)
        resp = build_response(req, 200, to_tag=self.local_tag, contact=self.ep.contact_uri, record_route=True,
                              extra=[("Allow", ALLOW)], body=body, user_agent=self.env.user_agent)
        st.respond(resp)
        self._start_200_retx(remote_cseq, resp.serialize(), lambda: self._ev("ACK da re-INVITE não recebido"))
        self._changed()

    # ================================================================== comandos locais
    def hangup(self) -> None:
        s = self.state
        if s is S.INCOMING:
            self.reject(self.env.get_app_settings().reject_code)
        elif s in (S.DIALING, S.RINGING):
            self._fsm(E.HANGUP)
            if self.provisional_seen:
                self._send_cancel()
            else:
                self.cancel_pending = True
                self._ev("CANCEL adiado até a primeira resposta provisória")
            self._changed()
        elif s in (S.CONNECTED, S.HELD, S.ANSWERING):
            self._end_with_bye(EndReason.LOCAL_HANGUP, "Encerrada")
        # TERMINATING / CANCELLING / ENDED: nada a fazer

    def _end_with_bye(self, reason: EndReason, text: str) -> None:
        for cseq in list(self._retx200):
            self._stop_200_retx(cseq)
        self._pending_end = (reason, None, text)
        self._fsm(E.HANGUP)
        self._send_bye()
        self._changed()

    def _send_bye(self, fire_and_forget: bool = False) -> None:
        msg, addr = self._build_in_dialog("BYE")
        if fire_and_forget or addr is None:
            if addr is not None:
                self.layer.send_message(msg, addr)
            return
        self._bye_tx = self.layer.send_request(msg, addr, lambda r: self._on_bye_response(r, msg, addr), self._on_bye_timeout)
        self._later(64 * self.env.timers.t1 + 1, self._bye_giveup, "bye-giveup")

    def _on_bye_response(self, resp: SipMessage, orig: SipMessage, addr: Addr) -> None:
        if resp.status < 200 or self.state is S.ENDED:
            return
        if resp.status in (401, 407):
            if self._resend_with_auth(orig, resp, addr, lambda r: self._on_bye_response(r, orig, addr), self._on_bye_timeout):
                return
        er, code, text = self._pending_end or (EndReason.LOCAL_HANGUP, None, "")
        self._finish(er, code, text)

    def _on_bye_timeout(self) -> None:
        if self.state is S.TERMINATING:
            er, code, text = self._pending_end or (EndReason.LOCAL_HANGUP, None, "")
            self._finish(er, code, text or "Sem resposta ao BYE")

    def _bye_giveup(self) -> None:
        if self.state is S.TERMINATING:
            self._on_bye_timeout()

    def set_mute(self, on: bool) -> None:
        self.muted = bool(on)
        if self.media is not None:
            self.media.set_mute(self.muted)
        self._changed()

    def set_hold(self, on: bool) -> bool:
        """Espera local. Devolve False se o estado não permite (ou há transferência em andamento)."""
        if self.transfer_state:
            return False
        if on:
            if self.state is S.HELD:
                return True
            if self.state is not S.CONNECTED:
                return False
            self._fsm(E.HOLD)
        else:
            if self.state is S.CONNECTED:
                return True
            if self.state is not S.HELD:
                return False
            self._fsm(E.UNHOLD)
        self._changed()
        self._request_sdp_update()
        return True

    # ---------------------------------------------------------------- transferência cega (RFC 3515)
    def _xfer_fail(self, target: str, code: int | None, reason: str) -> None:
        self.env.emit(TransferFailed(call_id=self.call_id, target=target, code=code, reason=reason,
                                     account_id=self.account_id))

    def transfer(self, target: str) -> bool:
        """REFER cego. Só em CONNECTED/HELD. Falhas viram ``TransferFailed``; a chamada continua."""
        shown = target if isinstance(target, str) else ""
        if self.state not in (S.CONNECTED, S.HELD):
            self._xfer_fail(shown, None, "A chamada não está conectada")
            return False
        if self._xfer is not None:
            self._xfer_fail(shown, None, "Já há uma transferência em andamento")
            return False
        if self._reinv is not None:
            self._xfer_fail(shown, None, "Aguarde a conclusão da espera/retomada")
            return False
        try:
            uri = normalize_refer_target(target, self.ep.domain)
        except TransferTargetError as exc:
            self._xfer_fail(shown, None, str(exc))
            return False
        msg, addr = self._build_in_dialog("REFER", extra=[
            ("Refer-To", f"<{uri}>"), ("Referred-By", f"<{self.ep.aor}>"), ("Contact", f"<{self.ep.contact_uri}>")])
        if addr is None:
            self._xfer_fail(uri, None, "Sem rota para o outro lado")
            return False
        ctx: dict = {"target": uri, "msg": msg, "addr": addr, "tx": None, "silence": None}
        self._xfer = ctx
        self.transfer_state, self.transfer_target, self.transfer_detail = "REQUESTED", uri, ""
        self._ev(f"REFER enviado para {uri}")
        ctx["tx"] = self.layer.send_request(msg, addr, lambda r: self._on_refer_response(r, ctx),
                                            lambda: self._on_refer_timeout(ctx))
        self._changed()
        return True

    def _xfer_clear(self, keep_target: bool = False) -> None:
        ctx = self._xfer
        self._xfer = None
        if ctx is not None:
            for key in ("silence",):
                t = ctx.get(key)
                if t is not None:
                    t.cancel()
            tx = ctx.get("tx")
            if tx is not None:
                try:
                    tx.cancel()
                except Exception:
                    pass
        self.transfer_state = ""
        self.transfer_detail = ""
        if not keep_target:
            self.transfer_target = ""

    def _xfer_failed(self, ctx: dict, code: int | None, reason: str) -> None:
        if self._xfer is not ctx:
            return
        self._xfer_clear()
        self._ev(f"transferência falhou: {code or '-'} {reason}")
        self._xfer_fail(ctx["target"], code, reason)
        self._changed()

    def _arm_silence(self, ctx: dict) -> None:
        old = ctx.get("silence")
        if old is not None:
            old.cancel()
        ctx["silence"] = self._later(64 * self.env.timers.t1, lambda: self._on_xfer_silence(ctx), "refer-silence")

    def _on_xfer_silence(self, ctx: dict) -> None:
        if self._xfer is ctx and self.state in (S.CONNECTED, S.HELD):
            self._xfer_failed(ctx, None, "Sem confirmação da transferência")

    def _on_refer_timeout(self, ctx: dict) -> None:
        if self._xfer is ctx and self.transfer_state == "REQUESTED":
            self._xfer_failed(ctx, None, "Sem resposta do servidor ao REFER")

    def _on_refer_response(self, resp: SipMessage, ctx: dict) -> None:
        if self._xfer is not ctx or self.state is S.ENDED:
            return
        code = resp.status
        if code < 200:
            return
        if code < 300:
            if self.transfer_state == "REQUESTED":
                self.transfer_state = "ACCEPTED"
                self._arm_silence(ctx)
                self._changed()
            return
        if code in (401, 407):
            if self._resend_with_auth(ctx["msg"], resp, ctx["addr"], lambda r: self._on_refer_response(r, ctx),
                                      lambda: self._on_refer_timeout(ctx)):
                return
            self._xfer_failed(ctx, code, "credenciais inválidas")
            return
        self._xfer_failed(ctx, code, f"{code} {resp.reason}".strip())

    def _on_notify(self, req: SipMessage, st: Any) -> None:
        st.respond(build_response(req, 200, user_agent=self.env.user_agent))
        ctx = self._xfer
        if ctx is None or self.state not in (S.CONNECTED, S.HELD) or not is_refer_event(req.get("Event")):
            return
        sub, _ = parse_subscription_state(req.get("Subscription-State") or "active")
        frag = parse_sipfrag(req.body) if req.body else None
        if self.transfer_state == "REQUESTED":  # NOTIFY antes do 2xx do REFER: vale como aceitação
            self.transfer_state = "ACCEPTED"
        if frag is not None:
            fcode, ftext = frag
            if 200 <= fcode < 300:
                self._ev(f"transferência concluída ({fcode} {ftext})")
                self._xfer_clear(keep_target=True)
                self._end_with_bye(EndReason.TRANSFERRED, "Transferida")
                return
            if fcode >= 300:
                self._xfer_failed(ctx, fcode, f"{fcode} {ftext}".strip())
                return
            self.transfer_detail = f"{fcode} {ftext}".strip()
        if sub == "terminated":
            self._xfer_failed(ctx, frag[0] if frag else None, "Transferência encerrada sem resultado")
            return
        self._arm_silence(ctx)
        self._changed()

    def send_dtmf(self, digit: str) -> bool:
        if self.state is not S.CONNECTED or self.media is None:
            return False
        if not self.media.send_dtmf(digit):
            if not self._dtmf_warned:
                self._dtmf_warned = True
                self._failure("O outro lado não oferece telephone-event (DTMF RFC 2833)")
            return False
        self.inject_tone(dtmf_beep(digit))
        return True

    @property
    def dtmf_supported(self) -> bool:
        return self.neg is not None and self.neg.dtmf_pt is not None

    # ---------------------------------------------------------------- re-INVITE local (espera/retomada)
    def _request_sdp_update(self) -> None:
        if self._reinv is not None:
            self._reinv_dirty = True
            return
        self._send_reinvite()

    def _desired_direction(self) -> str:
        return "sendonly" if self.state is S.HELD else "sendrecv"

    def _send_reinvite(self, retry_of: dict | None = None) -> None:
        if self.state not in (S.CONNECTED, S.HELD):
            self._reinv = None
            return
        direction = self._desired_direction()
        if retry_of is None and direction == self._last_sent_direction and not self._reinv_dirty:
            return
        self._reinv_dirty = False
        msg, addr = self._build_in_dialog("INVITE", body=self._sdp(direction),
                                          extra=[("Allow", ALLOW), ("Contact", f"<{self.ep.contact_uri}>")])
        ctx = {"direction": direction, "msg": msg, "addr": addr, "tx": None}
        self._reinv = ctx
        self._ev(f"re-INVITE {direction} (o= versão {self.sdp_version}, porta {self.rtp_port})")
        ctx["tx"] = self.layer.send_request(msg, addr, lambda r: self._on_reinvite_response(r, ctx),
                                            lambda: self._on_reinvite_timeout(ctx))

    def _hold_failure_text(self, ctx: dict) -> str:
        return "Servidor recusou a espera" if ctx["direction"] == "sendonly" else "Servidor recusou a retomada"

    def _on_reinvite_response(self, resp: SipMessage, ctx: dict) -> None:
        if self._reinv is not ctx or self.state is S.ENDED:
            return
        code = resp.status
        if code < 200:
            return
        if code < 300:
            self._reinv = None
            self._send_ack_2xx(resp.cseq[0])
            self._last_sent_direction = ctx["direction"]
            if resp.body:
                try:
                    neg = negotiate(parse_sdp(resp.body))
                except SdpError:
                    neg = None
                if neg is not None and neg.remote_ip != "0.0.0.0":
                    self.neg = Negotiated(neg.remote_ip, neg.remote_port, neg.payload_type, neg.codec, neg.dtmf_pt,
                                          self.neg.remote_direction if self.neg else "sendrecv")
                    self._apply_neg_to_media()
        elif code == 491:
            delay = random.uniform(0.5, 2.0)
            self._ev(f"491 Request Pending: nova tentativa em {delay:.2f}s")
            self._later(delay, lambda: self._retry_reinvite(ctx), "reinvite-retry")
            return
        elif code in (401, 407):
            if self._resend_with_auth(ctx["msg"], resp, ctx["addr"], lambda r: self._on_reinvite_response(r, ctx),
                                      lambda: self._on_reinvite_timeout(ctx)):
                return
            self._reinv = None
            self._failure(self._hold_failure_text(ctx))
        else:
            self._reinv = None
            self._failure(self._hold_failure_text(ctx))
        if self._reinv is None and self._reinv_dirty:
            self._send_reinvite()

    def _retry_reinvite(self, ctx: dict) -> None:
        if self._reinv is ctx and self.state in (S.CONNECTED, S.HELD):
            self._reinv = None
            self._reinv_dirty = False
            self._send_reinvite(retry_of=ctx)

    def _on_reinvite_timeout(self, ctx: dict) -> None:
        if self._reinv is ctx:
            self._reinv = None
            self._failure("Sem resposta do servidor à re-INVITE")
            if self._reinv_dirty:
                self._send_reinvite()

    # ================================================================== mensagens em diálogo
    def _next_hop(self) -> tuple[str, Addr | None]:
        """(Request-URI, endereço do primeiro salto) para requisições dentro do diálogo."""
        ep = self.ep
        target = self.remote_target or self.remote_uri
        try:
            if self.route_set:
                first = parse_name_addr(self.route_set[0]).uri
                hop = ep.resolve_uri_host(first.host, first.port)
            else:
                t = parse_uri(target)
                hop = ep.resolve_uri_host(t.host, t.port)
        except (SipUriError, ResolveError):
            hop = ep.server_addr or self._peer_addr
        return target, hop

    def _build_in_dialog(self, method: str, *, cseq: int | None = None, body: bytes = b"",
                         extra: list[tuple[str, str]] | None = None) -> tuple[SipMessage, Addr | None]:
        if cseq is None:
            self.local_cseq += 1
            cseq = self.local_cseq
        uri, hop = self._next_hop()
        msg = build_request(method, uri, via=self.ep.via(), from_=self.from_hdr, to=self.to_hdr, call_id=self.sip_call_id,
                            cseq=cseq, routes=self.route_set, user_agent=self.env.user_agent, extra=extra or [],
                            body=body, content_type="application/sdp" if body else None)
        return msg, hop

    def _send_ack_2xx(self, cseq: int) -> None:
        msg, addr = self._build_in_dialog("ACK", cseq=cseq)
        if addr is None:
            return
        raw = msg.serialize()
        self._acks[cseq] = (raw, addr)
        if len(self._acks) > 8:
            self._acks.pop(next(iter(self._acks)))
        self.layer.send_raw(raw, addr)

    def on_response(self, resp: SipMessage, addr: Addr | None = None) -> None:
        """Resposta sem transação (2xx retransmitido): reenvia o ACK."""
        if resp.status < 200 or resp.status >= 300 or resp.cseq[1] != "INVITE":
            return
        ack = self._acks.get(resp.cseq[0])
        if ack:
            self._ev("2xx retransmitido: reenviando ACK")
            self.layer.send_raw(ack[0], ack[1])

    def _resend_with_auth(self, orig: SipMessage | None, resp: SipMessage, addr: Addr | None,
                          on_response: Callable[[SipMessage], None], on_timeout: Callable[[], None] | None,
                          is_invite: bool = False) -> bool:
        if orig is None or addr is None:
            return False
        hdr = "WWW-Authenticate" if resp.status == 401 else "Proxy-Authenticate"
        raw = resp.get(hdr)
        if raw is None:
            return False
        try:
            ch = digest.parse_challenge(raw)
            if (ch.algorithm or "MD5").upper() not in ("MD5", "MD5-SESS"):
                raise digest.UnsupportedAlgorithm(ch.algorithm)
        except digest.DigestError as exc:
            self._ev(f"desafio não suportado: {exc}")
            return False
        auth_name = "Authorization" if resp.status == 401 else "Proxy-Authorization"
        if orig.get(auth_name) is not None and not ch.stale:
            return False  # segunda vez: credenciais inválidas
        password = self.runtime.password
        if password is None:
            return False
        try:
            value = digest.build_authorization(ch, username=self.ep.auth_user, password=password, method=orig.method, uri=orig.uri)
        except digest.DigestError:
            return False
        new = SipMessage(method=orig.method, uri=orig.uri, headers=[h for h in orig.headers if h[0] not in (auth_name, "Via", "CSeq")],
                         body=orig.body)
        new.prepend("Via", self.ep.via())
        self.local_cseq += 1
        new.add("CSeq", f"{self.local_cseq} {orig.method}")
        new.add(auth_name, value)
        if is_invite:
            self._invite_req = new
            self._invite_tx = self.layer.send_request(new, addr, on_response, on_timeout)
        else:
            self.layer.send_request(new, addr, on_response, on_timeout)
            if self._reinv is not None and self._reinv.get("msg") is orig:
                self._reinv["msg"] = new
            if self._xfer is not None and self._xfer.get("msg") is orig:
                self._xfer["msg"] = new
        return True

    # ================================================================== fim
    def _finish(self, reason: EndReason, code: int | None, text: str) -> None:
        if self._done:
            return
        self._done = True
        self.state = S.ENDED
        self.end_reason = reason
        if code is not None:
            self.code = code
        self.reason = text
        for t in self._timers:
            t.cancel()
        self._timers.clear()
        self._retx200.clear()
        for tx in (self._invite_tx, self._bye_tx):
            if tx is not None:
                try:
                    tx.cancel()
                except Exception:
                    pass
        self._reinv = None
        self._xfer_clear(keep_target=reason is EndReason.TRANSFERRED)
        self._close_media()
        self.runtime.remove_dialog(self.sip_call_id, self)
        self._ev(f"ENDED {reason.value}" + (f" ({code})" if code else "") + (f" {text}" if text else ""))
        self.manager.session_ended(self)

    def _close_media(self) -> None:
        if self.media is not None:
            try:
                self.media.stop()
            except Exception:
                log.exception("erro ao parar mídia")
            self.media = None
        if self.sock is not None:
            self._ev(f"porta RTP {self.rtp_port} liberada")
            self.env.allocator.release(self.sock)
            self.sock = None

    def shutdown(self) -> None:
        """Libera tudo sem sinalização (fechamento forçado do serviço)."""
        if not self._done:
            self._finish(EndReason.LOCAL_HANGUP, None, "Encerrada")
