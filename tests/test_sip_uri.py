"""URIs SIP e name-addr (RFC 3261 §19, §25) (spec v2, §11.3)."""

from __future__ import annotations

import unittest

from softphone.domain.sip_uri import (
    NameAddr,
    SipUri,
    SipUriError,
    format_uri,
    parse_name_addr,
    parse_name_addr_list,
    parse_uri,
    split_top_level,
    user_part_for_dial,
)


class ParseUriTest(unittest.TestCase):
    def test_basic(self):
        u = parse_uri("sip:alice@example.com")
        self.assertEqual((u.scheme, u.user, u.host, u.port), ("sip", "alice", "example.com", None))
        self.assertEqual(str(u), "sip:alice@example.com")

    def test_port_params_headers(self):
        u = parse_uri("sip:alice@10.0.0.1:5070;transport=udp;lr;ttl=3?subject=hi")
        self.assertEqual(u.port, 5070)
        self.assertEqual(u.param("transport"), "udp")
        self.assertEqual(u.param("lr"), "")
        self.assertTrue(u.has_param("LR"))
        self.assertIsNone(u.param("nope"))
        self.assertEqual(u.headers, "subject=hi")
        self.assertEqual(str(u), "sip:alice@10.0.0.1:5070;transport=udp;lr;ttl=3?subject=hi")

    def test_no_user(self):
        u = parse_uri("sip:pbx.local")
        self.assertEqual((u.user, u.host), ("", "pbx.local"))
        self.assertEqual(u.aor, "pbx.local")

    def test_password_in_userinfo_dropped(self):
        self.assertEqual(parse_uri("sip:bob:secret@host").user, "bob")

    def test_percent_decoding_and_encoding(self):
        u = parse_uri("sip:a%20b@host")
        self.assertEqual(u.user, "a b")
        self.assertIn("a%20b", format_uri(u))

    def test_ipv6(self):
        u = parse_uri("sip:bob@[2001:db8::1]:5060")
        self.assertEqual((u.host, u.port), ("2001:db8::1", 5060))
        self.assertEqual(u.hostport, "[2001:db8::1]:5060")

    def test_scheme_lowercased(self):
        self.assertEqual(parse_uri("SIP:a@h").scheme, "sip")
        self.assertEqual(parse_uri("sips:a@h").scheme, "sips")

    def test_errors(self):
        for bad in ("alice@host", "sip:", "sip:@", "sip:a@h:abc", "sip:a@[::1"):
            with self.assertRaises(SipUriError, msg=bad):
                parse_uri(bad)

    def test_aor(self):
        self.assertEqual(parse_uri("sip:1001@pbx:5061;x=1").aor, "1001@pbx")

    def test_roundtrip_many(self):
        for t in ("sip:a@h", "sip:a@h:5080", "sip:a@h;lr", "sip:h", "sip:+5511999@gw.example.com;user=phone"):
            self.assertEqual(str(parse_uri(t)), t)


class NameAddrTest(unittest.TestCase):
    def test_quoted_display_with_angle(self):
        n = parse_name_addr('"Ana Silva" <sip:ana@x.com>;tag=abc')
        self.assertEqual(n.display_name, "Ana Silva")
        self.assertEqual(n.tag, "abc")
        self.assertEqual(n.uri.user, "ana")

    def test_token_display(self):
        n = parse_name_addr("Bob <sip:bob@x.com>")
        self.assertEqual(n.display_name, "Bob")

    def test_addr_spec_params_belong_to_header(self):
        n = parse_name_addr("sip:bob@x.com;tag=zz")
        self.assertEqual(n.tag, "zz")
        self.assertEqual(n.uri.params, ())

    def test_uri_params_stay_in_uri(self):
        n = parse_name_addr("<sip:bob@x.com;transport=udp>;tag=1")
        self.assertEqual(n.uri.param("transport"), "udp")
        self.assertEqual(n.tag, "1")

    def test_display_with_special_chars(self):
        n = parse_name_addr(r'"Joe \"The\" <x>" <sip:j@h>')
        self.assertEqual(n.display_name, 'Joe "The" <x>')
        self.assertEqual(n.uri.user, "j")

    def test_comma_inside_quotes_in_list(self):
        lst = parse_name_addr_list('"Doe, John" <sip:j@a>, <sip:k@b>;q=0.5')
        self.assertEqual([x.uri.user for x in lst], ["j", "k"])
        self.assertEqual(lst[0].display_name, "Doe, John")

    def test_format_roundtrip(self):
        n = NameAddr("Ana Silva", parse_uri("sip:ana@x.com"), (("tag", "t1"),))
        self.assertEqual(parse_name_addr(str(n)), n)
        self.assertEqual(str(NameAddr("", parse_uri("sip:a@h"))), "<sip:a@h>")

    def test_display_requiring_quotes(self):
        s = str(NameAddr('A"B', parse_uri("sip:a@h")))
        self.assertTrue(s.startswith('"A\\"B"'))

    def test_with_param_replaces(self):
        n = NameAddr("", parse_uri("sip:a@h"), (("tag", "1"),)).with_param("tag", "2")
        self.assertEqual(n.tag, "2")
        self.assertEqual(len(n.params), 1)

    def test_param_without_value(self):
        n = parse_name_addr("<sip:a@h>;flag;tag=9")
        self.assertEqual(n.param("flag"), "")
        self.assertEqual(n.tag, "9")

    def test_missing_gt(self):
        with self.assertRaises(SipUriError):
            parse_name_addr("<sip:a@h")


class SplitTest(unittest.TestCase):
    def test_top_level(self):
        self.assertEqual(split_top_level('a, "b,c", <d,e>, f'), ["a", '"b,c"', "<d,e>", "f"])

    def test_empty_and_trailing(self):
        self.assertEqual(split_top_level(""), [])
        self.assertEqual(split_top_level("a,,b,"), ["a", "b"])

    def test_other_separator(self):
        self.assertEqual(split_top_level("a;b;<c;d>", ";"), ["a", "b", "<c;d>"])


class DialTest(unittest.TestCase):
    def test_user_part_for_dial(self):
        self.assertEqual(user_part_for_dial("(11) 9999-8888"), "1199998888")
        self.assertEqual(user_part_for_dial(" 1001 "), "1001")
        self.assertEqual(user_part_for_dial("*97"), "*97")
        self.assertEqual(user_part_for_dial("+55 11 4000-1234"), "+551140001234")
        self.assertEqual(user_part_for_dial("---"), "---")

    def test_frozen(self):
        with self.assertRaises(Exception):
            SipUri().host = "x"  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main()
