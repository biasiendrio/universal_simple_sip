"""Mascaramento de segredos no SIP trace (spec v2, §7.3 e §11.3)."""

from __future__ import annotations

import unittest

from softphone.domain.sip_mask import FULL_MASK, mask_sip_message

RESP = "0123456789abcdef0123456789abcdef"
CN = "cafebabe12345678"


def reg(authline: str, name: str = "Authorization") -> str:
    return ("REGISTER sip:pbx.local SIP/2.0\r\nVia: SIP/2.0/UDP 1.2.3.4:5060;rport;branch=z9hG4bK1\r\n"
            f"Call-ID: c1\r\nCSeq: 2 REGISTER\r\n{name}: {authline}\r\nContent-Length: 0\r\n\r\n")


STD = (f'Digest username="1001", realm="asterisk", nonce="n0nc3", uri="sip:pbx.local", algorithm=MD5, qop=auth, '
       f'nc=00000001, cnonce="{CN}", response="{RESP}", opaque="OPQ"')


class MaskAuthTest(unittest.TestCase):
    def test_masks_response_and_cnonce_keeps_rest(self):
        out = mask_sip_message(reg(STD))
        self.assertNotIn(RESP, out)
        self.assertNotIn(CN, out)
        self.assertIn('response="***"', out)
        self.assertIn('cnonce="***"', out)
        for keep in ('username="1001"', 'realm="asterisk"', 'nonce="n0nc3"', 'uri="sip:pbx.local"', "algorithm=MD5",
                     "qop=auth", "nc=00000001", 'opaque="OPQ"'):
            self.assertIn(keep, out)
        self.assertIn("Authorization: Digest ", out)

    def test_proxy_authorization(self):
        out = mask_sip_message(reg(STD, "Proxy-Authorization"))
        self.assertIn("Proxy-Authorization: Digest", out)
        self.assertNotIn(RESP, out)
        self.assertNotIn(CN, out)

    def test_header_name_case_variants(self):
        for name in ("authorization", "AUTHORIZATION", "pRoXy-AuThOrIzAtIoN"):
            out = mask_sip_message(reg(STD, name))
            self.assertNotIn(RESP, out, name)
            self.assertNotIn(CN, out, name)

    def test_param_name_case_variants(self):
        out = mask_sip_message(reg(f'Digest Username="u", RESPONSE="{RESP}", CNonce="{CN}"'))
        self.assertNotIn(RESP, out)
        self.assertNotIn(CN, out)

    def test_unquoted_values(self):
        out = mask_sip_message(reg(f"Digest username=1001, realm=asterisk, response={RESP}, cnonce={CN}, qop=auth"))
        self.assertNotIn(RESP, out)
        self.assertNotIn(CN, out)
        self.assertIn("response=***", out)
        self.assertIn("username=1001", out)

    def test_comma_inside_quotes(self):
        out = mask_sip_message(reg(f'Digest realm="a, b", response="{RESP}", username="x,y"'))
        self.assertIn('realm="a, b"', out)
        self.assertIn('username="x,y"', out)
        self.assertNotIn(RESP, out)

    def test_whitespace_variants(self):
        out = mask_sip_message(reg(f'Digest  username = "u" ,response   =   "{RESP}"  ,  cnonce="{CN}"'))
        self.assertNotIn(RESP, out)
        self.assertNotIn(CN, out)

    def test_escaped_quote_in_value(self):
        out = mask_sip_message(reg(f'Digest username="a\\"b", response="{RESP}"'))
        self.assertNotIn(RESP, out)
        self.assertIn('username="a\\"b"', out)

    def test_folded_header(self):
        raw = ("REGISTER sip:p SIP/2.0\r\nCall-ID: c\r\nCSeq: 1 REGISTER\r\nAuthorization: Digest username=\"u\",\r\n"
               f'  realm="r", response="{RESP}",\r\n\tcnonce="{CN}"\r\nContent-Length: 0\r\n\r\n')
        out = mask_sip_message(raw)
        self.assertNotIn(RESP, out)
        self.assertNotIn(CN, out)
        self.assertIn("Content-Length: 0", out)

    def test_bytes_input(self):
        self.assertNotIn(RESP, mask_sip_message(reg(STD).encode()))

    def test_authentication_info_rspauth(self):
        raw = f'SIP/2.0 200 OK\r\nCall-ID: c\r\nCSeq: 1 REGISTER\r\nAuthentication-Info: nextnonce="nn", qop=auth, rspauth="{RESP}", cnonce="{CN}", nc=00000001\r\n\r\n'
        out = mask_sip_message(raw)
        self.assertNotIn(RESP, out)
        self.assertIn('rspauth="***"', out)
        self.assertIn('nextnonce="nn"', out)
        self.assertIn(CN, out)  # cnonce de Authentication-Info não é segredo aqui (só rspauth)

    def test_challenges_untouched(self):
        for name in ("WWW-Authenticate", "Proxy-Authenticate"):
            raw = f'SIP/2.0 401 Unauthorized\r\nCall-ID: c\r\nCSeq: 1 REGISTER\r\n{name}: Digest realm="asterisk", nonce="abc", opaque="o", algorithm=MD5, qop="auth"\r\n\r\n'
            self.assertEqual(mask_sip_message(raw), raw)

    def test_malformed_fully_masked(self):
        for bad in ('Digest username="u", response="abc', "Digest garbage-without-equals", "Digest =novalue",
                    'Digest username="u" response="x"', "", "Digest"):
            out = mask_sip_message(reg(bad))
            self.assertIn(FULL_MASK, out, bad)
            self.assertNotIn("response=\"x\"", out)
            self.assertNotIn('abc', out.split("Authorization")[1] if "abc" in bad else "")

    def test_malformed_never_leaks_value(self):
        out = mask_sip_message(reg(f'Digest username="u", response="{RESP}'))  # aspas sem fechar
        self.assertNotIn(RESP, out)

    def test_message_without_auth_unchanged(self):
        raw = reg(STD).replace("Authorization", "X-Other")
        self.assertEqual(mask_sip_message(raw), raw)
        plain = "OPTIONS sip:a SIP/2.0\r\nCall-ID: c\r\nCSeq: 1 OPTIONS\r\n\r\n"
        self.assertEqual(mask_sip_message(plain), plain)

    def test_full_message_with_sdp_body(self):
        sdp = "v=0\r\no=- 1 1 IN IP4 1.1.1.1\r\ns=-\r\nc=IN IP4 1.1.1.1\r\nt=0 0\r\nm=audio 4000 RTP/AVP 0\r\n"
        raw = (f"INVITE sip:100@pbx SIP/2.0\r\nVia: SIP/2.0/UDP 1.1.1.1;branch=z9hG4bK2\r\nCall-ID: c\r\nCSeq: 1 INVITE\r\n"
               f'Authorization: Digest username="1001", response="{RESP}", cnonce="{CN}"\r\nContent-Type: application/sdp\r\n'
               f"Content-Length: {len(sdp)}\r\n\r\n{sdp}")
        out = mask_sip_message(raw)
        self.assertTrue(out.endswith(sdp))
        self.assertNotIn(RESP, out)
        self.assertEqual(out.count("\r\n"), raw.count("\r\n"))

    def test_body_text_that_looks_like_header_is_not_masked(self):
        raw = ("MESSAGE sip:a SIP/2.0\r\nCall-ID: c\r\nCSeq: 1 MESSAGE\r\nContent-Length: 40\r\n\r\n"
               'Authorization: Digest response="abc"\r\n')
        self.assertEqual(mask_sip_message(raw), raw)

    def test_line_endings_preserved_lf(self):
        raw = reg(STD).replace("\r\n", "\n")
        out = mask_sip_message(raw)
        self.assertNotIn("\r", out)
        self.assertNotIn(RESP, out)

    def test_idempotent(self):
        once = mask_sip_message(reg(STD))
        self.assertEqual(mask_sip_message(once), once)

    def test_secret_words_in_other_headers_not_touched(self):
        raw = 'OPTIONS sip:a SIP/2.0\r\nCall-ID: c\r\nCSeq: 1 OPTIONS\r\nSubject: response="keep"\r\n\r\n'
        self.assertEqual(mask_sip_message(raw), raw)


if __name__ == "__main__":
    unittest.main()
