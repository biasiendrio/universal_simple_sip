"""SDP mínimo (RFC 4566 / RFC 3264) (spec v2, §11.3)."""

from __future__ import annotations

import unittest

from softphone.domain.sdp import (
    SdpError,
    answer_direction,
    build_sdp,
    negotiate,
    parse_sdp,
)

REMOTE = (
    "v=0\r\no=asterisk 1234 5678 IN IP4 203.0.113.5\r\ns=Asterisk\r\nc=IN IP4 203.0.113.5\r\nt=0 0\r\n"
    "m=audio 18000 RTP/AVP 8 0 101\r\na=rtpmap:8 PCMA/8000\r\na=rtpmap:0 PCMU/8000\r\n"
    "a=rtpmap:101 telephone-event/8000\r\na=fmtp:101 0-16\r\na=ptime:20\r\na=sendrecv\r\n"
)


class BuildTest(unittest.TestCase):
    def test_default_offer(self):
        s = build_sdp(ip="192.168.1.10", port=40000, sess_id=7, version=3)
        lines = s.split("\r\n")
        self.assertEqual(lines[0], "v=0")
        self.assertIn("o=softphone 7 3 IN IP4 192.168.1.10", lines)
        self.assertIn("c=IN IP4 192.168.1.10", lines)
        self.assertIn("m=audio 40000 RTP/AVP 0 8 101", lines)
        self.assertIn("a=rtpmap:0 PCMU/8000", lines)
        self.assertIn("a=rtpmap:8 PCMA/8000", lines)
        self.assertIn("a=rtpmap:101 telephone-event/8000", lines)
        self.assertIn("a=fmtp:101 0-16", lines)
        self.assertIn("a=sendrecv", lines)
        self.assertTrue(s.endswith("\r\n"))

    def test_direction_and_single_codec(self):
        s = build_sdp(ip="1.1.1.1", port=2, sess_id=1, version=1, direction="sendonly", payload_types=[8], dtmf_pt=None)
        self.assertIn("m=audio 2 RTP/AVP 8\r\n", s)
        self.assertIn("a=sendonly", s)
        self.assertNotIn("telephone-event", s)

    def test_custom_dtmf_pt(self):
        self.assertIn("m=audio 5 RTP/AVP 0 96", build_sdp(ip="1.1.1.1", port=5, sess_id=1, version=1, payload_types=[0], dtmf_pt=96))

    def test_build_parse_roundtrip(self):
        sd = parse_sdp(build_sdp(ip="10.0.0.9", port=40002, sess_id=11, version=4, direction="recvonly"))
        a = sd.audio()
        self.assertEqual((sd.sess_id, sd.sess_version, sd.origin_ip, sd.connection), (11, 4, "10.0.0.9", "10.0.0.9"))
        self.assertEqual((a.port, a.formats, a.direction), (40002, [0, 8, 101], "recvonly"))
        self.assertEqual(a.rtpmap[101], "telephone-event/8000")


class ParseTest(unittest.TestCase):
    def test_full(self):
        sd = parse_sdp(REMOTE)
        a = sd.audio()
        self.assertEqual(a.port, 18000)
        self.assertEqual(a.formats, [8, 0, 101])
        self.assertEqual(a.rtpmap[8], "PCMA/8000")
        self.assertEqual(a.fmtp[101], "0-16")
        self.assertEqual(a.direction, "sendrecv")
        self.assertEqual(sd.connection, "203.0.113.5")
        self.assertEqual(sd.username, "asterisk")
        self.assertIn("ptime:20", a.attrs)

    def test_media_level_connection_and_session_direction(self):
        sd = parse_sdp("v=0\no=- 1 1 IN IP4 1.1.1.1\ns=-\na=sendonly\nt=0 0\nm=audio 4000 RTP/AVP 0\nc=IN IP4 9.9.9.9\n")
        self.assertEqual(sd.direction, "sendonly")
        self.assertEqual(sd.audio().connection, "9.9.9.9")
        self.assertIsNone(sd.connection)

    def test_lf_only_and_blank_lines(self):
        sd = parse_sdp("v=0\n\n\no=- 1 1 IN IP4 1.1.1.1\nm=audio 1000 RTP/AVP 0\n")
        self.assertEqual(sd.audio().port, 1000)

    def test_multicast_ttl_suffix_removed(self):
        self.assertEqual(parse_sdp("v=0\nc=IN IP4 224.2.1.1/127\nm=audio 1 RTP/AVP 0\n").connection, "224.2.1.1")

    def test_bytes_input(self):
        self.assertEqual(parse_sdp(REMOTE.encode()).audio().port, 18000)

    def test_ignores_non_audio_first(self):
        sd = parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=video 5000 RTP/AVP 96\nm=audio 6000 RTP/AVP 0\n")
        self.assertEqual(sd.audio().port, 6000)
        self.assertEqual(len(sd.media), 2)

    def test_no_audio(self):
        self.assertIsNone(parse_sdp("v=0\nm=video 5000 RTP/AVP 96\n").audio())

    def test_errors(self):
        with self.assertRaises(SdpError):
            parse_sdp("o=- 1 1 IN IP4 1.1.1.1\nm=audio 1 RTP/AVP 0\n")  # sem v=
        with self.assertRaises(SdpError):
            parse_sdp("v=0\nm=audio 1\n")
        with self.assertRaises(SdpError):
            parse_sdp("v=0\nm=audio abc RTP/AVP 0\n")

    def test_bad_origin_numbers_tolerated(self):
        sd = parse_sdp("v=0\no=u x y IN IP4 1.1.1.1\nm=audio 1 RTP/AVP 0\n")
        self.assertEqual(sd.sess_version, 0)


class NegotiateTest(unittest.TestCase):
    def test_peer_preference_wins(self):
        n = negotiate(parse_sdp(REMOTE))
        self.assertEqual((n.payload_type, n.codec, n.dtmf_pt, n.remote_addr), (8, "PCMA", 101, ("203.0.113.5", 18000)))
        self.assertEqual(n.remote_direction, "sendrecv")
        self.assertFalse(n.remote_hold)

    def test_only_alaw(self):
        n = negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 8\n"))
        self.assertEqual(n.codec, "PCMA")
        self.assertIsNone(n.dtmf_pt)

    def test_static_pt_without_rtpmap(self):
        self.assertEqual(negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 0\n")).payload_type, 0)

    def test_dynamic_pt_mapped_to_pcmu(self):
        n = negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 96\na=rtpmap:96 PCMU/8000\n"))
        self.assertEqual((n.payload_type, n.codec), (0, "PCMU"))

    def test_no_compatible_codec(self):
        for body in ("v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 18\n",       # G.729
                     "v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 111\na=rtpmap:111 opus/48000/2\n"):
            self.assertIsNone(negotiate(parse_sdp(body)))

    def test_port_zero_means_rejected(self):
        self.assertIsNone(negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=audio 0 RTP/AVP 0\n")))

    def test_no_connection(self):
        self.assertIsNone(negotiate(parse_sdp("v=0\nm=audio 4000 RTP/AVP 0\n")))

    def test_no_audio(self):
        self.assertIsNone(negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=video 4000 RTP/AVP 0\n")))

    def test_local_pts_restrict(self):
        self.assertEqual(negotiate(parse_sdp(REMOTE), local_pts=(0,)).payload_type, 0)
        self.assertIsNone(negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 8\n"), local_pts=(0,)))

    def test_telephone_event_requires_8000(self):
        n = negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 0 101\na=rtpmap:101 telephone-event/16000\n"))
        self.assertIsNone(n.dtmf_pt)

    def test_custom_telephone_event_pt(self):
        n = negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 0 96\na=rtpmap:96 telephone-event/8000\n"))
        self.assertEqual(n.dtmf_pt, 96)

    def test_remote_hold_variants(self):
        base = "v=0\nc=IN IP4 1.1.1.1\nm=audio 4000 RTP/AVP 0\n"
        self.assertTrue(negotiate(parse_sdp(base + "a=sendonly\n")).remote_hold)
        self.assertTrue(negotiate(parse_sdp(base + "a=inactive\n")).remote_hold)
        self.assertFalse(negotiate(parse_sdp(base + "a=recvonly\n")).remote_hold)
        self.assertTrue(negotiate(parse_sdp("v=0\nc=IN IP4 0.0.0.0\nm=audio 4000 RTP/AVP 0\n")).remote_hold)

    def test_session_level_direction_inherited(self):
        n = negotiate(parse_sdp("v=0\nc=IN IP4 1.1.1.1\na=sendonly\nm=audio 4000 RTP/AVP 0\n"))
        self.assertEqual(n.remote_direction, "sendonly")


class AnswerDirectionTest(unittest.TestCase):
    def test_table(self):
        cases = {
            ("sendrecv", False): "sendrecv", ("sendrecv", True): "sendonly",
            ("sendonly", False): "recvonly", ("sendonly", True): "recvonly",
            ("inactive", False): "inactive", ("inactive", True): "inactive",
            ("recvonly", False): "sendonly", ("recvonly", True): "inactive",
        }
        for (offered, held), want in cases.items():
            self.assertEqual(answer_direction(offered, held), want, (offered, held))


if __name__ == "__main__":
    unittest.main()
