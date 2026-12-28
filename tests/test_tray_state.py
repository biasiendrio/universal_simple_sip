"""Estado e texto da bandeja (sem Tk, sem Windows) e escolha da implementação por plataforma."""

from __future__ import annotations

import subprocess
import sys
import unittest
from unittest import mock

from softphone import APP_NAME
from softphone.config.models import Account
from softphone.domain.enums import RegState
from softphone.ui import tray
from softphone.ui.tray import NullTray, TrayState, create_tray, summarize, tooltip_text
from softphone.ui.viewmodel import AccountRow


def row(state=RegState.REGISTERED, enabled=True, username="101", domain="dominio.com"):
    return AccountRow(account=Account(id=f"{username}-{state.value}", username=username, domain=domain, enabled=enabled), state=state)


class SummarizeTest(unittest.TestCase):
    def test_states(self):
        R, G, F, U = RegState.REGISTERED, RegState.REGISTERING, RegState.FAILED, RegState.UNREGISTERED
        self.assertIs(summarize([]), TrayState.NONE)
        self.assertIs(summarize([row(R, enabled=False)]), TrayState.NONE)
        self.assertIs(summarize([row(R)]), TrayState.REGISTERED)
        self.assertIs(summarize([row(R), row(R, username="102")]), TrayState.REGISTERED)
        self.assertIs(summarize([row(R), row(U, username="102")]), TrayState.PARTIAL)
        self.assertIs(summarize([row(G)]), TrayState.REGISTERING)
        self.assertIs(summarize([row(U)]), TrayState.UNREGISTERED)
        self.assertIs(summarize([row(F)]), TrayState.UNREGISTERED)

    def test_disabled_accounts_do_not_count(self):
        self.assertIs(summarize([row(RegState.REGISTERED), row(RegState.FAILED, enabled=False, username="9")]), TrayState.REGISTERED)


class TooltipTest(unittest.TestCase):
    def test_texts(self):
        one = [row()]
        self.assertEqual(tooltip_text(summarize(one), one), f"{APP_NAME} - Registrada (101@dominio.com)")
        two = [row(), row(RegState.UNREGISTERED, username="102")]
        self.assertEqual(tooltip_text(summarize(two), two), f"{APP_NAME} - 1 de 2 contas registradas")
        self.assertEqual(tooltip_text(TrayState.NONE, []), f"{APP_NAME} - Nenhuma conta ativa")
        self.assertIn("Registrando", tooltip_text(TrayState.REGISTERING, [row(RegState.REGISTERING)]))
        self.assertIn("Falha", tooltip_text(TrayState.UNREGISTERED, [row(RegState.FAILED)]))
        self.assertIn("Não registrada", tooltip_text(TrayState.UNREGISTERED, [row(RegState.UNREGISTERED)]))

    def test_calls_suffix(self):
        rows = [row()]
        self.assertTrue(tooltip_text(TrayState.REGISTERED, rows, in_call=1).endswith("em chamada"))
        self.assertTrue(tooltip_text(TrayState.REGISTERED, rows, incoming=1, in_call=1).endswith("chamada recebida"))

    def test_never_longer_than_127(self):
        rows = [row(username="u" * 200, domain="d" * 200)]
        text = tooltip_text(TrayState.REGISTERED, rows, in_call=2)
        self.assertLessEqual(len(text), 127)
        self.assertTrue(text.endswith("..."))


class FactoryTest(unittest.TestCase):
    def test_null_tray_off_windows(self):
        for plat in ("linux", "darwin"):
            with mock.patch.object(tray.sys, "platform", plat):
                t = create_tray()
            self.assertIsInstance(t, NullTray)
            self.assertFalse(t.active)
            self.assertFalse(t.start(None, on_show=lambda: None, on_quit=lambda: None, tooltip="x"))
            t.set_status("x")
            t.balloon("a", "b")
            t.stop()
            t.stop()  # idempotente

    def test_import_has_no_ctypes_or_win32(self):
        code = (
            "import sys; import softphone.ui.tray; "
            "bad = [m for m in ('ctypes', 'ctypes.wintypes', 'softphone.ui.tray_win32') if m in sys.modules]; "
            "sys.exit(1 if 'softphone.ui.tray_win32' in bad else 0)"
        )
        self.assertEqual(subprocess.run([sys.executable, "-c", code]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
