"""Resampler/mixagem e toques (spec v2, §6.3, §6.5 e §11.3). Puro: sem áudio, sem I/O."""

from __future__ import annotations

import math
import struct
import threading
import unittest

from softphone.audio import tones
from softphone.audio.base import FRAME_BYTES, SAMPLE_RATE
from softphone.audio.resample import Resampler, expand_from_mono, mix_to_mono
from softphone.audio.ringtone import RingtonePlayer
from tests.helpers import wait_until


def pcm(samples) -> bytes:
    samples = list(samples)
    return struct.pack(f"<{len(samples)}h", *samples)


def unpcm(data: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(data) // 2}h", data))


def sine(freq, n, rate=8000, amp=10000, start=0):
    return [int(amp * math.sin(2 * math.pi * freq * (i + start) / rate)) for i in range(n)]


def rms(xs):
    return math.sqrt(sum(x * x for x in xs) / max(1, len(xs)))


def goertzel(samples, freq, rate=8000) -> float:
    """Magnitude normalizada da componente em ``freq``."""
    n = len(samples)
    k = 2 * math.cos(2 * math.pi * freq / rate)
    s1 = s2 = 0.0
    for x in samples:
        s0 = x + k * s1 - s2
        s2, s1 = s1, s0
    power = s1 * s1 + s2 * s2 - k * s1 * s2
    return math.sqrt(max(power, 0.0)) / (n / 2)


class ResamplerTest(unittest.TestCase):
    def test_invalid_rates(self):
        for a, b in ((0, 8000), (8000, 0), (-1, 8000)):
            with self.assertRaises(ValueError):
                Resampler(a, b)

    def test_same_rate_passthrough(self):
        data = pcm(range(100))
        self.assertEqual(Resampler(8000, 8000).process(data), data)

    def test_size_relations(self):
        for src, dst in ((8000, 48000), (48000, 8000), (8000, 44100), (44100, 8000), (8000, 16000), (16000, 8000)):
            r = Resampler(src, dst)
            total_in = total_out = 0
            for _ in range(50):
                blk = pcm(sine(300, 160 * src // 8000, src))
                total_in += len(blk) // 2
                total_out += len(r.process(blk)) // 2
            self.assertAlmostEqual(total_out / total_in, dst / src, delta=0.02, msg=(src, dst))

    def test_upsample_dc_preserved(self):
        out = unpcm(Resampler(8000, 48000).process(pcm([1000] * 160)))
        self.assertGreater(len(out), 900)
        self.assertTrue(all(x == 1000 for x in out))

    def test_downsample_dc_preserved(self):
        r = Resampler(48000, 8000)
        out = unpcm(r.process(pcm([-700] * 960)) + r.process(pcm([-700] * 960)))
        self.assertTrue(all(x == -700 for x in out))

    def test_chunked_equals_whole(self):
        data = sine(440, 1920, 48000)
        whole = unpcm(Resampler(48000, 8000).process(pcm(data)))
        r = Resampler(48000, 8000)
        parts = []
        for i in range(0, 1920, 137):  # blocos de tamanho irregular
            parts += unpcm(r.process(pcm(data[i:i + 137])))
        n = min(len(whole), len(parts))
        self.assertGreater(n, 250)
        self.assertEqual(whole[:n], parts[:n])

    def test_upsample_chunked_equals_whole(self):
        data = sine(440, 800, 8000)
        whole = unpcm(Resampler(8000, 48000).process(pcm(data)))
        r = Resampler(8000, 48000)
        parts = []
        for i in range(0, 800, 160):
            parts += unpcm(r.process(pcm(data[i:i + 160])))
        n = min(len(whole), len(parts))
        self.assertEqual(whole[:n], parts[:n])

    def test_no_discontinuity_at_block_boundaries(self):
        r = Resampler(8000, 48000)
        out = []
        for b in range(6):
            out += unpcm(r.process(pcm(sine(200, 160, 8000, 8000, b * 160))))
        steps = [abs(b - a) for a, b in zip(out, out[1:])]
        typical = sorted(steps)[len(steps) // 2]
        self.assertLessEqual(max(steps), typical * 3 + 5)

    def test_energy_roughly_preserved(self):
        r = Resampler(48000, 8000)
        out = unpcm(r.process(pcm(sine(500, 4800, 48000))))
        self.assertAlmostEqual(rms(out) / rms(sine(500, 4800, 48000)), 1.0, delta=0.1)
        r = Resampler(8000, 48000)
        out = unpcm(r.process(pcm(sine(500, 800, 8000))))
        self.assertAlmostEqual(rms(out) / rms(sine(500, 800, 8000)), 1.0, delta=0.1)

    def test_frequency_preserved(self):
        r = Resampler(8000, 16000)
        out = unpcm(r.process(pcm(sine(1000, 1600, 8000))))
        self.assertGreater(goertzel(out, 1000, 16000), 5 * goertzel(out, 3000, 16000))

    def test_no_overflow(self):
        r = Resampler(48000, 8000)
        out = unpcm(r.process(pcm([32767, -32768] * 480)))
        self.assertTrue(all(-32768 <= x <= 32767 for x in out))

    def test_reset_restarts_state(self):
        r = Resampler(8000, 44100)
        a = r.process(pcm(sine(300, 160)))
        r.reset()
        self.assertEqual(r.process(pcm(sine(300, 160))), a)

    def test_odd_byte_is_dropped_and_empty_ok(self):
        r = Resampler(8000, 48000)
        self.assertEqual(r.process(b""), b"")
        self.assertIsInstance(r.process(b"\x01\x00\x02"), bytes)


class ChannelsTest(unittest.TestCase):
    def test_mix_to_mono_average(self):
        self.assertEqual(unpcm(mix_to_mono(pcm([100, 300, -200, 200]), 2)), [200, 0])

    def test_mono_passthrough(self):
        d = pcm([1, 2, 3])
        self.assertEqual(mix_to_mono(d, 1), d)
        self.assertEqual(expand_from_mono(d, 1), d)

    def test_expand_duplicates(self):
        self.assertEqual(unpcm(expand_from_mono(pcm([5, -6]), 2)), [5, 5, -6, -6])
        self.assertEqual(len(expand_from_mono(pcm([1, 2, 3]), 4)), 3 * 4 * 2)

    def test_roundtrip(self):
        d = pcm(sine(300, 160))
        self.assertEqual(mix_to_mono(expand_from_mono(d, 2), 2), d)

    def test_mix_three_channels_and_clip(self):
        self.assertEqual(unpcm(mix_to_mono(pcm([32767, 32767, 32767]), 3)), [32767])


class TonesTest(unittest.TestCase):
    def test_frame_multiples(self):
        for kind in ("ring", "ringback", "waiting"):
            self.assertEqual(len(tones.cadence(kind)) % FRAME_BYTES, 0, kind)

    def test_ring_cadence_1s_on_2s_off(self):
        data = unpcm(tones.ring_cycle())
        self.assertEqual(len(data), 3 * SAMPLE_RATE)
        self.assertTrue(any(x != 0 for x in data[:8000]))
        self.assertTrue(all(x == 0 for x in data[8000:]))
        self.assertGreater(rms(data[400:7600]), 1000)

    def test_ring_frequencies_440_480(self):
        seg = unpcm(tones.ring_cycle())[800:7200]
        g440, g480, g1000 = goertzel(seg, 440), goertzel(seg, 480), goertzel(seg, 1000)
        self.assertGreater(g440, 20 * g1000)
        self.assertGreater(g480, 20 * g1000)
        self.assertAlmostEqual(g440 / g480, 1.0, delta=0.25)

    def test_ringback_cadence_1s_on_4s_off_425hz(self):
        data = unpcm(tones.ringback_cycle())
        self.assertEqual(len(data), 5 * SAMPLE_RATE)
        self.assertTrue(all(x == 0 for x in data[8000:]))
        seg = data[800:7200]
        self.assertGreater(goertzel(seg, 425), 20 * goertzel(seg, 700))

    def test_waiting_beep_200ms_425hz(self):
        b = tones.waiting_beep()
        self.assertEqual(len(b), 3200)  # 200 ms a 8 kHz, 16 bits
        data = unpcm(b)
        self.assertGreater(goertzel(data[100:1500], 425), 20 * goertzel(data[100:1500], 900))
        self.assertGreater(rms(data[200:1400]), 1000)

    def test_amplitude_never_saturates_and_has_fades(self):
        for kind in ("ring", "ringback", "waiting"):
            data = unpcm(tones.cadence(kind))
            self.assertLess(max(abs(x) for x in data), 32767 * 0.3)
            self.assertLess(abs(data[0]), 50)
            self.assertLess(abs(data[1599 if kind == "waiting" else 7999]), 400)

    def test_generate_tone_length_and_fade(self):
        t = tones.generate_tone([1000.0], 0.1)
        self.assertEqual(len(t), 1600)
        d = unpcm(t)
        self.assertEqual(d[0], 0)

    def test_silence(self):
        self.assertEqual(tones.silence(0.5), bytes(8000))

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            tones.cadence("sirene")
        with self.assertRaises(ValueError):
            next(tones.iter_frames("sirene"))

    def test_iter_frames_cycles(self):
        it = tones.iter_frames("waiting")
        frames = [next(it) for _ in range(25)]
        self.assertTrue(all(len(f) == FRAME_BYTES for f in frames))
        self.assertEqual(frames[:10], frames[10:20])
        self.assertEqual(b"".join(frames[:10]), tones.waiting_beep())

    def test_cadence_is_cached_and_stable(self):
        self.assertIs(tones.cadence("ring"), tones.cadence("ring"))


class RingtonePlayerTest(unittest.TestCase):
    def test_writes_frames_and_stops_once(self):
        got = []
        closed = []
        p = RingtonePlayer("ring", got.append, on_stop=lambda: closed.append(1))
        p.start()
        wait_until(lambda: len(got) >= 3)
        p.stop()
        p.stop()
        self.assertEqual(closed, [1])
        n = len(got)
        threading.Event().wait(0.08)
        self.assertEqual(len(got), n)
        self.assertTrue(all(len(f) == FRAME_BYTES for f in got))
        self.assertEqual(got[0], tones.ring_cycle()[:FRAME_BYTES])

    def test_invalid_kind_fails_at_creation(self):
        with self.assertRaises(ValueError):
            RingtonePlayer("nada", lambda f: None)

    def test_writer_exception_ends_thread_quietly(self):
        def boom(f):
            raise OSError("saída fechada")

        p = RingtonePlayer("waiting", boom)
        p.start()
        p._thread.join(1.0)
        self.assertFalse(p._thread.is_alive())
        p.stop()

    def test_pacing_about_20ms(self):
        import time

        t = []
        p = RingtonePlayer("ring", lambda f: t.append(time.monotonic()))
        p.start()
        wait_until(lambda: len(t) >= 11)
        p.stop()
        span = t[10] - t[0]
        self.assertGreater(span, 0.12)
        self.assertLess(span, 0.5)


if __name__ == "__main__":
    unittest.main()
