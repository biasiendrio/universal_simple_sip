"""domain/websocket.py (RFC 6455): URL, handshake, quadros, parser incremental, Close."""

from __future__ import annotations

import base64
import struct
import unittest

from softphone.domain import websocket as ws
from softphone.domain.websocket import FrameParser, WsFrame, WsHandshakeError, WsProtocolError, WsUrlError

KEY = "dGhlIHNhbXBsZSBub25jZQ=="


def sframe(op, payload=b"", fin=True, mask=False, rsv=0):
    first = (0x80 if fin else 0) | rsv | op
    n = len(payload)
    m = 0x80 if mask else 0
    if n < 126:
        h = struct.pack("!BB", first, m | n)
    elif n < 65536:
        h = struct.pack("!BBH", first, m | 126, n)
    else:
        h = struct.pack("!BBQ", first, m | 127, n)
    return h + (b"\0\0\0\0" if mask else b"") + payload


def resp(code="101 Switching Protocols", *, upgrade="websocket", conn="Upgrade", accept=None, proto="sip"):
    lines = [f"HTTP/1.1 {code}"]
    if upgrade is not None:
        lines.append(f"Upgrade: {upgrade}")
    if conn is not None:
        lines.append(f"Connection: {conn}")
    lines.append(f"Sec-WebSocket-Accept: {accept if accept is not None else ws.compute_accept(KEY)}")
    if proto is not None:
        lines.append(f"Sec-WebSocket-Protocol: {proto}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


class AcceptTest(unittest.TestCase):
    def test_rfc6455_vector(self):
        self.assertEqual(ws.compute_accept("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_guid(self):
        self.assertEqual(ws.WS_GUID, "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")


class UrlTest(unittest.TestCase):
    def test_valid(self):
        u = ws.parse_ws_url("wss://pbx.exemplo.com:8089/ws?x=1")
        self.assertEqual((u.scheme, u.host, u.port, u.target, u.secure), ("wss", "pbx.exemplo.com", 8089, "/ws?x=1", True))
        self.assertEqual(ws.parse_ws_url("ws://h").port, 80)
        self.assertEqual(ws.parse_ws_url("WSS://h").port, 443)
        self.assertEqual(ws.parse_ws_url("ws://h").target, "/")

    def test_display_has_no_path_or_query(self):
        u = ws.parse_ws_url("wss://h:9443/seg/ret?token=SECRET")
        self.assertEqual(u.display, "h:9443")
        self.assertNotIn("SECRET", u.display)

    def test_authority_omits_default_port(self):
        self.assertEqual(ws.parse_ws_url("wss://h/ws").authority, "h")
        self.assertEqual(ws.parse_ws_url("wss://h:8443/ws").authority, "h:8443")

    def test_invalid(self):
        for bad in ("", "   ", "http://h", "ftp://h", "h:8080/ws", "wss://", "wss:///ws", "ws://u:p@h/", "ws://h/#f",
                    "ws://h:0/", "ws://h:70000/", "ws://h:abc/", "ws://h /x", "ws://h/\x01", "ws://h/ç", "ws://" + "a" * 2050):
            with self.subTest(bad=bad):
                with self.assertRaises(WsUrlError):
                    ws.parse_ws_url(bad)

    def test_non_string(self):
        with self.assertRaises(WsUrlError):
            ws.parse_ws_url(None)  # type: ignore[arg-type]

    def test_message_is_ptbr(self):
        with self.assertRaises(WsUrlError) as cm:
            ws.parse_ws_url("http://x")
        self.assertIn("ws:// ou wss://", str(cm.exception))


class HandshakeBuildTest(unittest.TestCase):
    def test_request(self):
        raw = ws.build_handshake(ws.parse_ws_url("wss://pbx.test:8089/ws"), KEY, "USS/1").decode()
        lines = raw.split("\r\n")
        self.assertEqual(lines[0], "GET /ws HTTP/1.1")
        self.assertTrue(raw.endswith("\r\n\r\n"))
        for h in ("Host: pbx.test:8089", "Upgrade: websocket", "Connection: Upgrade", f"Sec-WebSocket-Key: {KEY}",
                  "Sec-WebSocket-Version: 13", "Sec-WebSocket-Protocol: sip", "User-Agent: USS/1"):
            self.assertIn(h, lines)
        self.assertNotIn("origin", raw.lower())

    def test_no_user_agent_header_when_empty(self):
        self.assertNotIn("User-Agent", ws.build_handshake(ws.parse_ws_url("ws://h/"), KEY).decode())


class HandshakeParseTest(unittest.TestCase):
    def ok(self, data):
        ws.parse_handshake_response(data.split(b"\r\n\r\n")[0], KEY)

    def err(self, data):
        with self.assertRaises(WsHandshakeError) as cm:
            self.ok(data)
        return str(cm.exception)

    def test_ok(self):
        self.ok(resp())

    def test_ok_case_insensitive_and_multi_token_connection(self):
        self.ok(resp(upgrade="WebSocket", conn="keep-alive, Upgrade"))

    def test_http_error_has_code(self):
        self.assertIn("403", self.err(b"HTTP/1.1 403 Forbidden\r\n\r\n"))
        self.assertIn("HTTP 404 Not Found", self.err(b"HTTP/1.1 404 Not Found\r\n\r\n"))

    def test_not_http(self):
        self.assertIn("não respondeu", self.err(b"SIP/2.0 200 OK\r\n\r\n"))
        self.err(b"lixo\r\n\r\n")
        self.err(b"HTTP/1.1 abc\r\n\r\n")

    def test_missing_upgrade(self):
        self.err(resp(upgrade=None))
        self.err(resp(conn=None))
        self.err(resp(upgrade="h2c"))

    def test_bad_accept(self):
        self.assertIn("chave", self.err(resp(accept="AAAA")))

    def test_subprotocol(self):
        self.assertIn("sip", self.err(resp(proto=None)))
        self.err(resp(proto="outro"))
        self.err(resp(proto="sip, stomp"))

    def test_header_too_large(self):
        with self.assertRaises(WsHandshakeError):
            ws.parse_handshake_response(b"HTTP/1.1 101 X\r\nA: " + b"a" * 17000, KEY)

    def test_find_header_end(self):
        self.assertEqual(ws.find_header_end(b"abc"), -1)
        self.assertEqual(ws.find_header_end(b"a\r\n\r\nresto"), 5)
        with self.assertRaises(WsHandshakeError):
            ws.find_header_end(b"a" * 17000)


class EncodeFrameTest(unittest.TestCase):
    MK = b"\x01\x02\x03\x04"

    def test_small_masked(self):
        f = ws.encode_frame(ws.OP_TEXT, b"abc", self.MK)
        self.assertEqual(f[0], 0x81)
        self.assertEqual(f[1], 0x80 | 3)
        self.assertEqual(f[2:6], self.MK)
        self.assertEqual(bytes(b ^ self.MK[i % 4] for i, b in enumerate(f[6:])), b"abc")

    def test_rfc_masked_hello(self):  # RFC 6455 §5.7
        f = ws.encode_frame(ws.OP_TEXT, b"Hello", bytes.fromhex("37fa213d"))
        self.assertEqual(f, bytes.fromhex("818537fa213d7f9f4d5158"))

    def test_length_encodings(self):
        for n, hdr in ((125, 2), (126, 4), (65535, 4), (65536, 10)):
            f = ws.encode_frame(ws.OP_BINARY, b"x" * n, self.MK)
            self.assertEqual(len(f), hdr + 4 + n, n)
        f = ws.encode_frame(ws.OP_TEXT, b"x" * 300, self.MK)
        self.assertEqual(f[1] & 0x7F, 126)
        self.assertEqual(struct.unpack("!H", f[2:4])[0], 300)

    def test_empty_payload(self):
        self.assertEqual(ws.encode_frame(ws.OP_PING, b"", self.MK), bytes([0x89, 0x80]) + self.MK)

    def test_always_masked_bit(self):
        for op in (ws.OP_TEXT, ws.OP_PONG, ws.OP_CLOSE):
            self.assertTrue(ws.encode_frame(op, b"", self.MK)[1] & 0x80)

    def test_rejects(self):
        with self.assertRaises(ValueError):
            ws.encode_frame(ws.OP_TEXT, b"x", b"123")
        with self.assertRaises(ValueError):
            ws.encode_frame(ws.OP_PING, b"x" * 126, self.MK)
        with self.assertRaises(ValueError):
            ws.encode_frame(ws.OP_PING, b"x", self.MK, fin=False)
        with self.assertRaises(ValueError):
            ws.encode_frame(0x10, b"", self.MK)


class ParserTest(unittest.TestCase):
    def test_single_text(self):
        self.assertEqual(FrameParser().feed(sframe(1, b"oi")), [WsFrame(1, b"oi")])

    def test_incremental_byte_by_byte(self):
        p, out = FrameParser(), []
        for b in sframe(1, b"x" * 300) + sframe(2, b"\x00\x01"):
            out += p.feed(bytes([b]))
        self.assertEqual(out, [WsFrame(1, b"x" * 300), WsFrame(2, b"\x00\x01")])

    def test_two_frames_one_chunk(self):
        self.assertEqual(len(FrameParser().feed(sframe(1, b"a") + sframe(1, b"b"))), 2)

    def test_64bit_length(self):
        p = FrameParser(max_message=70000)
        self.assertEqual(len(p.feed(sframe(2, b"z" * 66000))[0].payload), 66000)

    def test_fragmentation_with_interleaved_ping(self):
        out = FrameParser().feed(sframe(1, b"ab", fin=False) + sframe(9, b"p") + sframe(0, b"cd", fin=False) + sframe(0, b"ef"))
        self.assertEqual(out, [WsFrame(9, b"p"), WsFrame(1, b"abcdef")])

    def test_masked_server_frame_rejected(self):
        with self.assertRaises(WsProtocolError) as cm:
            FrameParser().feed(sframe(1, b"x", mask=True))
        self.assertEqual(cm.exception.code, 1002)

    def test_rsv_rejected(self):
        for rsv in (0x40, 0x20, 0x10):
            with self.assertRaises(WsProtocolError):
                FrameParser().feed(sframe(1, b"x", rsv=rsv))

    def test_bad_opcode(self):
        for op in (3, 4, 7, 0xB, 0xF):
            with self.assertRaises(WsProtocolError):
                FrameParser().feed(sframe(op, b""))

    def test_control_rules(self):
        with self.assertRaises(WsProtocolError):
            FrameParser().feed(sframe(9, b"x", fin=False))
        with self.assertRaises(WsProtocolError):
            FrameParser().feed(sframe(9, b"x" * 126))

    def test_continuation_without_start(self):
        with self.assertRaises(WsProtocolError):
            FrameParser().feed(sframe(0, b"x"))

    def test_new_message_inside_fragmented(self):
        p = FrameParser()
        p.feed(sframe(1, b"a", fin=False))
        with self.assertRaises(WsProtocolError):
            p.feed(sframe(1, b"b"))

    def test_size_limit(self):
        with self.assertRaises(WsProtocolError) as cm:
            FrameParser().feed(sframe(2, b"x" * 65536))
        self.assertEqual(cm.exception.code, 1009)
        FrameParser().feed(sframe(2, b"x" * 65535))
        p = FrameParser()
        p.feed(sframe(2, b"x" * 40000, fin=False))
        with self.assertRaises(WsProtocolError) as cm:
            p.feed(sframe(0, b"x" * 40000))
        self.assertEqual(cm.exception.code, 1009)

    def test_huge_declared_length_rejected_before_buffering(self):
        with self.assertRaises(WsProtocolError):
            FrameParser().feed(bytes([0x82, 127]) + struct.pack("!Q", 1 << 40))

    def test_utf8_strict(self):
        with self.assertRaises(WsProtocolError) as cm:
            FrameParser().feed(sframe(1, b"\xff\xfe"))
        self.assertEqual(cm.exception.code, 1007)
        with self.assertRaises(WsProtocolError):  # UTF-8 quebrado só aparece depois de remontar
            p = FrameParser()
            p.feed(sframe(1, b"\xc3", fin=False))
            p.feed(sframe(0, b"("))
        FrameParser().feed(sframe(1, "ação".encode()))
        FrameParser().feed(sframe(2, b"\xff\xfe"))  # binário não é validado

    def test_split_multibyte_across_fragments_ok(self):
        out = FrameParser().feed(sframe(1, "é".encode()[:1], fin=False) + sframe(0, "é".encode()[1:]))
        self.assertEqual(out[0].payload.decode(), "é")


class CloseTest(unittest.TestCase):
    def test_roundtrip(self):
        self.assertEqual(ws.parse_close(ws.encode_close(1001, "saindo")), (1001, "saindo"))
        self.assertEqual(ws.parse_close(ws.encode_close()), (1000, ""))

    def test_empty_is_1005(self):
        self.assertEqual(ws.parse_close(b""), (1005, ""))

    def test_invalid(self):
        for bad in (b"\x03", struct.pack("!H", 999), struct.pack("!H", 1005), struct.pack("!H", 1006),
                    struct.pack("!H", 2000), struct.pack("!H", 5000), struct.pack("!H", 1000) + b"\xff"):
            with self.subTest(bad=bad):
                with self.assertRaises(WsProtocolError):
                    ws.parse_close(bad)

    def test_reason_truncated_to_fit_control_limit(self):
        p = ws.encode_close(1000, "é" * 200)
        self.assertLessEqual(len(p), 125)
        ws.parse_close(p)  # continua UTF-8 válido

    def test_close_fits_in_frame(self):
        ws.encode_frame(ws.OP_CLOSE, ws.encode_close(1000, "x" * 500), b"abcd")


if __name__ == "__main__":
    unittest.main()
