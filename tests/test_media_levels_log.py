"""``MediaStream._refresh_levels``: a falha do getter de níveis é registrada uma vez só (sem inundar o log a 50 ticks/s)."""

from __future__ import annotations

import unittest

from softphone.core.events import AudioLevels
from softphone.core.media import MediaStream
from tests import test_media as tm


class _Stub(MediaStream):
    """Só o necessário para chamar ``_refresh_levels`` sem threads nem socket."""

    def __init__(self, fn):  # noqa: D107
        self._levels_fn = fn
        self._lv = AudioLevels()
        self._lv_failed = False


class RefreshLevelsLogTest(unittest.TestCase):
    def test_many_failing_ticks_log_exception_once_and_keep_last_levels(self):
        calls = {"n": 0}

        def bad():
            calls["n"] += 1
            raise RuntimeError("boom")

        s = _Stub(bad)
        last = s._lv
        with self.assertLogs("softphone.media", level="ERROR") as cm:
            for _ in range(25):
                s._refresh_levels()  # não propaga
        self.assertEqual(len(cm.records), 1)
        self.assertIsNotNone(cm.records[0].exc_info)
        self.assertEqual(calls["n"], 25, "continua tentando ler a cada tick")
        self.assertIs(s._lv, last)

    def test_logs_again_after_success_then_new_failure(self):
        state = {"mode": "bad", "n": 0}
        good = AudioLevels(50, 60, False, True)

        def fn():
            state["n"] += 1
            if state["mode"] == "bad":
                raise RuntimeError("boom")
            return good

        s = _Stub(fn)
        with self.assertLogs("softphone.media", level="ERROR") as cm:
            s._refresh_levels()
            s._refresh_levels()
        self.assertEqual(len(cm.records), 1)
        state["mode"] = "good"
        s._refresh_levels()
        self.assertIs(s._lv, good)
        self.assertFalse(s._lv_failed)
        state["mode"] = "bad"
        with self.assertLogs("softphone.media", level="ERROR") as cm:
            s._refresh_levels()
            s._refresh_levels()
            s._refresh_levels()
        self.assertEqual(len(cm.records), 1)
        self.assertIs(s._lv, good, "mantém os últimos níveis bons")

    def test_no_getter_is_noop_and_never_logs(self):
        s = _Stub(None)
        with self.assertNoLogs("softphone.media", level="DEBUG"):
            s._refresh_levels()
        self.assertFalse(s._lv_failed)


class StreamKeepsRunningTest(tm.MediaCase):
    def test_running_stream_logs_once_and_keeps_sending(self):
        from softphone.core.media import MODE_ATTACHED
        from tests.helpers import wait_until

        calls = {"n": 0}

        def bad():
            calls["n"] += 1
            raise RuntimeError("boom")

        sock = self.alloc.acquire()
        with self.assertLogs("softphone.media", level="ERROR") as cm:
            ms = MediaStream(sock, tm.ConstBackend(tm.const_frame(5000)), "i", "o", on_failure=self.failures.append,
                             on_log=self.logs.append, levels=bad)
            ms.set_remote(tm.LO, self.peer.getsockname()[1], 0, 101)
            ms.set_mode(MODE_ATTACHED)
            ms.start()
            self.streams.append(ms)
            wait_until(lambda: len(self.audio_pkts()) >= 8)
            wait_until(lambda: calls["n"] >= 6)
        self.assertEqual(len(cm.records), 1, f"{calls['n']} ticks, deveria haver 1 log só")
        self.assertEqual(self.failures, [])


if __name__ == "__main__":
    unittest.main()
