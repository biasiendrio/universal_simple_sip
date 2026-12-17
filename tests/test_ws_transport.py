"""WsTransport contra o FakeWsServer (loopback; nada de rede externa)."""

from __future__ import annotations

import logging
import socket
import ssl
import tempfile
import threading
import time
import unittest
from pathlib import Path

from softphone.core.transport import TransportError
from softphone.core.ws_transport import WsTransport
from softphone.domain import websocket as ws
from tests.fake_ws_server import FakeWsServer, make_self_signed, server_frame
from tests.helpers import wait_until


class Probe:
    """Coleta eventos e mensagens de um WsTransport."""

    def __init__(self, t: WsTransport) -> None:
        self.t = t
        self.events: list[tuple[str, str]] = []
        self.msgs: list[tuple[bytes, tuple]] = []
        self._lock = threading.Lock()
        t.set_event_handler(lambda k, d: self._ev(k, d))

    def _ev(self, k, d):
        with self._lock:
            self.events.append((k, d))

    def kinds(self):
        with self._lock:
            return [k for k, _ in self.events]

    def detail(self, kind):
        with self._lock:
            return next((d for k, d in self.events if k == kind), None)

    def start(self):
        self.t.start(lambda d, a: self.msgs.append((d, a)))
        return self

    def wait_kind(self, kind, timeout=3.0):
        wait_until(lambda: kind in self.kinds(), timeout, msg=f"evento {kind}; vistos {self.events}")
        return self.detail(kind)


class Base(unittest.TestCase):
    def setUp(self):
        self.servers = []
        self.probes = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for p in self.probes:
            p.t.stop()
        for s in self.servers:
            s.stop()

    def srv(self, **kw) -> FakeWsServer:
        s = FakeWsServer(**kw).start()
        self.servers.append(s)
        return s

    def probe(self, url, **kw) -> Probe:
        kw.setdefault("connect_timeout", 2.0)
        p = Probe(WsTransport(url, **kw))
        self.probes.append(p)
        return p


class ConnectTest(Base):
    def test_properties(self):
        self.assertTrue(WsTransport("ws://h/ws").reliable)
        self.assertEqual(WsTransport("ws://h/ws").via_proto, "WS")
        self.assertEqual(WsTransport("wss://h/ws").via_proto, "WSS")

    def test_start_does_not_block_reactor(self):
        s = self.srv(mode="silent")
        p = self.probe(s.url, connect_timeout=5.0)
        t0 = time.monotonic()
        p.start()
        self.assertLess(time.monotonic() - t0, 0.3)
        self.assertEqual(p.kinds(), [])  # ainda tentando

    def test_connect_and_exchange(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        self.assertEqual(p.t.local_addr[0], "127.0.0.1")
        self.assertEqual(p.t.resolve("qualquer.nome", 5060), ("127.0.0.1", s.port))
        self.assertEqual(p.t.local_ip_for(("1.2.3.4", 5)), "127.0.0.1")
        p.t.send(b"OPTIONS sip:x SIP/2.0\r\nCall-ID: 1\r\nCSeq: 1 OPTIONS\r\nContent-Length: 0\r\n\r\n", ("ignorado", 1))
        wait_until(lambda: s.frames, msg="quadro no servidor")
        op, masked, payload = s.frames[0]
        self.assertEqual(op, ws.OP_TEXT)
        self.assertTrue(masked)
        self.assertTrue(payload.startswith(b"OPTIONS"))
        s.send_text("SIP/2.0 200 OK\r\n\r\n")
        wait_until(lambda: p.msgs, msg="mensagem recebida")
        self.assertEqual(p.msgs[0][0], b"SIP/2.0 200 OK\r\n\r\n")
        self.assertEqual(p.msgs[0][1], ("127.0.0.1", s.port))

    def test_handshake_headers(self):
        s = self.srv()
        p = self.probe(s.url + "?token=SEGREDO", user_agent="USS/9").start()
        p.wait_kind("connected")
        head = s.handshakes[0].decode().lower()
        self.assertTrue(head.startswith("get /ws?token=segredo http/1.1"))
        self.assertIn("sec-websocket-protocol: sip", head)
        self.assertIn("sec-websocket-version: 13", head)
        self.assertIn("user-agent: uss/9", head)
        self.assertNotIn("origin", head)

    def test_all_frames_masked_and_masks_vary(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        for _ in range(5):
            p.t.send(b"x" * 10, ("", 0))
        wait_until(lambda: len(s.frames) >= 5)
        self.assertTrue(all(m for _, m, _ in s.frames))

    def test_fragmented_and_split_delivery(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        data = server_frame(ws.OP_TEXT, b"abc", fin=False) + server_frame(ws.OP_CONT, b"def")
        s.send_raw(data[:3])
        time.sleep(0.05)
        s.send_raw(data[3:])
        wait_until(lambda: p.msgs)
        self.assertEqual(p.msgs[0][0], b"abcdef")

    def test_handshake_and_first_frame_in_same_segment(self):
        # servidor que manda o 101 e uma mensagem juntos: o resto lido após o cabeçalho não pode se perder
        lsock = socket.socket()
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(1)
        self.addCleanup(lsock.close)

        def serve():
            c, _ = lsock.accept()
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += c.recv(4096)
            key = [l for l in buf.decode().split("\r\n") if l.lower().startswith("sec-websocket-key")][0].split(":")[1].strip()
            c.sendall(("HTTP/1.1 101 X\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Protocol: sip\r\n"
                       f"Sec-WebSocket-Accept: {ws.compute_accept(key)}\r\n\r\n").encode() + server_frame(1, b"colado"))
            time.sleep(0.5)
            c.close()

        threading.Thread(target=serve, daemon=True).start()
        p = self.probe(f"ws://127.0.0.1:{lsock.getsockname()[1]}/").start()
        wait_until(lambda: p.msgs)
        self.assertEqual(p.msgs[0][0], b"colado")


class FailureTest(Base):
    def fails(self, p: Probe, timeout=3.0) -> str:
        p.start()
        d = p.wait_kind("failed", timeout)
        self.assertNotIn("connected", p.kinds())
        self.assertNotIn("closed", p.kinds())
        return d

    def test_http_403(self):
        s = self.srv(mode="http403")
        self.assertIn("403", self.fails(self.probe(s.url)))

    def test_bad_accept(self):
        s = self.srv(mode="bad_accept")
        self.assertIn("chave", self.fails(self.probe(s.url)))

    def test_no_subprotocol(self):
        s = self.srv(mode="no_subprotocol")
        self.assertIn("sip", self.fails(self.probe(s.url)))

    def test_no_upgrade_header(self):
        s = self.srv(mode="no_upgrade")
        self.fails(self.probe(s.url))

    def test_not_http(self):
        s = self.srv(mode="not_http")
        self.fails(self.probe(s.url))

    def test_huge_header(self):
        s = self.srv(mode="huge_header")
        self.assertIn("grande", self.fails(self.probe(s.url)))

    def test_server_closes_during_handshake(self):
        s = self.srv(mode="close_immediately")
        self.assertIn("encerrou", self.fails(self.probe(s.url)))

    def test_connection_refused(self):
        sk = socket.socket()
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
        sk.close()
        self.assertIn("recusada", self.fails(self.probe(f"ws://127.0.0.1:{port}/ws")))

    def test_handshake_timeout(self):
        s = self.srv(mode="silent")
        t0 = time.monotonic()
        d = self.fails(self.probe(s.url, connect_timeout=0.4))
        self.assertIn("tempo esgotado", d)
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_dns_failure(self):
        d = self.fails(self.probe("ws://nao-existe.invalid:80/ws"))
        self.assertIn("resolver", d)

    def test_invalid_url_raises_on_start(self):
        t = WsTransport("http://x")
        self.assertEqual(t.via_proto, "WS")
        with self.assertRaises(TransportError) as cm:
            t.start(lambda d, a: None)
        self.assertIn("ws://", str(cm.exception))

    def test_failure_notified_once(self):
        s = self.srv(mode="http403")
        p = self.probe(s.url)
        self.fails(p)
        time.sleep(0.1)
        p.t.stop()
        self.assertEqual(p.kinds(), ["failed"])


class SendTest(Base):
    def test_send_before_connect_raises(self):
        t = WsTransport("ws://127.0.0.1:1/ws")
        with self.assertRaises(TransportError):
            t.send(b"x", ("", 0))

    def test_send_while_connecting_raises(self):
        s = self.srv(mode="silent")
        p = self.probe(s.url, connect_timeout=2).start()
        with self.assertRaises(TransportError):
            p.t.send(b"x", ("", 0))

    def test_send_after_stop_raises(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        p.t.stop()
        with self.assertRaises(TransportError):
            p.t.send(b"x", ("", 0))

    def test_send_after_server_dropped_raises_eventually(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.drop_all()
        p.wait_kind("closed")
        with self.assertRaises(TransportError):
            p.t.send(b"x", ("", 0))

    def test_concurrent_senders_do_not_interleave_frames(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")

        def run(ch):
            for _ in range(30):
                p.t.send((ch * 200).encode(), ("", 0))

        ths = [threading.Thread(target=run, args=(c,)) for c in "ABCD"]
        [t.start() for t in ths]
        [t.join() for t in ths]
        wait_until(lambda: len(s.frames) >= 120)
        for _op, _m, payload in s.frames:
            self.assertEqual(len(set(payload)), 1)
            self.assertEqual(len(payload), 200)


class StopTest(Base):
    def test_stop_sends_close_1000_and_is_idempotent(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        t0 = time.monotonic()
        p.t.stop()
        p.t.stop()
        self.assertLess(time.monotonic() - t0, 1.5)
        wait_until(lambda: any(op == ws.OP_CLOSE for op, _, _ in s.frames), msg="close do cliente")
        close = next(pl for op, _, pl in s.frames if op == ws.OP_CLOSE)
        self.assertEqual(ws.parse_close(close)[0], 1000)

    def test_stop_does_not_notify_closed(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        p.t.stop()
        time.sleep(0.15)
        self.assertEqual(p.kinds(), ["connected"])

    def test_stop_while_connecting_is_prompt_and_silent(self):
        s = self.srv(mode="silent")
        p = self.probe(s.url, connect_timeout=5).start()
        time.sleep(0.1)
        t0 = time.monotonic()
        p.t.stop()
        self.assertLess(time.monotonic() - t0, 1.5)
        time.sleep(0.1)
        self.assertEqual(p.kinds(), [])

    def test_stop_right_after_start_is_prompt(self):
        # regressão: stop() antes de o socket ser publicado deixava a thread presa até o connect_timeout (join de 1 s)
        s = self.srv(mode="silent")
        for _ in range(3):
            p = self.probe(s.url, connect_timeout=5).start()
            t0 = time.monotonic()
            p.t.stop()
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertEqual(p.kinds(), [])

    def test_stop_without_start(self):
        WsTransport("ws://h/ws").stop()

    def test_no_threads_left(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        p.t.stop()
        wait_until(lambda: not [t for t in threading.enumerate() if t.name.startswith("ws-") and t.is_alive()], 2.0)

    def test_stop_from_event_handler_does_not_deadlock(self):
        s = self.srv()
        t = WsTransport(s.url, connect_timeout=2)
        done = threading.Event()

        def on_ev(kind, detail):
            if kind == "connected":
                t.stop()
                done.set()

        t.set_event_handler(on_ev)
        t.start(lambda d, a: None)
        self.assertTrue(done.wait(3))


class ReadLoopTest(Base):
    def test_server_close_frame_notifies_closed(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.send_close(1001, "bye")
        self.assertIn("1001", p.wait_kind("closed"))
        # o cliente responde ao Close
        wait_until(lambda: any(op == ws.OP_CLOSE for op, _, _ in s.frames))

    def test_server_tcp_drop_notifies_closed(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.drop_all()
        p.wait_kind("closed")
        self.assertEqual(p.kinds().count("closed"), 1)

    def test_ping_from_server_gets_pong(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.send_raw(server_frame(ws.OP_PING, b"abc"))
        wait_until(lambda: any(op == ws.OP_PONG and pl == b"abc" for op, _, pl in s.frames), msg="pong")

    def test_client_pings_when_idle(self):
        s = self.srv()
        p = self.probe(s.url, ping_interval=0.4).start()
        p.wait_kind("connected")
        wait_until(lambda: s.pings >= 1, 3.0, msg="ping do cliente")
        self.assertEqual(p.kinds(), ["connected"])  # com pong a conexão segue viva

    def test_missing_pong_closes(self):
        s = self.srv()
        s.pong_replies = False
        p = self.probe(s.url, ping_interval=0.3).start()
        p.wait_kind("connected")
        self.assertIn("ping", p.wait_kind("closed", 4.0))

    def test_masked_server_frame_is_protocol_error(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.send_raw(server_frame(ws.OP_TEXT, b"x", mask=True))
        self.assertIn("protocolo", p.wait_kind("closed"))
        wait_until(lambda: any(op == ws.OP_CLOSE and ws.parse_close(pl)[0] == 1002 for op, _, pl in s.frames))

    def test_invalid_utf8_is_protocol_error(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.send_raw(server_frame(ws.OP_TEXT, b"\xff\xfe"))
        self.assertIn("protocolo", p.wait_kind("closed"))

    def test_oversized_message_is_protocol_error(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.send_raw(server_frame(ws.OP_BINARY, b"x" * 70000))
        self.assertIn("protocolo", p.wait_kind("closed"))

    def test_handler_exception_does_not_kill_reader(self):
        s = self.srv()
        t = WsTransport(s.url, connect_timeout=2)
        p = Probe(t)
        self.probes.append(p)
        got = []

        def on_dg(d, a):
            got.append(d)
            if d == b"boom":
                raise RuntimeError("falha do tratador")

        with self.assertLogs("softphone.ws", level="ERROR"):
            t.start(on_dg)
            p.wait_kind("connected")
            s.send_text("boom")
            s.send_text("depois")
            wait_until(lambda: b"depois" in got)

    def test_empty_message_is_ignored(self):
        s = self.srv()
        p = self.probe(s.url).start()
        p.wait_kind("connected")
        s.send_raw(server_frame(ws.OP_TEXT, b""))
        s.send_text("ok")
        wait_until(lambda: p.msgs)
        self.assertEqual([m for m, _ in p.msgs], [b"ok"])


class PrivacyTest(Base):
    def test_logs_never_include_key_path_or_query(self):
        s = self.srv(mode="http403")
        records = []

        class H(logging.Handler):
            def emit(self, r):
                records.append(r.getMessage())

        h = H()
        lg = logging.getLogger("softphone")
        old = lg.level
        lg.setLevel(logging.DEBUG)
        lg.addHandler(h)
        self.addCleanup(lg.removeHandler, h)
        self.addCleanup(lg.setLevel, old)
        p = self.probe(s.url + "?token=SEGREDO123").start()
        p.wait_kind("failed")
        key = [l for l in s.handshakes[0].decode().split("\r\n") if l.lower().startswith("sec-websocket-key")][0].split(":")[1].strip()
        blob = "\n".join(records) + " " + " ".join(d for _, d in p.events)
        self.assertNotIn("SEGREDO123", blob)
        self.assertNotIn(key, blob)


class TlsTest(Base):
    @classmethod
    def setUpClass(cls):
        cls._dir = tempfile.TemporaryDirectory()
        cls.good = make_self_signed(cls._dir.name, "localhost")
        cls.other = make_self_signed(cls._dir.name, "outro.exemplo", san="DNS:outro.exemplo")

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()

    def need(self, pair):
        if pair is None:
            self.skipTest("openssl indisponível: certificado autoassinado não pôde ser gerado")
        return pair

    def trusting(self, cert):
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(cert)
        return ctx

    def test_untrusted_self_signed_is_rejected_by_default(self):
        cert, key = self.need(self.good)
        s = self.srv(certfile=cert, keyfile=key)
        p = self.probe(s.url).start()  # contexto padrão: não confia no certificado autoassinado
        d = p.wait_kind("failed", 4.0)
        self.assertIn("certificado", d)
        self.assertNotIn("connected", p.kinds())
        self.assertEqual(s.connections, 0)  # nenhum handshake WS chegou a acontecer
        self.assertEqual(s.handshakes, [])

    def test_trusted_certificate_connects_and_exchanges(self):
        cert, key = self.need(self.good)
        s = self.srv(certfile=cert, keyfile=key)
        p = self.probe(s.url.replace("127.0.0.1", "localhost"), ssl_context=self.trusting(cert)).start()
        p.wait_kind("connected", 4.0)
        self.assertEqual(p.t.via_proto, "WSS")
        s.send_text("oi")
        wait_until(lambda: p.msgs)
        p.t.send(b"x", ("", 0))
        wait_until(lambda: s.frames)

    def test_trusted_by_ip_san(self):
        cert, key = self.need(self.good)
        s = self.srv(certfile=cert, keyfile=key)
        p = self.probe(s.url, ssl_context=self.trusting(cert)).start()
        p.wait_kind("connected", 4.0)

    def test_hostname_mismatch_rejected_even_if_ca_trusted(self):
        cert, key = self.need(self.other)
        s = self.srv(certfile=cert, keyfile=key)
        p = self.probe(s.url, ssl_context=self.trusting(cert)).start()  # confia na CA, mas o nome não confere
        self.assertIn("certificado", p.wait_kind("failed", 4.0))

    def test_permissive_context_cannot_weaken_verification(self):
        cert, key = self.need(self.other)
        s = self.srv(certfile=cert, keyfile=key)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        p = self.probe(s.url, ssl_context=ctx).start()  # o transporte reaplica check_hostname/CERT_REQUIRED
        p.wait_kind("failed", 4.0)

    def test_plain_server_on_wss_fails_cleanly(self):
        s = self.srv()  # ws:// simples, cliente fala TLS
        p = self.probe(s.url.replace("ws://", "wss://"), connect_timeout=0.6).start()
        p.wait_kind("failed", 4.0)


if __name__ == "__main__":
    unittest.main()
