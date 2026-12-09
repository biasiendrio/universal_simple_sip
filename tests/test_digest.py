"""HTTP Digest MD5 (RFC 2617 / RFC 2069) (spec v2, §11.3)."""

from __future__ import annotations

import unittest

from softphone.domain import digest
from softphone.domain.digest import (
    Challenge,
    DigestError,
    UnsupportedAlgorithm,
    build_authorization,
    compute_response,
    parse_auth_params,
    parse_challenge,
)
from tests.helpers import independent_digest

NONCE = "dcd98b7102dd2f0e8b11d0f600bfb0c093"


class RfcVectorsTest(unittest.TestCase):
    def test_rfc2617_section_3_5(self):
        r = compute_response(username="Mufasa", realm="testrealm@host.com", password="Circle Of Life", method="GET",
                             uri="/dir/index.html", nonce=NONCE, qop="auth", nc="00000001", cnonce="0a4f113b")
        self.assertEqual(r, "6629fae49393a05397450978507c4ef1")

    def test_rfc2069_section_2_4(self):
        r = compute_response(username="Mufasa", realm="testrealm@host.com", password="CircleOfLife", method="GET",
                             uri="/dir/index.html", nonce=NONCE)
        self.assertEqual(r, "1949323746fe6a43ef61f9606e7febea")

    def test_independent_calculation_matches(self):
        for method, uri in (("REGISTER", "sip:pbx.local"), ("INVITE", "sip:100@pbx.local"), ("BYE", "sip:x@y")):
            a = compute_response(username="1001", realm="asterisk", password="pw", method=method, uri=uri, nonce="n1",
                                 qop="auth", nc="00000002", cnonce="cn")
            b = independent_digest("1001", "asterisk", "pw", method, uri, "n1", "00000002", "cn", "auth")
            self.assertEqual(a, b)
        self.assertEqual(compute_response(username="u", realm="r", password="p", method="REGISTER", uri="sip:d", nonce="n"),
                         independent_digest("u", "r", "p", "REGISTER", "sip:d", "n", qop=None))

    def test_md5_sess(self):
        import hashlib

        md5 = lambda s: hashlib.md5(s.encode()).hexdigest()  # noqa: E731
        ha1 = md5(md5("u:r:p") + ":nn:cc")
        ha2 = md5("INVITE:sip:x")
        want = md5(f"{ha1}:nn:00000001:cc:auth:{ha2}")
        self.assertEqual(compute_response(username="u", realm="r", password="p", method="INVITE", uri="sip:x", nonce="nn",
                                          qop="auth", nc="00000001", cnonce="cc", algorithm="MD5-sess"), want)

    def test_unsupported_algorithms(self):
        with self.assertRaises(UnsupportedAlgorithm) as cm:
            compute_response(username="u", realm="r", password="p", method="M", uri="u", nonce="n", algorithm="SHA-256")
        self.assertEqual(cm.exception.algorithm, "SHA-256")
        self.assertIn("SHA-256", str(cm.exception))
        with self.assertRaises(UnsupportedAlgorithm):
            compute_response(username="u", realm="r", password="p", method="M", uri="u", nonce="n", qop="auth-int", cnonce="c")


class ParseChallengeTest(unittest.TestCase):
    def test_typical(self):
        ch = parse_challenge('Digest realm="asterisk", nonce="abc123", algorithm=MD5, qop="auth", opaque="op", stale=true')
        self.assertEqual((ch.realm, ch.nonce, ch.algorithm, ch.qop, ch.opaque, ch.stale), ("asterisk", "abc123", "MD5", ("auth",), "op", True))

    def test_minimal_defaults(self):
        ch = parse_challenge('Digest realm="r", nonce="n"')
        self.assertEqual((ch.algorithm, ch.qop, ch.stale, ch.opaque), ("MD5", (), False, None))

    def test_qop_list_and_case(self):
        ch = parse_challenge('digest realm="r", nonce="n", qop="auth,auth-int"')
        self.assertEqual(ch.qop, ("auth", "auth-int"))

    def test_unquoted_values_and_extra_spaces(self):
        ch = parse_challenge('Digest   realm = "r" ,  nonce="n",algorithm=md5')
        self.assertEqual((ch.realm, ch.algorithm), ("r", "md5"))

    def test_comma_inside_quotes(self):
        ch = parse_challenge('Digest realm="a, b", nonce="n"')
        self.assertEqual(ch.realm, "a, b")

    def test_escaped_quote(self):
        self.assertEqual(parse_auth_params(r'Digest realm="a\"b", nonce="n"')["realm"], 'a"b')

    def test_errors(self):
        for bad in ("Basic realm=x", "Digest nonce=\"n\"", "Digest realm=\"r\"", "", "Bearer abc"):
            with self.assertRaises(DigestError, msg=bad):
                parse_challenge(bad)

    def test_params_keys_lowercase(self):
        self.assertEqual(parse_auth_params('Digest Realm="r", NONCE="n"'), {"realm": "r", "nonce": "n"})


class BuildAuthorizationTest(unittest.TestCase):
    CH = Challenge(realm="asterisk", nonce="N0", opaque="OP", algorithm="MD5", qop=("auth",))

    def test_header_has_all_fields_and_valid_response(self):
        h = build_authorization(self.CH, username="1001", password="secret", method="REGISTER", uri="sip:pbx", nc=1, cnonce="cn1")
        p = parse_auth_params(h)
        self.assertTrue(h.startswith("Digest "))
        self.assertEqual((p["username"], p["realm"], p["nonce"], p["uri"], p["qop"], p["nc"], p["cnonce"], p["opaque"], p["algorithm"]),
                         ("1001", "asterisk", "N0", "sip:pbx", "auth", "00000001", "cn1", "OP", "MD5"))
        self.assertEqual(p["response"], independent_digest("1001", "asterisk", "secret", "REGISTER", "sip:pbx", "N0", "00000001", "cn1", "auth"))

    def test_nc_is_hex_8_digits(self):
        h = build_authorization(self.CH, username="u", password="p", method="M", uri="u", nc=255, cnonce="c")
        self.assertEqual(parse_auth_params(h)["nc"], "000000ff")

    def test_without_qop_rfc2069_style(self):
        ch = Challenge(realm="r", nonce="n")
        h = build_authorization(ch, username="u", password="p", method="REGISTER", uri="sip:d")
        p = parse_auth_params(h)
        self.assertNotIn("qop", p)
        self.assertNotIn("cnonce", p)
        self.assertEqual(p["response"], independent_digest("u", "r", "p", "REGISTER", "sip:d", "n", qop=None))

    def test_random_cnonce_when_absent(self):
        a = parse_auth_params(build_authorization(self.CH, username="u", password="p", method="M", uri="u"))["cnonce"]
        b = parse_auth_params(build_authorization(self.CH, username="u", password="p", method="M", uri="u"))["cnonce"]
        self.assertNotEqual(a, b)
        self.assertGreaterEqual(len(a), 8)

    def test_sha256_rejected(self):
        with self.assertRaises(UnsupportedAlgorithm):
            build_authorization(Challenge(realm="r", nonce="n", algorithm="SHA-256", qop=("auth",)), username="u", password="p", method="M", uri="u")

    def test_only_auth_int_rejected(self):
        with self.assertRaises(UnsupportedAlgorithm):
            build_authorization(Challenge(realm="r", nonce="n", qop=("auth-int",)), username="u", password="p", method="M", uri="u")

    def test_header_does_not_contain_password(self):
        h = build_authorization(self.CH, username="u", password="TopSecretPw", method="M", uri="u")
        self.assertNotIn("TopSecretPw", h)

    def test_new_cnonce(self):
        self.assertEqual(len({digest.new_cnonce() for _ in range(50)}), 50)


if __name__ == "__main__":
    unittest.main()
