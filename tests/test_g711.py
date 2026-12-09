"""G.711 (PCMU/PCMA) com valores conhecidos e propriedades (spec v2, §11.3)."""

from __future__ import annotations

import struct
import unittest
from array import array

from softphone.domain import g711


def pcm(*samples: int) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


def unpcm(data: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(data) // 2}h", data))


class KnownValuesTest(unittest.TestCase):
    def test_ulaw_decode_vectors(self):
        for byte, lin in ((0x00, -32124), (0x80, 32124), (0xFF, 0), (0x7F, 0), (0xFE, 8), (0x7E, -8)):
            self.assertEqual(g711.ulaw_to_linear(byte), lin, hex(byte))

    def test_alaw_decode_vectors(self):
        for byte, lin in ((0xD5, 8), (0x55, -8), (0xAA, 32256), (0x2A, -32256)):
            self.assertEqual(g711.alaw_to_linear(byte), lin, hex(byte))

    def test_ulaw_encode_vectors(self):
        self.assertEqual(g711.linear_to_ulaw(0), 0xFF)
        self.assertEqual(g711.linear_to_ulaw(32767), 0x80)
        self.assertEqual(g711.linear_to_ulaw(-32768), 0x00)
        self.assertEqual(g711.linear_to_ulaw(1000), 0xCE)

    def test_alaw_encode_vectors(self):
        self.assertEqual(g711.linear_to_alaw(0), 0xD5)
        self.assertEqual(g711.linear_to_alaw(32767), 0xAA)
        self.assertEqual(g711.linear_to_alaw(-32768), 0x2A)

    def test_silence_constants(self):
        self.assertEqual(g711.SILENCE_ULAW, 0xFF)
        self.assertEqual(g711.SILENCE_ALAW, 0xD5)
        self.assertEqual(g711.ulaw_encode(bytes(320)), bytes([0xFF]) * 160)
        self.assertEqual(g711.alaw_encode(bytes(320)), bytes([0xD5]) * 160)

    def test_payload_types(self):
        self.assertEqual((g711.PCMU, g711.PCMA), (0, 8))


class RoundTripTest(unittest.TestCase):
    def test_ulaw_byte_roundtrip_is_identity(self):
        # 0x7F e 0xFF representam ambos 0 (só 0xFF é emitido pelo codificador)
        for b in range(256):
            if b == 0x7F:
                continue
            self.assertEqual(g711.linear_to_ulaw(g711.ulaw_to_linear(b)), b, hex(b))

    def test_alaw_byte_roundtrip_is_identity(self):
        for b in range(256):
            self.assertEqual(g711.linear_to_alaw(g711.alaw_to_linear(b)), b, hex(b))

    def test_quantization_error_is_bounded(self):
        for conv_enc, conv_dec in ((g711.ulaw_encode, g711.ulaw_decode), (g711.alaw_encode, g711.alaw_decode)):
            for x in range(-32768, 32768, 7):
                y = unpcm(conv_dec(conv_enc(pcm(x))))[0]
                self.assertLessEqual(abs(x - y), abs(x) // 16 + 20, (x, y))

    def test_sign_preserved(self):
        for x in (-30000, -1000, -50, 50, 1000, 30000):
            for enc, dec in ((g711.ulaw_encode, g711.ulaw_decode), (g711.alaw_encode, g711.alaw_decode)):
                y = unpcm(dec(enc(pcm(x))))[0]
                self.assertEqual(y > 0, x > 0)

    def test_monotonic(self):
        prev = None
        for x in range(-32768, 32768, 13):
            v = g711.ulaw_to_linear(g711.linear_to_ulaw(x))
            if prev is not None:
                self.assertGreaterEqual(v, prev)
            prev = v


class BufferApiTest(unittest.TestCase):
    def test_length_relations(self):
        frame = bytes(320)
        self.assertEqual(len(g711.encode(0, frame)), 160)
        self.assertEqual(len(g711.decode(8, bytes(160))), 320)

    def test_odd_trailing_byte_is_ignored(self):
        self.assertEqual(len(g711.ulaw_encode(bytes(321))), 160)

    def test_empty(self):
        self.assertEqual(g711.ulaw_encode(b""), b"")
        self.assertEqual(g711.alaw_decode(b""), b"")

    def test_dispatch_by_payload_type(self):
        data = pcm(100, -100, 5000, -5000)
        self.assertEqual(g711.encode(0, data), g711.ulaw_encode(data))
        self.assertEqual(g711.encode(8, data), g711.alaw_encode(data))
        self.assertEqual(g711.decode(0, b"\x10\x90"), g711.ulaw_decode(b"\x10\x90"))
        self.assertEqual(g711.decode(8, b"\x10\x90"), g711.alaw_decode(b"\x10\x90"))

    def test_unsupported_payload_type(self):
        with self.assertRaises(ValueError):
            g711.encode(18, bytes(4))
        with self.assertRaises(ValueError):
            g711.decode(101, bytes(4))

    def test_full_scale_clipping(self):
        out = unpcm(g711.ulaw_decode(g711.ulaw_encode(pcm(32767, -32768))))
        self.assertGreater(out[0], 30000)
        self.assertLess(out[1], -30000)

    def test_little_endian_samples(self):
        # 0x0100 = 256 em s16le
        self.assertEqual(g711.ulaw_encode(b"\x00\x01"), bytes([g711.linear_to_ulaw(256)]))

    def test_sine_energy_preserved(self):
        import math

        samples = [int(10000 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(800)]
        back = unpcm(g711.ulaw_decode(g711.ulaw_encode(pcm(*samples))))
        e1 = sum(s * s for s in samples)
        e2 = sum(s * s for s in back)
        self.assertLess(abs(e1 - e2) / e1, 0.03)


if __name__ == "__main__":
    unittest.main()
