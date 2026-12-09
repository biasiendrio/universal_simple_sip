"""Bancada síncrona do núcleo (sem threads de rede): ``CallManager`` + ``AccountRuntime`` + ``CallSession``
sobre ``FakeTransport`` e ``FakeClock``, com mídia falsa e um 'par' (``Peer``) roteirizável.

Usada por ``test_call_session``, ``test_call_manager`` e ``test_call_manager_fuzz``. Nada aqui toca
chaveiro, rede externa, áudio real ou porta fixa (os sockets RTP vêm do ``RtpPortAllocator`` em modo efêmero).
"""

from __future__ import annotations

import uuid
from typing import Any

from softphone.audio.null_backend import NullBackend
from softphone.config.models import Account, AppSettings, AudioSettings
from softphone.core.account_runtime import AccountRuntime
from softphone.core.call_manager import CallManager
from softphone.core.call_session import CallEnv
from softphone.core.events import (
    AudioFailure,
    CallStateChanged,
    DtmfReceived,
    HistoryChanged,
    IncomingCall,
    LogLine,
    RegistrationChanged,
)
from softphone.core.rtp_ports import RtpPortAllocator
from softphone.core.scheduler import Scheduler, SipTimers
from softphone.core.transactions import build_response
from softphone.core.transport import FakeTransport
from softphone.domain.enums import CallState
from softphone.domain.sdp import build_sdp, parse_sdp
from softphone.domain.sip_message import SipMessage, new_branch, new_tag, parse_message
from softphone.domain.sip_uri import parse_name_addr
from softphone.persistence import db as dbmod
from softphone.persistence.history_repo import HistoryRepository
from tests.helpers import FakeClock, make_account

T = SipTimers(t1=0.5, t2=4.0, t4=5.0)
S = CallState


class FakeMedia:
    """Substitui ``MediaStream`` (mesma assinatura). Não abre thread; registra tudo para os asserts."""

    instances: list["FakeMedia"] = []

    def __init__(self, sock, backend, input_id=None, output_id=None, *, on_failure=None, on_dtmf=None, on_log=None,
                 name: str = "", **kw: Any) -> None:
        self.sock = sock
        self.local_port = sock.getsockname()[1]
        self.on_failure = on_failure
        self.on_dtmf = on_dtmf
        self.modes: list[str] = []
        self.mode = "detached"
        self.remote: tuple | None = None
        self.payload_type = 0
        self.dtmf_pt: int | None = None
        self.muted = False
        self.tones: list[bytes] = []
        self.dtmf_sent: list[str] = []
        self.started = False
        self.stopped = False
        self.audio_open = False
        FakeMedia.instances.append(self)

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def set_mode(self, mode: str) -> None:
        if mode != self.mode:
            self.modes.append(mode)
        self.mode = mode
        self.audio_open = mode == "attached"

    def set_remote(self, ip, port, payload_type, dtmf_pt) -> None:
        self.remote = (ip, port)
        self.payload_type = payload_type
        self.dtmf_pt = dtmf_pt

    def set_mute(self, on: bool) -> None:
        self.muted = bool(on)

    def inject_tone(self, pcm: bytes) -> None:
        self.tones.append(pcm)

    def send_dtmf(self, digit: str, duration_ms: int = 160) -> bool:
        if self.dtmf_pt is None:
            return False
        self.dtmf_sent.append(digit)
        return True

    @property
    def running(self) -> bool:
        return self.started and not self.stopped


class RecTracer:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.messages: list[tuple] = []

    def message(self, direction, account_id, local, remote, raw) -> None:
        self.messages.append((direction, account_id, remote, raw))

    def event(self, text, account_id="", call_id="") -> None:
        self.events.append(text)


class Peer:
    """O outro lado de UMA chamada, roteirizado à mão e entregue de forma síncrona.

    ``role='uas'``: o cliente ligou (o peer responde ao INVITE do cliente).
    ``role='uac'``: o peer ligou para o cliente (``rig.incoming`` cria e injeta o INVITE).
    """

    def __init__(self, rig: "CoreRig", acc_id: str, inv: SipMessage, role: str) -> None:
        self.rig = rig
        self.acc = acc_id
        self.inv = inv
        self.role = role
        self.tag = new_tag()
        self.cseq = 100
        self.rtp_port = rig.next_peer_port()
        self.sess_id = 4242
        self.sdp_version = 0
        self.addr = rig.server_addr(acc_id)
        self.sip_call_id = inv.call_id
        self.last_response: SipMessage | None = None
        if role == "uas":
            self.local_hdr = f"{(inv.get('To') or '').split(';tag=')[0]};tag={self.tag}"
            self.remote_hdr = inv.get("From") or ""
            contact = inv.get("Contact")
            self.target = str(parse_name_addr(contact.split(",")[0]).uri) if contact else inv.uri
        else:
            self.local_hdr = inv.get("From") or ""
            self.remote_hdr = inv.get("To") or ""
            self.target = ""

    # ---------------------------------------------------------------- SDP
    def sdp(self, direction: str = "sendrecv", dtmf: int | None = 101, pts=(0,)) -> bytes:
        self.sdp_version += 1
        return build_sdp(ip="10.0.0.1", port=self.rtp_port, sess_id=self.sess_id, version=self.sdp_version,
                         direction=direction, payload_types=list(pts), dtmf_pt=dtmf).encode()

    # ---------------------------------------------------------------- respostas ao INVITE inicial
    def respond(self, status: int, *, body: bytes = b"", extra=()) -> SipMessage:
        extra = list(extra)
        if not any(k == "Contact" for k, _ in extra):
            extra.insert(0, ("Contact", "<sip:peer@10.0.0.1:5060>"))
        r = build_response(self.inv, status, to_tag=self.tag, extra=extra, body=body)
        self.last_response = r
        self.rig.inject(self.acc, r, self.addr)
        return r

    def ringing(self, early_media: bool = False) -> SipMessage:
        if early_media:
            return self.respond(183, body=self.sdp())
        return self.respond(180)

    def trying(self) -> SipMessage:
        return self.respond(100)

    def answer(self, direction: str = "sendrecv", dtmf: int | None = 101) -> SipMessage:
        return self.respond(200, body=self.sdp(direction, dtmf))

    def reject(self, code: int = 486) -> SipMessage:
        return self.respond(code)

    # ---------------------------------------------------------------- requisições em diálogo (peer -> cliente)
    def request(self, method: str, body: bytes = b"") -> SipMessage:
        self.cseq += 1
        m = SipMessage(method=method, uri=self.target or self.inv.uri)
        m.add("Via", f"SIP/2.0/UDP {self.addr[0]}:{self.addr[1]};branch={new_branch()}")
        m.add("Max-Forwards", "70")
        m.add("From", self.local_hdr)
        m.add("To", self.remote_hdr)
        m.add("Call-ID", self.sip_call_id)
        m.add("CSeq", f"{self.cseq} {method}")
        m.add("Contact", "<sip:peer@10.0.0.1:5060>")
        if body:
            m.add("Content-Type", "application/sdp")
            m.body = body
        self.rig.inject(self.acc, m, self.addr)
        return m

    def bye(self) -> SipMessage:
        return self.request("BYE")

    def reinvite(self, direction: str = "sendonly") -> SipMessage:
        return self.request("INVITE", self.sdp(direction))

    def cancel(self) -> SipMessage:
        m = SipMessage(method="CANCEL", uri=self.inv.uri)
        m.add("Via", self.inv.get("Via"))
        m.add("Max-Forwards", "70")
        m.add("From", self.inv.get("From"))
        m.add("To", self.inv.get("To"))
        m.add("Call-ID", self.sip_call_id)
        m.add("CSeq", f"{self.inv.cseq[0]} CANCEL")
        self.rig.inject(self.acc, m, self.addr)
        return m

    def learn_dialog(self) -> None:
        """role='uac': aprende a tag do cliente e o Contact a partir das respostas já enviadas por ele."""
        for r in reversed(self.rig.sent(self.acc)):
            if r.is_response and r.call_id == self.sip_call_id and r.cseq[1] == "INVITE":
                to = parse_name_addr(r.get("To") or "")
                if to.tag:
                    self.remote_hdr = r.get("To")
                c = r.get("Contact")
                if c:
                    self.target = str(parse_name_addr(c.split(",")[0]).uri)
                return

    def ack(self) -> SipMessage:
        """role='uac': ACK do 200 do cliente."""
        self.learn_dialog()
        m = SipMessage(method="ACK", uri=self.target or self.inv.uri)
        m.add("Via", f"SIP/2.0/UDP {self.addr[0]}:{self.addr[1]};branch={new_branch()}")
        m.add("Max-Forwards", "70")
        m.add("From", self.local_hdr)
        m.add("To", self.remote_hdr)
        m.add("Call-ID", self.sip_call_id)
        m.add("CSeq", f"{self.inv.cseq[0]} ACK")
        self.rig.inject(self.acc, m, self.addr)
        return m

    # ---------------------------------------------------------------- respostas a requisições do cliente
    def reply_to(self, req: SipMessage, status: int = 200, direction: str | None = None, extra=()) -> SipMessage:
        body = self.sdp(direction) if direction else b""
        r = build_response(req, status, to_tag=self.tag if self.role == "uas" else None,
                           extra=[("Contact", "<sip:peer@10.0.0.1:5060>"), *extra], body=body)
        self.rig.inject(self.acc, r, self.addr)
        return r

    def client_requests(self, method: str) -> list[SipMessage]:
        return [m for m in self.rig.sent(self.acc) if m.is_request and m.method == method and m.call_id == self.sip_call_id]

    def client_responses(self) -> list[SipMessage]:
        return [m for m in self.rig.sent(self.acc) if m.is_response and m.call_id == self.sip_call_id]


class CoreRig:
    """Duas contas (padrão) e um ``CallManager`` real sobre transportes em memória."""

    def __init__(self, tmpdir, *, n_accounts: int = 2, max_calls: int = 4, reject_code: int = 486, ringtone: bool = True,
                 backend=None, default_id: str | None = None, register: bool = True, enabled: bool = True) -> None:
        FakeMedia.instances = []
        self.clock = FakeClock()
        self.sched = Scheduler(self.clock)
        self.tracer = RecTracer()
        self.backend = backend if backend is not None else NullBackend(paced=False)
        self.allocator = RtpPortAllocator(None, bind_ip="127.0.0.1")
        self.events: list = []
        self.accounts: list[Account] = []
        for i in range(n_accounts):
            a = make_account(f"100{i + 1}", f"pbx{i + 1}.test", id=f"acc-{'abcdefgh'[i]}", server=f"10.0.0.{i + 1}",
                             label=f"Conta {'ABCDEFGH'[i]}", enabled=enabled)
            self.accounts.append(a)
        self.settings = AppSettings(accounts=self.accounts, default_account_id=default_id,
                                    audio=AudioSettings(backend="null", ringtone=ringtone), max_calls=max_calls,
                                    reject_code=reject_code)
        conn = dbmod.connect(":memory:")
        dbmod.migrate(conn)
        self.conn = conn
        self.history = HistoryRepository(conn)
        self.env = CallEnv(scheduler=self.sched, timers=T, tracer=self.tracer, allocator=self.allocator,
                           get_backend=lambda: self.backend, get_audio_settings=lambda: self.settings.audio,
                           get_app_settings=lambda: self.settings, emit=self.events.append, user_agent="TestUA",
                           media_factory=FakeMedia)
        self.runtimes: list[AccountRuntime] = []
        self.transports: dict[str, FakeTransport] = {}
        self.log: dict[str, list[SipMessage]] = {}
        self.wire: list[tuple[str, SipMessage]] = []  # ordem global de envio entre contas
        self._pumped: dict[str, int] = {}
        self._peer_port = 31000
        self.manager = CallManager(self.env, get_runtimes=lambda: list(self.runtimes),
                                   get_default_id=lambda: self.settings.default_account_id, history=self.history)
        for i, a in enumerate(self.accounts):
            self.log[a.id] = []
            self._pumped[a.id] = 0
            self.runtimes.append(AccountRuntime(a, "pw", env=self.env, manager=self.manager,
                                                transport_factory=self._make_transport(a, 5061 + i),
                                                post_datagram=self._post, sink=self.events.append))
        self.peers: dict[str, Peer] = {}
        if register:
            self.register_all()

    # ---------------------------------------------------------------- infraestrutura
    def _make_transport(self, acc: Account, port: int):
        def factory(_a):
            tr = FakeTransport(local_ip="10.0.9.1", port=port)
            def on_send(data, addr, aid=acc.id):
                msg = parse_message(data)
                self.log[aid].append(msg)
                self.wire.append((aid, msg))

            tr.on_send = on_send
            self.transports[acc.id] = tr
            return tr

        return factory

    def _post(self, account_id: str, data: bytes, addr) -> None:
        self.rt(account_id).handle_datagram(data, addr)

    def next_peer_port(self) -> int:
        self._peer_port += 2
        return self._peer_port

    def rt(self, ref) -> AccountRuntime:
        if isinstance(ref, int):
            return self.runtimes[ref]
        return next(r for r in self.runtimes if r.id == ref)

    def acc_id(self, i: int) -> str:
        return self.accounts[i].id

    def server_addr(self, acc_id: str):
        return (f"10.0.0.{self.accounts.index(next(a for a in self.accounts if a.id == acc_id)) + 1}", 5060)

    def inject(self, acc_id: str, msg: SipMessage | bytes, addr=None) -> None:
        raw = msg.serialize() if isinstance(msg, SipMessage) else msg
        tr = self.transports[acc_id]
        tr.inject(raw, addr or self.server_addr(acc_id))

    def tick(self, dt: float) -> None:
        self.clock.advance(dt)
        self.sched.run_due()

    def sent(self, acc: str | int, method: str | None = None) -> list[SipMessage]:
        aid = self.acc_id(acc) if isinstance(acc, int) else acc
        msgs = self.log[aid]
        if method is None:
            return list(msgs)
        return [m for m in msgs if m.is_request and m.method == method]

    # ---------------------------------------------------------------- registro automático
    def register_all(self) -> None:
        for rt in self.runtimes:
            rt.open()
        self.pump()

    def pump(self) -> None:
        """Responde 200 aos REGISTER/OPTIONS ainda sem resposta."""
        for aid in self.log:
            while self._pumped[aid] < len(self.log[aid]):
                m = self.log[aid][self._pumped[aid]]
                self._pumped[aid] += 1
                if m.is_request and m.method in ("REGISTER", "OPTIONS"):
                    extra = []
                    if m.method == "REGISTER":
                        extra = [("Contact", f"{(m.get('Contact') or '').split('>')[0]}>;expires={m.get('Expires') or 300}")]
                    self.inject(aid, build_response(m, 200, to_tag="srv", extra=extra))

    # ---------------------------------------------------------------- chamadas
    def call(self, number: str = "100", account: str | int | None = None, call_id: str | None = None) -> str:
        """Liga via manager e devolve o call_id interno (a chamada só toca o fio; o par ainda não respondeu)."""
        cid = call_id or uuid.uuid4().hex
        aid = self.acc_id(account) if isinstance(account, int) else account
        self.manager.call(cid, number, aid)
        return cid

    def session(self, call_id: str):
        return self.manager.sessions.get(call_id)

    def peer_of(self, call_id: str) -> Peer:
        """Peer UAS da chamada de saída ``call_id`` (usa o último INVITE inicial enviado dessa sessão)."""
        s = self.manager.sessions[call_id]
        inv = next(m for m in reversed(self.sent(s.account_id, "INVITE")) if m.call_id == s.sip_call_id and "tag=" not in (m.get("To") or ""))
        p = Peer(self, s.account_id, inv, "uas")
        self.peers[call_id] = p
        return p

    def connected_call(self, number: str = "100", account: str | int | None = 0) -> tuple[str, Peer]:
        cid = self.call(number, account)
        p = self.peer_of(cid)
        p.ringing()
        p.answer()
        assert self.session(cid).state is S.CONNECTED, self.session(cid).state
        return cid, p

    def incoming(self, account: str | int = 0, from_user: str = "2000", display: str = "Caller", with_sdp: bool = True,
                 dtmf: int | None = 101) -> tuple[str, Peer]:
        """Injeta um INVITE do par e devolve (call_id interno, Peer uac)."""
        aid = self.acc_id(account) if isinstance(account, int) else account
        rt = self.rt(aid)
        sip_cid = uuid.uuid4().hex + "@peer"
        tag = new_tag()
        m = SipMessage(method="INVITE", uri=f"sip:{rt.account.username}@10.0.9.1:{rt.transport.local_addr[1]}")
        srv = self.server_addr(aid)
        m.add("Via", f"SIP/2.0/UDP {srv[0]}:{srv[1]};branch={new_branch()}")
        m.add("Max-Forwards", "70")
        m.add("From", f'"{display}" <sip:{from_user}@{srv[0]}>;tag={tag}')
        m.add("To", f"<sip:{rt.account.username}@{rt.account.domain}>")
        m.add("Call-ID", sip_cid)
        m.add("CSeq", "1 INVITE")
        m.add("Contact", f"<sip:{from_user}@{srv[0]}:{srv[1]}>")
        peer = Peer(self, aid, m, "uac")
        if with_sdp:
            m.add("Content-Type", "application/sdp")
            m.body = peer.sdp("sendrecv", dtmf)
        before = set(self.manager.sessions)
        self.inject(aid, m)
        new = [c for c in self.manager.sessions if c not in before]
        call_id = new[0] if new else ""
        self.peers[call_id] = peer
        return call_id, peer

    # ---------------------------------------------------------------- consultas
    def states(self) -> dict[str, CallState]:
        return {cid: s.state for cid, s in self.manager.sessions.items()}

    def state_events(self, call_id: str | None = None) -> list[CallStateChanged]:
        return [e for e in self.events if isinstance(e, CallStateChanged) and (call_id is None or e.call_id == call_id)]

    def last_state(self, call_id: str) -> CallStateChanged | None:
        evs = self.state_events(call_id)
        return evs[-1] if evs else None

    def of_type(self, cls) -> list:
        return [e for e in self.events if isinstance(e, cls)]

    def incoming_events(self) -> list[IncomingCall]:
        return self.of_type(IncomingCall)

    def audio_failures(self) -> list[str]:
        return [e.message for e in self.of_type(AudioFailure)]

    def log_lines(self) -> list[str]:
        return [e.text for e in self.of_type(LogLine)]

    def history_entries(self):
        return self.history.list()

    def active_ids(self) -> list[str]:
        return [c for c, s in self.manager.sessions.items() if self.manager._is_active(s)]

    def media_of(self, call_id: str) -> FakeMedia | None:
        s = self.manager.sessions.get(call_id)
        return s.media if s is not None else None

    def clear_events(self) -> None:
        self.events.clear()

    def sent_summary(self, acc: str | int) -> list[str]:
        out = []
        for m in self.sent(acc):
            if m.is_request:
                d = ""
                if m.method == "INVITE" and m.body:
                    sd = parse_sdp(m.body)
                    d = ":" + (sd.audio().direction or sd.direction or "")
                out.append(f"{m.method}{d}")
            else:
                out.append(str(m.status))
        return out

    def shutdown(self) -> None:
        self.manager.shutdown()
        for rt in self.runtimes:
            rt.close(force=True)
        self.allocator.close_all()
        self.conn.close()


# reexport de nomes úteis nos testes
__all__ = ["CoreRig", "Peer", "FakeMedia", "RecTracer", "S", "T", "HistoryChanged", "DtmfReceived", "RegistrationChanged"]
