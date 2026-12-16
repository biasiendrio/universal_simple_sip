"""Ganho em software (``softphone/audio/gain.py``): função pura, sem Tk e sem rede."""

from __future__ import annotations

import math
import struct
import unittest

from softphone.audio.gain import apply_gain, gain_for_percent


def pcm(*samples: int) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


def unpcm(data: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(data) // 2}h", data))


class GainCurveTest(unittest.TestCase):
    def test_endpoints_and_half(self):
        self.assertEqual(gain_for_percent(100), 1.0)
        self.assertEqual(gain_for_percent(0), 0.0)
        self.assertAlmostEqual(gain_for_percent(50), 0.25)

    def test_fifty_percent_is_minus_12_db(self):
        self.assertAlmostEqual(20 * math.log10(gain_for_percent(50)), -12.04, delta=0.05)

    def test_never_above_unity_and_clamped(self):
        self.assertEqual(gain_for_percent(150), 1.0)
        self.assertEqual(gain_for_percent(10_000), 1.0)
        self.assertEqual(gain_for_percent(-5), 0.0)

    def test_monotonic(self):
        g = [gain_for_percent(p) for p in range(0, 101)]
        self.assertEqual(g, sorted(g))
        self.assertTrue(all(0.0 <= x <= 1.0 for x in g))


class ApplyGainTest(unittest.TestCase):
    SAMPLES = (0, 1, -1, 1000, -1000, 32767, -32768, 12345, -23456)

    def test_unity_returns_identical_bytes(self):
        data = pcm(*self.SAMPLES)
        self.assertEqual(apply_gain(data, 1.0), data)
        self.assertEqual(apply_gain(data, gain_for_percent(100)), data)

    def test_above_unity_never_amplifies(self):
        data = pcm(*self.SAMPLES)
        self.assertEqual(apply_gain(data, 4.0), data)

    def test_zero_is_silence_same_size(self):
        data = pcm(*self.SAMPLES)
        out = apply_gain(data, 0.0)
        self.assertEqual(out, bytes(len(data)))
        self.assertEqual(apply_gain(data, -1.0), bytes(len(data)))
        self.assertEqual(apply_gain(data, gain_for_percent(0)), bytes(len(data)))

    def test_half_percent_is_quarter_amplitude(self):
        out = unpcm(apply_gain(pcm(10000, -10000, 4000), gain_for_percent(50)))
        self.assertEqual(out, [2500, -2500, 1000])

    def test_size_preserved_for_every_gain(self):
        data = pcm(*([7000] * 160))
        for g in (0.0, 0.01, 0.25, 0.5, 0.999, 1.0):
            self.assertEqual(len(apply_gain(data, g)), len(data), g)

    def test_odd_trailing_byte_preserved_and_size_kept(self):
        data = pcm(1000, 2000) + b"\x7f"
        out = apply_gain(data, 0.5)
        self.assertEqual(len(out), 5)
        self.assertEqual(out[-1:], b"\x7f")
        self.assertEqual(unpcm(out[:4]), [500, 1000])

    def test_empty_and_single_byte(self):
        self.assertEqual(apply_gain(b"", 0.5), b"")
        self.assertEqual(apply_gain(b"\x01", 0.5), b"\x01")
        self.assertEqual(apply_gain(b"", 0.0), b"")

    def test_no_overflow_at_extremes(self):
        for g in (0.1, 0.5, 0.9999, 1.0):
            out = unpcm(apply_gain(pcm(32767, -32768), g))  # struct.unpack levantaria se saísse de s16
            self.assertTrue(-32768 <= out[0] <= 32767 and -32768 <= out[1] <= 32767)
            self.assertLessEqual(abs(out[0]), 32767)
            self.assertLessEqual(abs(out[1]), 32768)

    def test_sign_and_order_kept(self):
        out = unpcm(apply_gain(pcm(100, -100, 200, -200), 0.5))
        self.assertEqual(out, [50, -50, 100, -100])

    def test_accepts_bytearray_and_memoryview_input(self):
        data = pcm(1000, -1000)
        self.assertEqual(unpcm(apply_gain(bytearray(data), 0.5)), [500, -500])
        self.assertEqual(unpcm(apply_gain(memoryview(data), 0.5)), [500, -500])
        self.assertIsInstance(apply_gain(bytearray(data), 1.0), bytes)

    def test_does_not_mutate_input(self):
        data = bytearray(pcm(1000, -1000))
        apply_gain(data, 0.5)
        self.assertEqual(unpcm(bytes(data)), [1000, -1000])


if __name__ == "__main__":
    unittest.main()
