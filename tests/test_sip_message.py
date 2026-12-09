"""Parser e serializador de mensagens SIP (RFC 3261 §7) (spec v2, §11.3)."""

from __future__ import annotations

import unittest

from softphone.domain.sip_message import (
    SipMessage,
    SipParseError,
    new_branch,
    new_call_id,
    new_tag,
    parse_cseq,
    parse_message,
    parse_via,
)

INVITE = (
    "INVITE sip:bob@biloxi.com SIP/2.0\r\n"
    "Via: SIP/2.0/UDP pc33.atlanta.com;branch=z9hG4bK776asdhds\r\n"
    "Max-Forwards: 70\r\n"
    "To: Bob <sip:bob@biloxi.com>\r\n"
    "From: Alice <sip:alice@atlanta.com>;tag=1928301774\r\n"
    "Call-ID: a84b4c76e66710@pc33.atlanta.com\r\n"
    "CSeq: 314159 INVITE\r\n"
    "Contact: <sip:alice@pc33.atlanta.com>\r\n"
    "Content-Type: application/sdp\r\n"
    "Content-Length: 4\r\n"
    "\r\n"
    "v=0\n"
)


class ParseTest(unittest.TestCase):
    def test_request(self):
        m = parse_message(INVITE)
        self.assertTrue(m.is_request and not m.is_response)
        self.assertEqual((m.method, m.uri), ("INVITE", "sip:bob@biloxi.com"))
        self.assertEqual(m.call_id, "a84b4c76e66710@pc33.atlanta.com")
        self.assertEqual(m.cseq, (314159, "INVITE"))
        self.assertEqual(m.branch, "z9hG4bK776asdhds")
        self.assertEqual(m.body, b"v=0\n")
        self.assertEqual(m.text_body, "v=0\n")

    def test_response(self):
        m = parse_message("SIP/2.0 180 Ringing\r\nCall-ID: x\r\nCSeq: 1 INVITE\r\nVia: SIP/2.0/UDP h;branch=b\r\n\r\n")
        self.assertTrue(m.is_response)
        self.assertEqual((m.status, m.reason), (180, "Ringing"))

    def test_response_without_reason(self):
        m = parse_message("SIP/2.0 200\r\nCall-ID: x\r\nCSeq: 1 INVITE\r\n\r\n")
        self.assertEqual(m.status, 200)
        self.assertEqual(m.reason, "")
        self.assertTrue(m.serialize().startswith(b"SIP/2.0 200 OK\r\n"))

    def test_case_insensitive_headers(self):
        m = parse_message("OPTIONS sip:a SIP/2.0\r\ncall-id: abc\r\nCSEQ: 1 OPTIONS\r\nuser-agent: x\r\n\r\n")
        self.assertEqual(m.get("Call-ID"), "abc")
        self.assertEqual(m.get("call-id"), "abc")
        self.assertEqual(m.get("User-Agent"), "x")

    def test_compact_forms(self):
        m = parse_message("BYE sip:a SIP/2.0\r\ni: cid1\r\nCSeq: 2 BYE\r\nf: <sip:a@h>;tag=1\r\nt: <sip:b@h>\r\nv: SIP/2.0/UDP h;branch=z9hG4bKx\r\nm: <sip:c@h>\r\nl: 0\r\n\r\n")
        self.assertEqual(m.call_id, "cid1")
        self.assertEqual(m.get("From"), "<sip:a@h>;tag=1")
        self.assertEqual(m.get("To"), "<sip:b@h>")
        self.assertEqual(m.branch, "z9hG4bKx")
        self.assertEqual(m.get("Contact"), "<sip:c@h>")

    def test_folded_headers(self):
        m = parse_message("INVITE sip:a SIP/2.0\r\nCall-ID: a\r\nCSeq: 1 INVITE\r\nSubject: I know you're there,\r\n    pick up the phone\r\n\tand talk to me!\r\n\r\n")
        self.assertEqual(m.get("Subject"), "I know you're there, pick up the phone and talk to me!")

    def test_bare_lf(self):
        m = parse_message("OPTIONS sip:a SIP/2.0\nCall-ID: a\nCSeq: 1 OPTIONS\n\nbody")
        self.assertEqual(m.body, b"body")

    def test_multiple_via_lists(self):
        m = parse_message("INVITE sip:a SIP/2.0\r\nVia: SIP/2.0/UDP a;branch=1, SIP/2.0/UDP b;branch=2\r\nVia: SIP/2.0/UDP c;branch=3\r\nCall-ID: x\r\nCSeq: 1 INVITE\r\n\r\n")
        self.assertEqual(len(m.get_all("Via")), 2)
        self.assertEqual(len(m.get_list("Via")), 3)
        self.assertEqual(m.top_via.host, "a")

    def test_content_length_trims_body(self):
        m = parse_message("MESSAGE sip:a SIP/2.0\r\nCall-ID: x\r\nCSeq: 1 MESSAGE\r\nContent-Length: 3\r\n\r\nabcdef")
        self.assertEqual(m.body, b"abc")

    def test_truncated_body_kept(self):
        m = parse_message("MESSAGE sip:a SIP/2.0\r\nCall-ID: x\r\nCSeq: 1 MESSAGE\r\nContent-Length: 50\r\n\r\nabc")
        self.assertEqual(m.body, b"abc")

    def test_no_blank_line(self):
        m = parse_message("OPTIONS sip:a SIP/2.0\r\nCall-ID: a\r\nCSeq: 1 OPTIONS\r\n")
        self.assertEqual(m.body, b"")

    def test_leading_crlf_keepalive_prefix(self):
        m = parse_message("\r\n\r\nOPTIONS sip:a SIP/2.0\r\nCall-ID: a\r\nCSeq: 1 OPTIONS\r\n\r\n")
        self.assertEqual(m.method, "OPTIONS")

    def test_latin1_header_fallback(self):
        raw = "OPTIONS sip:a SIP/2.0\r\nCall-ID: a\r\nCSeq: 1 OPTIONS\r\nSubject: caf\xe9\r\n\r\n".encode("latin-1")
        self.assertEqual(parse_message(raw).get("Subject"), "caf\xe9")

    def test_errors(self):
        for bad in (b"", b"\r\n\r\n", b"GARBAGE\r\n\r\n", b"INVITE sip:a HTTP/1.1\r\n\r\n",
                    b"INVITE sip:a SIP/2.0\r\nCSeq: 1 INVITE\r\n\r\n",       # sem Call-ID
                    b"INVITE sip:a SIP/2.0\r\nCall-ID: x\r\n\r\n",           # sem CSeq
                    b"INVITE sip:a SIP/2.0\r\nBadHeader\r\nCall-ID: x\r\nCSeq: 1 INVITE\r\n\r\n",
                    b"\x00\x01\x02\x03"):
            with self.assertRaises(SipParseError, msg=bad):
                parse_message(bad)

    def test_bytes_and_str_equivalent(self):
        self.assertEqual(parse_message(INVITE).serialize(), parse_message(INVITE.encode()).serialize())


class SerializeTest(unittest.TestCase):
    def test_roundtrip(self):
        m = parse_message(INVITE)
        again = parse_message(m.serialize())
        self.assertEqual(again.headers, m.headers)
        self.assertEqual(again.body, m.body)
        self.assertEqual((again.method, again.uri), (m.method, m.uri))

    def test_content_length_recomputed(self):
        m = SipMessage(method="MESSAGE", uri="sip:a")
        m.add("Call-ID", "x")
        m.add("CSeq", "1 MESSAGE")
        m.add("Content-Length", "999")
        m.body = b"hello"
        raw = m.serialize()
        self.assertEqual(raw.count(b"Content-Length"), 1)
        self.assertIn(b"Content-Length: 5\r\n\r\nhello", raw)

    def test_crlf_only(self):
        m = SipMessage(method="OPTIONS", uri="sip:a")
        m.add("Call-ID", "x")
        raw = m.serialize()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertTrue(raw.endswith(b"\r\n\r\n"))

    def test_bytes_dunder(self):
        m = SipMessage(status=404)
        self.assertEqual(bytes(m), m.serialize())
        self.assertTrue(m.serialize().startswith(b"SIP/2.0 404 Not Found\r\n"))

    def test_utf8_body(self):
        m = SipMessage(method="MESSAGE", uri="sip:a", body="olá".encode())
        self.assertIn(b"Content-Length: 4", m.serialize())


class HeaderOpsTest(unittest.TestCase):
    def test_set_replaces_first_and_removes_dups(self):
        m = SipMessage(method="X", uri="sip:a")
        m.add("Route", "<a>")
        m.add("Via", "v")
        m.add("Route", "<b>")
        m.set("route", "<c>")
        self.assertEqual(m.get_all("Route"), ["<c>"])
        self.assertEqual([k for k, _ in m.headers], ["Route", "Via"])

    def test_set_appends_when_missing(self):
        m = SipMessage(method="X", uri="sip:a")
        m.set("Expires", "60")
        self.assertEqual(m.get("expires"), "60")

    def test_prepend_remove_and_default(self):
        m = SipMessage(method="X", uri="sip:a")
        m.add("A", "1")
        m.prepend("Via", "top")
        self.assertEqual(m.headers[0], ("Via", "top"))
        m.remove("a")
        self.assertIsNone(m.get("A"))
        self.assertEqual(m.get("A", "dflt"), "dflt")

    def test_canonical_names(self):
        m = SipMessage(method="X", uri="sip:a")
        m.add("www-authenticate", "x")
        m.add("call-id", "y")
        m.add("x-custom-thing", "z")
        self.assertEqual([k for k, _ in m.headers], ["WWW-Authenticate", "Call-ID", "X-Custom-Thing"])


class HelpersTest(unittest.TestCase):
    def test_cseq(self):
        self.assertEqual(parse_cseq("12 invite"), (12, "INVITE"))
        for bad in ("", "abc INVITE", "1", "1 INVITE extra"):
            with self.assertRaises(SipParseError):
                parse_cseq(bad)

    def test_via(self):
        v = parse_via("SIP/2.0/UDP 10.0.0.1:5060;rport;branch=z9hG4bKabc;received=1.2.3.4")
        self.assertEqual((v.transport, v.host, v.port), ("UDP", "10.0.0.1", 5060))
        self.assertEqual(v.branch, "z9hG4bKabc")
        self.assertEqual(v.param("rport"), "")
        self.assertEqual(v.param("received"), "1.2.3.4")
        self.assertIsNone(v.param("nope"))
        self.assertIsNone(parse_via("SIP / 2.0 / udp host").port)

    def test_via_errors(self):
        with self.assertRaises(SipParseError):
            parse_via("garbage")

    def test_generators_are_unique_and_valid(self):
        self.assertTrue(new_branch().startswith("z9hG4bK"))
        self.assertEqual(len({new_branch() for _ in range(200)}), 200)
        self.assertEqual(len({new_tag() for _ in range(200)}), 200)
        self.assertTrue(new_call_id("h").endswith("@h"))


if __name__ == "__main__":
    unittest.main()
