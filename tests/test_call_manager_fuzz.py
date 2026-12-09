"""Fuzz do CallManager (spec v2, §11.3): sequências aleatórias com semente fixa e variável registrada.

200 sequências x até 40 comandos entre call/answer/reject/hangup/hold/switch/mudo/DTMF, ações do par
(180, 183, 200, 486, ACK, BYE, CANCEL, re-INVITE, respostas a re-INVITE/BYE/CANCEL) e passagem de tempo.

Reprodução: ``SOFTPHONE_FUZZ_SEED=<n>`` define a semente base (padrão 20261207); a falha imprime a semente da
sequência e a trilha de ações. ``SOFTPHONE_FUZZ_SEQUENCES`` altera o número de sequências (padrão 200).

Invariantes depois de CADA passo: no máximo uma chamada com ``is_active``; nenhuma INCOMING ativa; limite
``max_calls`` respeitado; portas RTP abertas == chamadas com socket (sem repetição); mídias vivas == sessões com
mídia. No fim: 0 sockets e 0 mídias vazados; nenhuma exceção registrada pelo núcleo (``assertNoLogs``).
"""

from __future__ import annotations

import os
import random
import shutil
import tempfile
import unittest

from softphone.core.events import CallStateChanged
from softphone.domain.enums import CallState
from tests.core_rig import CoreRig, FakeMedia

S = CallState
BASE_SEED = int(os.environ.get("SOFTPHONE_FUZZ_SEED", "20261207"))
N_SEQ = int(os.environ.get("SOFTPHONE_FUZZ_SEQUENCES", "200"))
MAX_STEPS = 40


class Fuzzer:
    def __init__(self, seed: int, tmp: str) -> None:
        self.seed = seed
        self.rng = random.Random(seed)
        self.max_calls = self.rng.choice([1, 2, 3, 4, 4, 8])
        self.rig = CoreRig(tmp, max_calls=self.max_calls, reject_code=self.rng.choice([486, 603]))
        self.m = self.rig.manager
        self.peers: dict = {}
        self.answered: set[str] = set()
        self.trail: list[str] = []
        self.active_by_event: dict[str, bool] = {}

    # ---------------------------------------------------------------- escolhas
    def pick_call(self, prefer=None):
        ids = list(self.m.sessions)
        if prefer and self.rng.random() < 0.8:
            pref = [c for c in ids if self.m.sessions[c].state in prefer]
            if pref:
                return self.rng.choice(pref)
        return self.rng.choice(ids) if ids else None

    def pick_account(self):
        return self.rng.choice([0, 1, None])

    def note(self, text: str) -> None:
        self.trail.append(text)

    # ---------------------------------------------------------------- ações
    def a_call(self):
        acc = self.pick_account()
        cid = self.rig.call(self.rng.choice(["100", "101", "200"]), acc)
        self.note(f"call acc={acc} -> {cid[:6]}")
        if cid in self.m.sessions:
            self.peers[cid] = self.rig.peer_of(cid)

    def a_incoming(self):
        acc = self.rng.choice([0, 1])
        cid, peer = self.rig.incoming(acc, from_user=str(self.rng.choice([2000, 3000])))
        self.note(f"incoming acc={acc} -> {cid[:6] or 'recusada'}")
        if cid:
            self.peers[cid] = peer

    def a_answer(self):
        cid = self.pick_call((S.INCOMING,))
        self.note(f"answer {cid and cid[:6]}")
        if cid:
            self.m.answer(cid)

    def a_reject(self):
        cid = self.pick_call()
        self.note(f"reject {cid and cid[:6]}")
        if cid:
            self.m.reject(cid, self.rng.choice([None, 486, 603]))

    def a_hangup(self):
        cid = self.pick_call()
        self.note(f"hangup {cid and cid[:6]}")
        if cid:
            self.m.hangup(cid)

    def a_hold(self):
        cid = self.pick_call((S.CONNECTED, S.HELD))
        on = self.rng.random() < 0.6
        self.note(f"set_hold {cid and cid[:6]} {on}")
        if cid:
            self.m.set_hold(cid, on)

    def a_switch(self):
        cid = self.pick_call((S.HELD,))
        self.note(f"switch_to {cid and cid[:6]}")
        if cid:
            self.m.switch_to(cid)

    def a_mute(self):
        cid = self.pick_call()
        self.note(f"mute {cid and cid[:6]}")
        if cid:
            self.m.set_mute(cid, self.rng.random() < 0.5)

    def a_dtmf(self):
        cid = self.pick_call()
        self.note(f"dtmf {cid and cid[:6]}")
        if cid:
            self.m.send_dtmf(cid, self.rng.choice("0123456789*#ABCD"))

    def a_tick(self):
        dt = self.rng.choice([0.05, 0.3, 0.6, 1.0, 2.5, 5.0, 12.0, 40.0])
        self.note(f"tick {dt}")
        self.rig.tick(dt)

    def a_peer(self):
        cid = self.pick_call((S.DIALING, S.RINGING, S.ANSWERING, S.CANCELLING))
        peer = self.peers.get(cid)
        if peer is None:
            return
        s = self.m.sessions[cid]
        rng = self.rng
        st = s.state
        self.note(f"peer {cid[:6]} state={st.value}")
        if peer.role == "uas" and st in (S.DIALING, S.RINGING):
            rng.choice([peer.trying, peer.ringing, lambda: peer.ringing(True), peer.answer, peer.answer, peer.answer, peer.answer,
                        lambda: peer.reject(rng.choice([486, 404, 603, 503])), lambda: None])()
        elif peer.role == "uas" and st is S.CANCELLING:
            rng.choice([lambda: peer.reject(487), peer.answer, lambda: None, peer.ringing])()
        elif peer.role == "uac" and st is S.INCOMING:
            rng.choice([peer.cancel, peer.bye, lambda: None])()
        elif peer.role == "uac" and st is S.ANSWERING:
            rng.choice([peer.ack, peer.ack, peer.ack, lambda: None])()
        elif st in (S.CONNECTED, S.HELD, S.TERMINATING, S.ANSWERING):
            rng.choice([peer.bye, lambda: peer.reinvite("sendonly"), lambda: peer.reinvite("sendrecv"), lambda: self.reply_pending(cid),
                        lambda: self.reply_pending(cid), lambda: self.reply_pending(cid)])()
        else:
            self.reply_pending(cid)

    def reply_pending(self, cid=None):
        cid = cid or self.pick_call()
        peer = self.peers.get(cid)
        if peer is None or cid not in self.m.sessions:
            return
        for msg in list(self.rig.sent(peer.acc)):
            if not msg.is_request or msg.call_id != peer.sip_call_id or msg.branch in self.answered:
                continue
            if msg.method not in ("INVITE", "BYE", "CANCEL"):
                continue
            if msg.method == "INVITE" and "tag=" not in (msg.get("To") or ""):
                continue  # INVITE inicial: tratado em a_peer
            self.answered.add(msg.branch)
            if msg.method == "INVITE":
                code = self.rng.choice([200, 200, 200, 200, 488, 491, 500])
                if code == 200:
                    from softphone.domain.sdp import parse_sdp

                    d = parse_sdp(msg.body).audio().direction if msg.body else "sendrecv"
                    peer.reply_to(msg, 200, {"sendonly": "recvonly", "inactive": "inactive"}.get(d, "sendrecv"))
                else:
                    peer.reply_to(msg, code)
            else:
                peer.reply_to(msg, self.rng.choice([200, 200, 481]))
            self.note(f"  reply {msg.method}")

    ACTIONS = [("a_call", 9), ("a_incoming", 6), ("a_answer", 6), ("a_reject", 2), ("a_hangup", 3), ("a_hold", 8),
               ("a_switch", 8), ("a_mute", 2), ("a_dtmf", 3), ("a_tick", 4), ("a_peer", 26), ("reply_pending", 12)]

    # ---------------------------------------------------------------- invariantes
    def check(self, test: unittest.TestCase, where: str) -> None:
        rig, m = self.rig, self.m
        live = [s for s in m.sessions.values() if not s.is_ended]
        active = [s for s in live if m._is_active(s)]
        ctx = f"seed={self.seed} após '{where}'"
        test.assertLessEqual(len(active), 1, f"I1 violada (ativas={[a.call_id[:6] for a in active]}) {ctx}")
        for s in live:
            if s.state is S.INCOMING:
                test.assertFalse(m._is_active(s), f"I2: INCOMING ativa {ctx}")
        test.assertLessEqual(len(live), self.max_calls, f"I3 violada {ctx}")
        socks = [s for s in live if s.sock is not None]
        ports = [s.rtp_port for s in socks]
        test.assertEqual(len(ports), len(set(ports)), f"I4: porta repetida {ctx}")
        test.assertEqual(sorted(rig.allocator.in_use), sorted(ports), f"portas abertas != chamadas com mídia {ctx}")
        alive_media = [x for x in FakeMedia.instances if x.started and not x.stopped]
        test.assertEqual(len(alive_media), len([s for s in live if s.media is not None]), f"mídias vivas != sessões com mídia {ctx}")
        # no fluxo de eventos: nunca dois is_active ao mesmo tempo
        for e in rig.events:
            if isinstance(e, CallStateChanged):
                self.active_by_event[e.call_id] = e.is_active and e.state is not S.ENDED
                test.assertLessEqual(sum(1 for v in self.active_by_event.values() if v), 1,
                                     f"dois is_active no fluxo de eventos {ctx}")
        rig.events.clear()

    def run(self, test: unittest.TestCase) -> None:
        n = self.rng.randint(5, MAX_STEPS)
        names = [a for a, _ in self.ACTIONS]
        weights = [w for _, w in self.ACTIONS]
        for i in range(n):
            name = self.rng.choices(names, weights)[0]
            getattr(self, name)()
            self.check(test, f"{i}:{name}")
        # encerramento: não pode sobrar nada
        self.m.terminate_all()
        self.rig.tick(70)
        self.m.shutdown()
        test.assertEqual(self.rig.allocator.in_use, [], f"sockets RTP vazados seed={self.seed}")
        test.assertEqual([x for x in FakeMedia.instances if x.started and not x.stopped], [], f"mídias vazadas seed={self.seed}")


class CallManagerFuzzTest(unittest.TestCase):
    def test_random_sequences_keep_invariants(self):
        tmp = tempfile.mkdtemp(prefix="softphone-fuzz-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for i in range(N_SEQ):
            seed = BASE_SEED + i
            fz = Fuzzer(seed, tmp)
            try:
                with self.assertNoLogs("softphone", level="ERROR"):
                    fz.run(self)
            except BaseException as exc:
                trail = "\n  ".join(fz.trail[-25:])
                raise AssertionError(f"sequência {i} (seed={seed}, max_calls={fz.max_calls}) falhou: {exc!r}\nTrilha:\n  {trail}") from exc
            finally:
                try:
                    fz.rig.shutdown()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
