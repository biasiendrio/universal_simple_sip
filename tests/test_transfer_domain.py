"""Domínio da transferência cega: destino do Refer-To, sipfrag e Subscription-State (sem rede, sem Tk)."""

from __future__ import annotations

import unittest

from softphone.domain.enums import EndReason
from softphone.domain.transfer import (
    MAX_TARGET_LEN,
    TransferTargetError,
    is_refer_event,
    normalize_refer_target,
    parse_sipfrag,
    parse_subscription_state,
)

DOM = "pbx.test"


class NormalizeTargetTest(unittest.TestCase):
    def test_extension_gets_default_domain(self):
        self.assertEqual(normalize_refer_target("200", DOM), "sip:200@pbx.test")

    def test_formatted_number_is_cleaned(self):
        self.assertEqual(normalize_refer_target("(11) 9999-8888", DOM), "sip:1199998888@pbx.test")

    def test_full_uri_kept(self):
        self.assertEqual(normalize_refer_target("sip:bob@example.com", DOM), "sip:bob@example.com")

    def test_user_at_host_gets_scheme(self):
        self.assertEqual(normalize_refer_target("bob@example.com", DOM), "sip:bob@example.com")

    def test_surrounding_spaces_ignored(self):
        self.assertEqual(normalize_refer_target("  200  ", DOM), "sip:200@pbx.test")

    def test_same_as_outgoing_uri(self):
        from softphone.domain.sip_uri import dial_uri, user_part_for_dial
        for t in ("200", "sip:a@b.c", "x@y.z", "+5511999"):
            self.assertEqual(normalize_refer_target(t, DOM), dial_uri(user_part_for_dial(t), DOM))

    def assert_rejected(self, text):
        with self.assertRaises(TransferTargetError) as cm:
            normalize_refer_target(text, DOM)
        self.assertTrue(str(cm.exception))
        return str(cm.exception)

    def test_empty_and_blank(self):
        for t in ("", "   ", "\t"):
            self.assert_rejected(t)

    def test_non_string(self):
        self.assert_rejected(None)  # type: ignore[arg-type]

    def test_only_scheme(self):
        self.assert_rejected("sip:")

    def test_too_long(self):
        self.assert_rejected("1" * (MAX_TARGET_LEN + 1))

    def test_header_injection_crlf(self):
        for t in ("200\r\nBye: x", "200\nVia: x", "2\x0000", "sip:a@b\r\nX: y"):
            self.assert_rejected(t)

    def test_trailing_newline_is_stripped_not_injected(self):
        uri = normalize_refer_target("200\r\n", DOM)
        self.assertEqual(uri, "sip:200@pbx.test")
        self.assertNotIn("\n", uri)

    def test_forbidden_chars(self):
        for t in ("<sip:a@b>", "a>b", 'a"b', "a b@c.d", "sip:a b@c"):
            self.assert_rejected(t)

    def test_messages_are_portuguese(self):
        self.assertIn("destino", self.assert_rejected("").lower())

    def test_error_is_valueerror(self):
        self.assertTrue(issubclass(TransferTargetError, ValueError))


class SipfragTest(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(parse_sipfrag(b"SIP/2.0 180 Ringing\r\n"), (180, "Ringing"))
        self.assertEqual(parse_sipfrag("SIP/2.0 200 OK"), (200, "OK"))

    def test_multiword_reason_and_no_reason(self):
        self.assertEqual(parse_sipfrag(b"SIP/2.0 603 Decline Now\r\n"), (603, "Decline Now"))
        self.assertEqual(parse_sipfrag(b"SIP/2.0 100"), (100, ""))

    def test_leading_blank_lines_and_headers_after(self):
        self.assertEqual(parse_sipfrag(b"\r\n\r\nSIP/2.0 486 Busy Here\r\nContact: x\r\n"), (486, "Busy Here"))

    def test_case_insensitive(self):
        self.assertEqual(parse_sipfrag(b"sip/2.0 183 Session Progress"), (183, "Session Progress"))

    def test_garbage_is_none(self):
        for body in (None, b"", b"   \r\n", b"hello", b"SIP/2.0 abc", b"SIP/2.0 99 X", b"INVITE sip:a SIP/2.0",
                     b"\xff\xfe\x00"):
            self.assertIsNone(parse_sipfrag(body), body)

    def test_invalid_utf8_does_not_raise(self):
        self.assertEqual(parse_sipfrag(b"SIP/2.0 200 \xffOK"), (200, "\ufffdOK"))


class SubscriptionStateTest(unittest.TestCase):
    def test_states(self):
        self.assertEqual(parse_subscription_state("active;expires=60"), ("active", ""))
        self.assertEqual(parse_subscription_state("Terminated;reason=noresource"), ("terminated", "noresource"))
        self.assertEqual(parse_subscription_state('terminated;reason="Timeout"'), ("terminated", "timeout"))

    def test_empty_or_none(self):
        self.assertEqual(parse_subscription_state(None), ("", ""))
        self.assertEqual(parse_subscription_state(""), ("", ""))
        self.assertEqual(parse_subscription_state(";reason=x"), ("", "x"))


class ReferEventTest(unittest.TestCase):
    def test_refer(self):
        for v in ("refer", "Refer", " refer ", "refer;id=93809824"):
            self.assertTrue(is_refer_event(v), v)

    def test_other(self):
        for v in ("talk", "message-summary", "referx", "", None, "presence;id=refer"):
            self.assertFalse(is_refer_event(v), v)


class EndReasonTest(unittest.TestCase):
    def test_transferred_exists(self):
        self.assertEqual(EndReason.TRANSFERRED.value, "TRANSFERRED")

    def test_previous_members_untouched(self):
        for name in ("LOCAL_HANGUP", "REMOTE_HANGUP", "BUSY", "FAILED", "CANCELLED", "TIMEOUT"):
            self.assertIn(name, EndReason.__members__)


if __name__ == "__main__":
    unittest.main()
