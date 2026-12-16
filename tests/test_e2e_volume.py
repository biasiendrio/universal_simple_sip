"""E2E de volume e mudo: serviço real + UAS falso + RTP real no loopback; o áudio de captura é um tom constante.

Mede a amplitude do que chega ao UAS (microfone) e do que é escrito no backend (som). Sem rede externa, sem áudio real.
"""

from __future__ import annotations

import threading
import time

from softphone.core.events import AudioLevels
from softphone.domain import g711
from softphone.domain.enums import CallState
from tests import test_media as tm
from tests.e2e_base import E2ECase
from tests.helpers import wait_until

TONE = 8000


def amp(payload: bytes) -> float:
    xs = tm.unpcm(g711.decode(0, payload))
    return sum(abs(x) for x in xs) / len(xs)


class VolumeE2E(E2ECase):
    audio_backend_factory = staticmethod(lambda: tm.ConstBackend(tm.const_frame(TONE)))

    def setUp(self):
        super().setUp()
        self.srv = self.server()
        self.start_service()
        self.aid = self.add_account(self.srv)

    def connect(self, number="100"):
        cid = self.svc.call(number, self.aid)
        self.wait_call_state(cid, CallState.CONNECTED)
        fc = self.srv.wait_call(number)
        fc.echo = False
        return cid, fc

    def fresh(self, fc, n=5):
        start = fc.rtp_count()
        wait_until(lambda: fc.rtp_count() >= start + n, 5.0)
        with fc._lock:
            return [amp(p) for p in fc.rtp_received[start:start + n]]

    def feed_downlink(self, fc, value=TONE, seconds=1.5):
        stop = threading.Event()

        def run():
            i = 0
            end = time.monotonic() + seconds
            while not stop.is_set() and time.monotonic() < end:
                fc.rtp_send(g711.encode(0, tm.const_frame(value)), seq=i, ts=160 * i, ssrc=0x77)
                i += 1
                time.sleep(0.02)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(lambda: (stop.set(), t.join(1)))

    def written(self):
        return list(self.backend.sessions[0].written)

    # ---------------------------------------------------------------- microfone
    def test_baseline_microphone_audible(self):
        _, fc = self.connect()
        for a in self.fresh(fc):
            self.assertGreater(a, TONE * 0.9)

    def test_mic_mute_sends_silent_rtp_and_keeps_packets_flowing(self):
        _, fc = self.connect()
        self.fresh(fc, 3)
        self.svc.set_muted("input", True)
        before = fc.rtp_count()
        wait_until(lambda: fc.rtp_count() >= before + 8, 5.0)
        with fc._lock:
            tail = [amp(p) for p in fc.rtp_received[-5:]]
        self.assertEqual(tail, [0.0] * 5)
        # o fluxo RTP não parou nem trocou de SSRC/seq
        self.assertEqual(len({p.ssrc for p in fc.rtp_pkts if p.payload_type == 0}), 1)
        self.svc.set_muted("input", False)
        wait_until(lambda: self.fresh(fc, 1)[0] > TONE * 0.9, 5.0)

    def test_mic_volume_lower_lowers_rtp_amplitude(self):
        _, fc = self.connect()
        base = self.fresh(fc, 3)[-1]
        self.svc.set_volume("input", 50)
        wait_until(lambda: self.fresh(fc, 2)[-1] < base * 0.5, 5.0)
        a = self.fresh(fc, 4)
        for x in a:
            self.assertAlmostEqual(x, TONE * 0.25, delta=250)  # 50% = -12 dB
        self.svc.set_volume("input", 0)
        wait_until(lambda: self.fresh(fc, 2) == [0.0, 0.0], 5.0)
        self.svc.set_volume("input", 100)
        wait_until(lambda: self.fresh(fc, 1)[0] > TONE * 0.9, 5.0)

    def test_call_born_silenced_when_global_mic_mute_is_on(self):
        self.svc.set_muted("input", True)
        _, fc = self.connect()
        wait_until(lambda: fc.rtp_count() >= 6, 5.0)
        with fc._lock:
            self.assertTrue(all(amp(p) == 0.0 for p in fc.rtp_received), "nenhum pacote com sinal pode vazar")

    def test_mute_state_at_connect_is_read_even_when_toggled_before_media(self):
        """Muda o mudo durante o toque (antes de conectar): a chamada conecta já silenciada."""
        cid = self.svc.call("103", self.aid)  # no_answer: toca até alguém atender
        self.wait_call_state(cid, CallState.RINGING)
        self.svc.set_muted("input", True)
        fc = self.srv.wait_call("103")
        fc.echo = False
        fc.answer()
        self.wait_call_state(cid, CallState.CONNECTED)
        wait_until(lambda: fc.rtp_count() >= 5, 5.0)
        with fc._lock:
            self.assertTrue(all(amp(p) == 0.0 for p in fc.rtp_received))

    # ---------------------------------------------------------------- Mudo por chamada (regressão) + global
    def test_call_mute_still_works_alone(self):
        cid, fc = self.connect()
        self.fresh(fc, 3)
        self.svc.set_mute(cid, True)
        wait_until(lambda: self.fresh(fc, 3) == [0.0] * 3, 5.0)
        self.assertEqual(self.svc.get_audio_levels(), AudioLevels(), "o Mudo da chamada não mexe nos níveis globais")
        self.svc.set_mute(cid, False)
        wait_until(lambda: self.fresh(fc, 1)[0] > TONE * 0.9, 5.0)

    def test_effective_mute_is_call_or_global(self):
        cid, fc = self.connect()
        self.fresh(fc, 3)
        self.svc.set_mute(cid, True)
        self.svc.set_muted("input", True)
        wait_until(lambda: self.fresh(fc, 2) == [0.0, 0.0], 5.0)
        self.svc.set_muted("input", False)  # o da chamada continua
        time.sleep(0.1)
        self.assertEqual(self.fresh(fc, 4), [0.0] * 4)
        self.svc.set_mute(cid, False)
        self.svc.set_muted("input", True)  # só o global
        time.sleep(0.1)
        self.assertEqual(self.fresh(fc, 4), [0.0] * 4)
        self.svc.set_muted("input", False)
        wait_until(lambda: self.fresh(fc, 1)[0] > TONE * 0.9, 5.0)

    # ---------------------------------------------------------------- som
    def test_speaker_mute_writes_only_silence_to_backend(self):
        _, fc = self.connect()
        wait_until(lambda: self.backend.sessions)
        self.svc.set_muted("output", True)
        time.sleep(0.1)
        mark = len(self.written())
        self.feed_downlink(fc)
        wait_until(lambda: len(self.written()) >= mark + 6, 5.0)
        from softphone.audio.base import SILENCE_FRAME
        self.assertTrue(all(f == SILENCE_FRAME for f in self.written()[mark:]), "nada com sinal no backend de saída")

    def test_speaker_volume_lowers_written_amplitude(self):
        _, fc = self.connect()
        wait_until(lambda: self.backend.sessions)
        self.feed_downlink(fc, seconds=3.0)

        def level():
            fr = self.written()[-3:]
            return max(sum(abs(x) for x in tm.unpcm(f)) / 160 for f in fr) if fr else 0

        wait_until(lambda: level() > TONE * 0.9, 5.0, msg="áudio recebido chegou ao backend")
        self.svc.set_volume("output", 50)
        wait_until(lambda: 0 < level() < TONE * 0.3, 5.0, msg="amplitude de saída caiu")
        self.assertAlmostEqual(level(), TONE * 0.25, delta=250)

    def test_speaker_mute_independent_from_microphone(self):
        _, fc = self.connect()
        self.svc.set_muted("output", True)
        for a in self.fresh(fc, 4):
            self.assertGreater(a, TONE * 0.9)

    def test_hangup_after_changes_leaves_no_threads(self):
        cid, fc = self.connect()
        self.svc.set_volume("input", 30)
        self.svc.set_muted("output", True)
        self.svc.hangup(cid)
        self.wait_call_state(cid, CallState.ENDED)
        self.assert_clean_shutdown()
