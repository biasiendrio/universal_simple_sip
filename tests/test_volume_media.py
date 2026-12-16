"""Volume e mudo globais dentro do ``MediaStream`` (spec 2026-12-16-volume-e-mudo). Sockets UDP no loopback, sem áudio real."""

from __future__ import annotations

import threading
import time
import unittest

from softphone.audio.base import FRAME_BYTES, SILENCE_FRAME
from softphone.audio.loopback_backend import LoopbackBackend
from softphone.core.events import AudioLevels
from softphone.core.media import MODE_ATTACHED, MediaStream
from softphone.domain import g711
from softphone.domain.rtp import build_rtp
from tests import test_media as tm
from tests.helpers import wait_until

SILENT_PAYLOAD = bytes([0xFF]) * 160  # G.711 PCMU de zeros


def amp(payload: bytes) -> float:
    """Amplitude média absoluta do payload PCMU decodificado."""
    xs = tm.unpcm(g711.decode(0, payload))
    return sum(abs(x) for x in xs) / len(xs)


class LevelsCase(tm.MediaCase):
    def setUp(self):
        super().setUp()
        self.lv = AudioLevels()

    def make_lv(self, backend=None, *, levels=True, **kw) -> MediaStream:
        sock = self.alloc.acquire()
        ms = MediaStream(sock, backend, "in-dev", "out-dev", on_failure=self.failures.append, on_dtmf=self.dtmf.append,
                         on_log=self.logs.append, name="lv", levels=(lambda: self.lv) if levels else None)
        ms.set_remote(tm.LO, self.peer.getsockname()[1], 0, 101)
        ms.set_mode(MODE_ATTACHED)
        ms.start()
        self.streams.append(ms)
        return ms

    def set_levels(self, **kw):
        self.lv = AudioLevels(**{**self.lv.__dict__, **kw})  # troca por atribuição, como o serviço faz

    def fresh_amps(self, n=4, timeout=3.0):
        """Amplitudes dos próximos ``n`` pacotes de áudio (descarta os já recebidos)."""
        start = len(self.audio_pkts())
        wait_until(lambda: len(self.audio_pkts()) >= start + n, timeout)
        return [amp(p.payload) for p in self.audio_pkts()[start:start + n]]

    def feed(self, ms, n, value=8000, start=0):
        for i in range(n):
            s = start + i
            self.to_media(ms, build_rtp(0, s, 160 * s, 99, g711.encode(0, tm.const_frame(value))))


class InputGainTest(LevelsCase):
    def test_unity_payload_identical_to_plain_encode(self):
        self.make_lv(tm.ConstBackend(tm.const_frame(3000)))
        wait_until(lambda: len(self.audio_pkts()) >= 4)
        want = g711.encode(0, tm.const_frame(3000))
        self.assertTrue(all(p.payload == want for p in self.audio_pkts()[:4]))

    def test_no_levels_function_behaves_as_unity(self):
        self.make_lv(tm.ConstBackend(tm.const_frame(3000)), levels=False)
        wait_until(lambda: len(self.audio_pkts()) >= 3)
        self.assertEqual(self.audio_pkts()[2].payload, g711.encode(0, tm.const_frame(3000)))

    def test_input_volume_50_is_a_quarter_of_the_amplitude(self):
        self.set_levels(input_volume=50)
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        for a in self.fresh_amps(5):
            self.assertAlmostEqual(a, 2000, delta=150)

    def test_input_volume_zero_sends_silence_but_keeps_flowing(self):
        self.set_levels(input_volume=0)
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        wait_until(lambda: len(self.audio_pkts()) >= 6)
        self.assertTrue(all(p.payload == SILENT_PAYLOAD for p in self.audio_pkts()))
        seqs = [p.seq for p in self.audio_pkts()]
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))))  # nenhum pacote pulado

    def test_input_change_mid_call_applies_within_few_frames(self):
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        self.assertGreater(self.fresh_amps(3)[-1], 7000)
        self.set_levels(input_volume=50)
        mark = len(self.audio_pkts())
        wait_until(lambda: len(self.audio_pkts()) >= mark + 8)
        after = [amp(p.payload) for p in self.audio_pkts()[mark:mark + 8]]
        first_low = next(i for i, a in enumerate(after) if a < 3000)
        self.assertLessEqual(first_low, 2, f"o ganho deveria valer no frame seguinte: {after}")  # 1 tick + corrida do 1º pacote
        self.assertTrue(all(a < 3000 for a in after[first_low:]))
        self.set_levels(input_volume=100)
        mark = len(self.audio_pkts())
        wait_until(lambda: len(self.audio_pkts()) >= mark + 6)
        self.assertGreater(amp(self.audio_pkts()[mark + 5].payload), 7000)

    def test_output_levels_do_not_touch_what_is_sent(self):
        self.set_levels(output_volume=10, output_muted=True)
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        for a in self.fresh_amps(4):
            self.assertGreater(a, 7000)


class InputMuteTest(LevelsCase):
    def sent_silent(self, n=4):
        return all(a == 0 for a in self.fresh_amps(n))

    def test_global_input_mute_sends_silence_and_keeps_rhythm(self):
        self.set_levels(input_muted=True)
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        wait_until(lambda: len(self.audio_pkts()) >= 6)
        self.assertTrue(all(p.payload == SILENT_PAYLOAD for p in self.audio_pkts()))
        pk = self.audio_pkts()
        for a, b in zip(pk, pk[1:]):
            self.assertEqual((b.seq - a.seq) & 0xFFFF, 1)
            self.assertEqual((b.timestamp - a.timestamp) & 0xFFFFFFFF, 160)

    def test_global_mute_keeps_volume_value_independent(self):
        self.set_levels(input_muted=True, input_volume=30)
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        self.assertTrue(self.sent_silent())
        self.set_levels(input_muted=False)  # o volume guardado volta (30% = 9%)
        amps = self.fresh_amps(6)
        self.assertAlmostEqual(amps[-1], 8000 * 0.09, delta=120)

    def test_effective_mute_is_call_or_global(self):
        ms = self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        self.assertGreater(self.fresh_amps(3)[-1], 7000)
        # só o da chamada
        ms.set_mute(True)
        wait_until(lambda: self.sent_silent(3))
        # os dois
        self.set_levels(input_muted=True)
        self.assertTrue(self.sent_silent(3))
        # tira o da chamada: o global ainda cala
        ms.set_mute(False)
        self.assertTrue(self.sent_silent(4))
        # tira o global: volta o áudio
        self.set_levels(input_muted=False)
        wait_until(lambda: self.fresh_amps(1)[0] > 7000)
        # só o global
        self.set_levels(input_muted=True)
        wait_until(lambda: self.fresh_amps(1)[0] == 0)
        # o mudo da chamada continua independente: liga e desliga o global sem mexer nele
        ms.set_mute(True)
        self.set_levels(input_muted=False)
        self.assertTrue(self.sent_silent(4))
        self.assertTrue(ms.muted)

    def test_call_mute_still_works_alone_without_levels_function(self):
        ms = self.make_lv(tm.ConstBackend(tm.const_frame(8000)), levels=False)
        self.assertGreater(self.fresh_amps(3)[-1], 7000)
        ms.set_mute(True)
        wait_until(lambda: self.sent_silent(3))
        ms.set_mute(False)
        wait_until(lambda: self.fresh_amps(1)[0] > 7000)

    def test_new_stream_is_born_silenced_when_global_mute_is_on(self):
        self.set_levels(input_muted=True)
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        wait_until(lambda: len(self.audio_pkts()) >= 3)
        self.assertEqual(self.audio_pkts()[0].payload, SILENT_PAYLOAD)  # já o primeiro pacote, sem vazar áudio
        self.assertTrue(all(p.payload == SILENT_PAYLOAD for p in self.audio_pkts()))

    def test_second_stream_started_while_muted_also_silent(self):
        a = self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        self.assertGreater(self.fresh_amps(3)[-1], 7000)
        a.stop()
        self.set_levels(input_muted=True)
        self.received.clear()
        self.make_lv(tm.ConstBackend(tm.const_frame(8000)))
        wait_until(lambda: len(self.audio_pkts()) >= 4)
        self.assertTrue(all(p.payload == SILENT_PAYLOAD for p in self.audio_pkts()))


class OutputGainTest(LevelsCase):
    def written(self, be):
        return list(be.sessions[0].written)

    def setUp(self):
        super().setUp()
        self.be = tm.ConstBackend()

    def run_stream(self, ms, value=8000, seconds=2.0):
        stop = threading.Event()

        def run():
            i = 0
            end = time.monotonic() + seconds
            while not stop.is_set() and time.monotonic() < end:
                self.feed(ms, 1, value, start=i)
                i += 1
                time.sleep(0.02)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(lambda: (stop.set(), t.join(1)))

    def amps_written(self, frames):
        return [sum(abs(x) for x in tm.unpcm(f)) / 160 for f in frames]

    def test_unity_output_unchanged(self):
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        self.feed(ms, 10)
        wait_until(lambda: len(self.written(self.be)) >= 4)
        want = g711.decode(0, g711.encode(0, tm.const_frame(8000)))
        self.assertEqual(self.written(self.be)[0], want)

    def test_output_volume_50_is_a_quarter(self):
        self.set_levels(output_volume=50)
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        self.feed(ms, 10)
        wait_until(lambda: len(self.written(self.be)) >= 4)
        for a in self.amps_written(self.written(self.be)[:4]):
            self.assertAlmostEqual(a, 2000, delta=150)

    def test_output_volume_zero_writes_silence_frames(self):
        self.set_levels(output_volume=0)
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        self.feed(ms, 10)
        wait_until(lambda: len(self.written(self.be)) >= 4)
        self.assertTrue(all(f == SILENCE_FRAME for f in self.written(self.be)))

    def test_output_change_mid_call_applies_to_next_frame(self):
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        self.run_stream(ms, 8000, 3.0)
        wait_until(lambda: len(self.written(self.be)) >= 4)
        self.set_levels(output_volume=50)
        mark = len(self.written(self.be))
        wait_until(lambda: len(self.written(self.be)) >= mark + 8)
        after = self.amps_written(self.written(self.be)[mark:mark + 8])
        first_low = next(i for i, a in enumerate(after) if a < 3000)
        self.assertLessEqual(first_low, 2, str(after))
        self.assertTrue(all(a < 3000 for a in after[first_low:]))

    def test_global_output_mute_writes_silence_but_keeps_consuming_jitter(self):
        self.set_levels(output_muted=True)
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        self.feed(ms, 12)
        wait_until(lambda: len(self.written(self.be)) >= 6)  # continua escrevendo, no ritmo (write_frame não é pulado)
        self.assertTrue(all(f == SILENCE_FRAME and len(f) == FRAME_BYTES for f in self.written(self.be)))
        # o jitter foi consumido: ao desmutar não sai áudio atrasado
        wait_until(lambda: not ms._jit and not ms._pcm, msg="jitter deveria esvaziar durante o mudo")
        n = len(self.written(self.be))
        self.set_levels(output_muted=False)
        time.sleep(0.15)
        self.assertTrue(all(f == SILENCE_FRAME for f in self.written(self.be)[n:]))

    def test_output_mute_rhythm_same_as_unmuted(self):
        """Mudo escreve a mesma quantidade de frames que sem mudo para a mesma entrada (não pula write_frame)."""
        counts = []
        for muted in (False, True):
            be = tm.ConstBackend()
            self.set_levels(output_muted=muted)
            ms = self.make_lv(be)
            wait_until(lambda: be.sessions)
            for i in range(30):  # RTP no ritmo de 20 ms (rajada estoura o limite do jitter)
                self.feed(ms, 1, start=i)
                time.sleep(0.02)
            wait_until(lambda: not ms._jit and not ms._pcm)
            time.sleep(0.1)
            counts.append(len(be.sessions[0].written))
            ms.stop()
        self.assertGreater(counts[0], 15)
        self.assertLessEqual(abs(counts[0] - counts[1]), 2, counts)

    def test_output_mute_silences_wait_beep_too(self):
        self.set_levels(output_muted=True)
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        ms.inject_tone(tm.const_frame(4000) * 4)
        wait_until(lambda: len(self.written(self.be)) >= 4)
        self.assertTrue(all(f == SILENCE_FRAME for f in self.written(self.be)))

    def test_output_gain_applies_to_beep(self):
        self.set_levels(output_volume=50)
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        ms.inject_tone(tm.const_frame(8000) * 4)
        wait_until(lambda: any(a > 0 for a in self.amps_written(self.written(self.be))))
        peak = max(self.amps_written(self.written(self.be)))
        self.assertAlmostEqual(peak, 2000, delta=5)

    def test_output_mute_and_input_independent(self):
        self.set_levels(output_muted=True)
        ms = self.make_lv(self.be)
        wait_until(lambda: self.be.sessions)
        self.assertGreater(self.fresh_amps(3)[-1], 2900)  # microfone ainda envia (ConstBackend: 3000)
        self.feed(ms, 6)
        wait_until(lambda: len(self.written(self.be)) >= 2)
        self.assertTrue(all(f == SILENCE_FRAME for f in self.written(self.be)))


class LoopbackLevelsTest(LevelsCase):
    def test_loopback_applies_output_then_input_gain(self):
        be = LoopbackBackend()
        self.set_levels(output_volume=50, input_volume=50)
        ms = self.make_lv(be)
        wait_until(lambda: be.sessions)
        stop = threading.Event()

        def run():
            i = 0
            while not stop.is_set():
                self.feed(ms, 1, 8000, start=i)  # o que chega da rede toca (saída 50%) e volta como captura (entrada 50%)
                i += 1
                time.sleep(0.02)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(lambda: (stop.set(), t.join(1)))
        # 8000 * 0.25 * 0.25 = 500
        wait_until(lambda: any(abs(amp(p.payload) - 500) < 60 for p in self.audio_pkts()), 5.0, msg="amplitude ~500")
        self.assertFalse(any(amp(p.payload) > 700 for p in self.audio_pkts()))

    def test_loopback_unity_roundtrip_amplitude(self):
        be = LoopbackBackend()
        ms = self.make_lv(be)
        wait_until(lambda: be.sessions)
        stop = threading.Event()

        def run():
            i = 0
            while not stop.is_set():
                self.feed(ms, 1, 8000, start=i)
                i += 1
                time.sleep(0.02)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(lambda: (stop.set(), t.join(1)))
        wait_until(lambda: any(amp(p.payload) > 7000 for p in self.audio_pkts()), 5.0)


class LevelsRobustnessTest(LevelsCase):
    def test_levels_function_raising_does_not_kill_stream(self):
        calls = {"n": 0}

        def bad():
            calls["n"] += 1
            raise RuntimeError("boom")

        sock = self.alloc.acquire()
        with self.assertLogs("softphone.media", level="ERROR"):
            ms = MediaStream(sock, tm.ConstBackend(tm.const_frame(5000)), "i", "o", on_failure=self.failures.append,
                             on_log=self.logs.append, levels=bad)
            ms.set_remote(tm.LO, self.peer.getsockname()[1], 0, 101)
            ms.set_mode(MODE_ATTACHED)
            ms.start()
            self.streams.append(ms)
            wait_until(lambda: len(self.audio_pkts()) >= 4)
        self.assertGreater(calls["n"], 1)
        self.assertGreater(amp(self.audio_pkts()[-1].payload), 4000)  # sem níveis legíveis: fica no último/padrão (100%)
        self.assertEqual(self.failures, [])

    def test_levels_read_once_per_tick_not_per_sample(self):
        calls = {"n": 0}

        def counting():
            calls["n"] += 1
            return AudioLevels(input_volume=50, output_volume=50)

        sock = self.alloc.acquire()
        ms = MediaStream(sock, tm.ConstBackend(tm.const_frame(8000)), "i", "o", levels=counting)
        ms.set_remote(tm.LO, self.peer.getsockname()[1], 0, 101)
        ms.set_mode(MODE_ATTACHED)
        ms.start()
        self.streams.append(ms)
        wait_until(lambda: len(self.audio_pkts()) >= 10)
        ms.stop()
        sent = len(self.audio_pkts())
        self.assertLessEqual(calls["n"], sent + 3)


if __name__ == "__main__":
    unittest.main()
