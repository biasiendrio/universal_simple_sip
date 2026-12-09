"""RTP (RFC 3550) e DTMF RFC 2833/4733 (spec v2, §11.3)."""

from __future__ import annotations

import struct
import unittest

from softphone.domain import rtp
from softphone.domain.rtp import RtpError, build_dtmf, build_rtp, parse_dtmf, parse_rtp


class RtpPacketTest(unittest.TestCase):
    def test_header_layout(self):
        raw = build_rtp(0, 0x1234, 0xAABBCCDD, 0x01020304, b"\x01\x02")
        self.assertEqual(raw[:12], bytes.fromhex("8000" "1234" "aabbccdd" "01020304"))
        self.assertEqual(raw[12:], b"\x01\x02")

    def test_marker_bit(self):
        raw = build_rtp(8, 1, 2, 3, b"", marker=True)
        self.assertEqual(raw[1], 0x88)
        self.assertTrue(parse_rtp(raw).marker)
        self.assertFalse(parse_rtp(build_rtp(8, 1, 2, 3, b"")).marker)

    def test_roundtrip(self):
        p = parse_rtp(build_rtp(101, 65535, 4294967295, 7, b"abc", True))
        self.assertEqual((p.payload_type, p.seq, p.timestamp, p.ssrc, p.payload, p.marker), (101, 65535, 4294967295, 7, b"abc", True))

    def test_wraparound_masks(self):
        raw = build_rtp(0, 70000, 2**32 + 5, 2**32 + 9, b"")
        p = parse_rtp(raw)
        self.assertEqual((p.seq, p.timestamp, p.ssrc), (70000 & 0xFFFF, 5, 9))

    def test_serialize_method(self):
        p = rtp.RtpPacket(0, 5, 160, 9, b"xy")
        self.assertEqual(parse_rtp(p.serialize()), p)

    def test_too_short(self):
        with self.assertRaises(RtpError):
            parse_rtp(b"\x80\x00\x00")

    def test_bad_version(self):
        with self.assertRaises(RtpError):
            parse_rtp(b"\x40" + bytes(11))

    def test_csrc_skipped(self):
        raw = bytearray(build_rtp(0, 1, 2, 3, b"PAY"))
        raw[0] = 0x82  # CC = 2
        raw[12:12] = bytes(8)
        self.assertEqual(parse_rtp(bytes(raw)).payload, b"PAY")

    def test_extension_skipped(self):
        raw = bytearray(build_rtp(0, 1, 2, 3, b""))
        raw[0] |= 0x10
        raw += struct.pack("!HH", 0xBEDE, 1) + bytes(4) + b"DATA"
        self.assertEqual(parse_rtp(bytes(raw)).payload, b"DATA")

    def test_truncated_extension(self):
        raw = bytearray(build_rtp(0, 1, 2, 3, b""))
        raw[0] |= 0x10
        with self.assertRaises(RtpError):
            parse_rtp(bytes(raw))

    def test_padding_removed(self):
        raw = bytearray(build_rtp(0, 1, 2, 3, b"DATA" + b"\x00\x00\x03"))
        raw[0] |= 0x20
        self.assertEqual(parse_rtp(bytes(raw)).payload, b"DATA")

    def test_invalid_padding(self):
        raw = bytearray(build_rtp(0, 1, 2, 3, b"AB\xff"))
        raw[0] |= 0x20
        with self.assertRaises(RtpError):
            parse_rtp(bytes(raw))

    def test_empty_payload(self):
        self.assertEqual(parse_rtp(build_rtp(0, 1, 2, 3, b"")).payload, b"")


class DtmfTest(unittest.TestCase):
    def test_digit_mapping(self):
        for i, d in enumerate("0123456789*#ABCD"):
            self.assertEqual(rtp.digit_to_event(d), i)
            self.assertEqual(rtp.event_to_digit(i), d)
        self.assertEqual(rtp.digit_to_event("a"), 12)

    def test_invalid_digit(self):
        for bad in ("", "E", "12", "x", "+"):
            with self.assertRaises(ValueError):
                rtp.digit_to_event(bad)

    def test_event_to_digit_out_of_range(self):
        self.assertIsNone(rtp.event_to_digit(16))
        self.assertIsNone(rtp.event_to_digit(-1))

    def test_build_layout(self):
        self.assertEqual(build_dtmf(5, False, 160, 10), bytes([5, 10, 0, 160]))
        self.assertEqual(build_dtmf(5, True, 1280, 10), bytes([5, 0x8A, 0x05, 0x00]))

    def test_roundtrip(self):
        ev = parse_dtmf(build_dtmf(11, True, 800, 7))
        self.assertEqual((ev.event, ev.end, ev.volume, ev.duration, ev.digit), (11, True, 7, 800, "#"))
        ev = parse_dtmf(build_dtmf(0, False, 160))
        self.assertFalse(ev.end)
        self.assertEqual(ev.digit, "0")

    def test_duration_saturates(self):
        self.assertEqual(parse_dtmf(build_dtmf(1, True, 10**6)).duration, 0xFFFF)

    def test_short_payload(self):
        with self.assertRaises(RtpError):
            parse_dtmf(b"\x01\x02")

    def test_unknown_event_digit_none(self):
        self.assertIsNone(parse_dtmf(build_dtmf(40, False, 160)).digit)


if __name__ == "__main__":
    unittest.main()
