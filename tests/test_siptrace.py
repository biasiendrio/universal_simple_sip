"""SipTracer (spec v2, §7 e §11.3): buffer, arquivo rotativo 0600/0700, stream/stderr, máscara, robustez."""

from __future__ import annotations

import contextlib
import io
import os
import stat
import unittest
from pathlib import Path
from unittest import mock

from softphone.core.events import LogLine
from softphone.core.siptrace import BUFFER_LINES, TRACE_FILENAME, SipTracer
from tests.helpers import FakeClock, TmpHomeCase

SECRET_RESPONSE = "0123456789abcdef0123456789abcdef"
SECRET_CNONCE = "cnonce-super-secreto"
SECRET_PASSWORD = "minha-senha-de-teste"

REGISTER = (
    "REGISTER sip:pbx.test SIP/2.0\r\n"
    "Via: SIP/2.0/UDP 10.0.0.1:5060;branch=z9hG4bKabc\r\n"
    "Call-ID: c1\r\nCSeq: 2 REGISTER\r\n"
    f'Authorization: Digest username="1001", realm="pbx", nonce="n0nce", uri="sip:pbx.test", '
    f'response="{SECRET_RESPONSE}", algorithm=MD5, cnonce="{SECRET_CNONCE}", qop=auth, nc=00000001\r\n'
    "Content-Length: 0\r\n\r\n"
)


class TracerCase(TmpHomeCase):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock(1_800_000_000.0)
        self.sunk: list[LogLine] = []
        self.t = SipTracer(self.home, clock=self.clock, sink=self.sunk.append)
        self.addCleanup(self.t.close)

    def file_text(self) -> str:
        return self.t.path.read_text(encoding="utf-8")


class FormatTest(TracerCase):
    def test_send_line_format_and_masking(self):
        self.t.message("SEND", "acc-a", ("10.0.0.1", 5060), ("10.0.0.2", 5060), REGISTER)
        buf = "\n".join(self.t.get_buffer())
        self.assertIn("SEND acct=acc-a 10.0.0.1:5060 -> 10.0.0.2:5060 (", buf)
        self.assertIn(f"({len(REGISTER)} bytes)", buf)
        self.assertIn("2027-01-15T08:00:00.000000Z", buf)
        self.assertTrue(buf.rstrip().endswith("----"))
        self.assertIn("REGISTER sip:pbx.test SIP/2.0", buf)

    def test_recv_direction_swaps_path(self):
        self.t.message("RECV", "acc-a", ("10.0.0.1", 5060), ("10.0.0.2", 5070), b"OPTIONS sip:x SIP/2.0\r\n\r\n")
        self.assertIn("RECV acct=acc-a 10.0.0.2:5070 -> 10.0.0.1:5060", "\n".join(self.t.get_buffer()))

    def test_unknown_addresses_and_no_account(self):
        self.t.message("SEND", "", None, None, "X")
        self.assertIn("SEND ? -> ? (1 bytes)", "\n".join(self.t.get_buffer()))

    def test_event_line(self):
        self.t.event("algo aconteceu", "acc-a", "call-1")
        self.assertTrue(any(" INFO acct=acc-a call=call-1 algo aconteceu" in l for l in self.t.get_buffer()))
        self.t.event("sem contexto")
        self.assertTrue(self.t.get_buffer()[-1].endswith(" INFO sem contexto"))

    def test_bytes_and_str_equivalent(self):
        self.t.message("SEND", "a", None, None, REGISTER.encode())
        self.t.message("SEND", "a", None, None, REGISTER)
        parts = "\n".join(self.t.get_buffer()).split("----")
        self.assertEqual(parts[0].split("\n", 1)[1], parts[1].lstrip("\n").split("\n", 1)[1])

    def test_get_path(self):
        self.assertEqual(self.t.get_path(), self.home / "logs" / TRACE_FILENAME)


class MaskingTest(TracerCase):
    def setUp(self):
        super().setUp()
        self.t.set_stream(True)  # o arquivo só é gravado com o trace ligado

    def everywhere(self) -> dict[str, str]:
        err = io.StringIO()
        self.t.set_stderr(True)
        self.t.set_stream(True)
        extra = self.home / "extra.log"
        self.t.set_extra_file(extra)
        with contextlib.redirect_stderr(err):
            self.t.message("SEND", "acc-a", ("1.1.1.1", 1), ("2.2.2.2", 2), REGISTER)
        return {
            "buffer": "\n".join(self.t.get_buffer()),
            "file": self.file_text(),
            "extra": extra.read_text(),
            "stderr": err.getvalue(),
            "stream": "\n".join(l.text for l in self.sunk),
        }

    def test_response_and_cnonce_never_leak_in_any_sink(self):
        for name, text in self.everywhere().items():
            with self.subTest(sink=name):
                self.assertNotIn(SECRET_RESPONSE, text)
                self.assertNotIn(SECRET_CNONCE, text)
                self.assertIn("Authorization", text)
                self.assertIn('username="1001"', text)
                self.assertIn('nonce="n0nce"', text)
                self.assertIn("response=", text)

    def test_proxy_authorization_and_rspauth_masked(self):
        raw = ("SIP/2.0 200 OK\r\nProxy-Authorization: Digest username=\"u\", response=\"deadbeef0000\", cnonce=\"zz\"\r\n"
               "Authentication-Info: nextnonce=\"n2\", rspauth=\"cafebabe1111\"\r\n\r\n")
        self.t.message("RECV", "a", None, None, raw)
        text = "\n".join(self.t.get_buffer()) + self.file_text()
        for secret in ("deadbeef0000", "cafebabe1111", 'cnonce="zz"'):
            self.assertNotIn(secret, text)
        self.assertIn("nextnonce", text)

    def test_malformed_auth_header_fully_masked(self):
        self.t.message("SEND", "a", None, None, 'REGISTER sip:x SIP/2.0\r\nAuthorization: Digest response="abc\r\n\r\n')
        self.assertNotIn("abc", "\n".join(self.t.get_buffer()).replace("abc\r", "X"))
        self.assertIn("mascarado", "\n".join(self.t.get_buffer()))

    def test_password_never_written_even_if_in_event_text_is_up_to_caller(self):
        # o tracer só recebe mensagens SIP: a senha nunca faz parte delas (a senha entra só no cálculo do digest)
        self.t.message("SEND", "a", None, None, REGISTER)
        self.assertNotIn(SECRET_PASSWORD, self.file_text())

    def test_masking_is_idempotent_on_already_masked(self):
        self.t.message("SEND", "a", None, None, REGISTER)
        masked = "\n".join(self.t.get_buffer()).split("\n", 1)[1].rsplit("\n----", 1)[0]
        self.t.message("SEND", "a", None, None, masked)
        self.assertNotIn(SECRET_RESPONSE, "\n".join(self.t.get_buffer()))


class BufferTest(TracerCase):
    def test_buffer_circular_500_lines(self):
        for i in range(700):
            self.t.event(f"linha {i}")
        buf = self.t.get_buffer()
        self.assertEqual(len(buf), BUFFER_LINES)
        self.assertTrue(buf[-1].endswith("linha 699"))
        self.assertTrue(buf[0].endswith("linha 200"))

    def test_multiline_messages_count_per_line(self):
        self.t.message("SEND", "a", None, None, REGISTER)
        self.assertGreaterEqual(len(self.t.get_buffer()), 8)

    def test_get_buffer_is_a_copy(self):
        self.t.event("x")
        self.t.get_buffer().clear()
        self.assertEqual(len(self.t.get_buffer()), 1)

    def test_buffer_always_on_even_without_stream(self):
        self.assertFalse(self.t.streaming)
        self.t.event("x")
        self.assertEqual(len(self.t.get_buffer()), 1)


class FileTest(TracerCase):
    def setUp(self):
        super().setUp()
        self.t.set_stream(True)  # o arquivo só é gravado com o trace ligado

    def test_file_and_dir_permissions(self):
        self.t.event("x")
        self.assertEqual(stat.S_IMODE(self.t.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.t.path.parent.stat().st_mode), 0o700)

    def test_file_mode_fixed_if_preexisting_loose(self):
        self.t.path.parent.mkdir(parents=True)
        self.t.path.write_text("antigo\n")
        os.chmod(self.t.path, 0o644)
        self.t.event("novo")
        self.assertEqual(stat.S_IMODE(self.t.path.stat().st_mode), 0o600)
        self.assertIn("antigo", self.file_text())  # append

    def test_nothing_written_to_disk_when_trace_off(self):
        self.t.set_stream(False)
        self.t.message("SEND", "a", None, None, REGISTER)
        self.t.event("x")
        self.assertFalse(self.t.path.parent.exists())
        self.assertGreater(len(self.t.get_buffer()), 0)  # a janela do trace continua mostrando

    def test_rotation_1mb_scaled_down(self):
        t = SipTracer(self.home / "rot", clock=self.clock, max_bytes=300, backups=3)
        self.addCleanup(t.close)
        t.set_stream(True)
        for i in range(40):
            t.event("x" * 60 + str(i))
        names = sorted(p.name for p in t.path.parent.iterdir())
        self.assertEqual(names, [TRACE_FILENAME, TRACE_FILENAME + ".1", TRACE_FILENAME + ".2", TRACE_FILENAME + ".3"])
        self.assertLessEqual(t.path.stat().st_size, 400)
        newest = t.path.read_text()
        self.assertIn("39", newest)
        self.assertNotIn("INFO x" + "x" * 59 + "0\n", newest)
        for p in t.path.parent.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p.name)

    def test_rotation_drops_beyond_backups(self):
        t = SipTracer(self.home / "rot2", clock=self.clock, max_bytes=200, backups=2)
        self.addCleanup(t.close)
        t.set_stream(True)
        for i in range(60):
            t.event("y" * 80)
        self.assertEqual(len(list(t.path.parent.iterdir())), 3)

    def test_unwritable_logs_dir_never_raises_and_buffer_still_works(self):
        self.home.mkdir(parents=True, exist_ok=True)
        blocker = self.home / "bloq"
        blocker.write_text("arquivo no lugar do diretório home")
        t = SipTracer(blocker, clock=self.clock)
        t.set_stream(True)
        t.event("ok")
        t.message("SEND", "a", None, None, REGISTER)
        self.assertGreater(len(t.get_buffer()), 0)
        t.close()

    def test_file_failure_is_remembered_and_not_retried(self):
        with mock.patch("softphone.config.paths.logs_dir", side_effect=OSError("sem permissão")) as m:
            self.t.event("1")
            self.t.event("2")
        self.assertEqual(m.call_count, 1)
        self.assertEqual(len(self.t.get_buffer()), 2)

    def test_close_is_idempotent_and_reopens(self):
        self.t.event("a")
        self.t.close()
        self.t.close()
        self.t.event("b")
        self.assertIn("b", self.file_text())

    def test_no_raw_message_path(self):
        # nenhuma API pública do tracer grava a mensagem sem máscara
        public = [n for n in dir(SipTracer) if not n.startswith("_")]
        self.assertEqual(sorted(public), sorted(["close", "event", "get_buffer", "get_path", "message", "set_extra_file", "set_stderr", "set_stream", "streaming"]))


class StreamTest(TracerCase):
    def test_stream_off_by_default_then_on(self):
        self.t.event("a", "acc-a")
        self.assertEqual(self.sunk, [])
        self.t.set_stream(True)
        self.t.event("b", "acc-a")
        self.assertEqual(len(self.sunk), 1)
        self.assertEqual((self.sunk[0].account_id, "b" in self.sunk[0].text), ("acc-a", True))
        self.t.set_stream(False)
        self.t.event("c")
        self.assertEqual(len(self.sunk), 1)

    def test_sink_exception_swallowed(self):
        t = SipTracer(self.home / "s", sink=mock.Mock(side_effect=RuntimeError("ui quebrou")))
        self.addCleanup(t.close)
        t.set_stream(True)
        t.event("x")
        t.message("SEND", "a", None, None, REGISTER)

    def test_no_sink_with_stream_on(self):
        t = SipTracer(self.home / "s2")
        self.addCleanup(t.close)
        t.set_stream(True)
        t.event("x")

    def test_stderr_echo(self):
        err = io.StringIO()
        self.t.set_stderr(True)
        with contextlib.redirect_stderr(err):
            self.t.event("para o stderr")
        self.assertIn("para o stderr", err.getvalue())
        self.t.set_stderr(False)
        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            self.t.event("não aparece")
        self.assertEqual(err2.getvalue(), "")

    def test_extra_file_set_replace_and_unset(self):
        self.t.set_stream(True)
        a, b = self.home / "a.log", self.home / "b.log"
        self.t.set_extra_file(a)
        self.t.event("um")
        self.t.set_extra_file(b)
        self.t.event("dois")
        self.t.set_extra_file(None)
        self.t.event("tres")
        self.assertIn("um", a.read_text())
        self.assertNotIn("dois", a.read_text())
        self.assertIn("dois", b.read_text())
        self.assertNotIn("tres", b.read_text())
        self.assertIn("tres", self.file_text())

    def test_extra_file_failure_swallowed(self):
        self.t.set_extra_file(self.home / "naoexiste" / "x" / "\0bad")
        self.t.event("ok")
        self.assertEqual(len(self.t.get_buffer()), 1)


class RobustnessTest(TracerCase):
    def setUp(self):
        super().setUp()
        self.t.set_stream(True)  # o arquivo só é gravado com o trace ligado

    def test_garbage_input_never_raises(self):
        for raw in (b"\xff\xfe\x00binary", "", b"", "Authorization: \r\n", "\x00" * 10, None):
            self.t.message("SEND", "a", None, None, raw)  # type: ignore[arg-type]
        self.t.event(None)  # type: ignore[arg-type]

    def test_thread_safety(self):
        import threading

        def work(n):
            for i in range(50):
                self.t.message("SEND", f"a{n}", None, None, REGISTER)

        ts = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(self.file_text().count("SEND acct="), 200)
        self.assertNotIn(SECRET_RESPONSE, self.file_text())


if __name__ == "__main__":
    unittest.main()
