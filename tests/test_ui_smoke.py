"""Smoke da UI Tk com o serviço de demonstração (spec v2, §11.3). Só roda com DISPLAY; a janela fica oculta.

Nenhuma rede, nenhum áudio, nenhum chaveiro: ``FakeSoftphoneService`` é todo em memória/tempfile. Cada teste fecha
a aplicação por ``app.close()`` (que destrói a janela) e agenda tudo por ``after``/``update`` sem ``mainloop``.
"""

from __future__ import annotations

import os
import time
import unittest

try:
    import tkinter as tk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]

from softphone.domain.enums import CallState
from tests.helpers import app_threads, wait_until

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None


@unittest.skipUnless(HAS_DISPLAY, "sem DISPLAY/Tk: smoke de UI ignorado")
class UiSmokeTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui.app import SoftphoneApp
        from softphone.ui.dev_fake import FakeSoftphoneService

        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root.withdraw()
        self.api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.api.start()
        self.app = SoftphoneApp(self.root, self.api, demo=True)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.app.close()
        except tk.TclError:
            pass

    def pump(self, cond=None, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.root.update()
            if cond is not None and cond():
                return True
            time.sleep(0.01)
        if cond is not None:
            self.fail("timeout esperando a UI")
        return True

    def rows(self):
        return list(self.app.calls_panel.rows().values())

    def test_builds_with_demo_accounts_and_tabs(self):
        self.pump()
        self.assertEqual(len(self.app.accounts_vm.rows), 2)
        self.assertEqual([self.app.notebook.tab(i, "text") for i in range(3)], ["Discador", "Histórico", "Contatos"])
        self.assertIn("demonstração", self.root.title())

    def test_outgoing_call_flow_through_ui(self):
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.pump()
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        actions = dict(rows[0].button_actions)
        self.assertEqual(set(actions), {"mute", "hold", "hangup"})
        self.assertTrue(all(actions.values()))
        rows[0].invoke("hold")
        self.pump(lambda: self.app.calls_vm.rows and self.app.calls_vm.rows[0].state is CallState.HELD)
        self.assertTrue(self.app.calls_vm.rows[0].attention)  # sem ativa: "Retomar" destacado
        self.assertEqual([a for a, _ in self.rows()[0].button_actions], ["resume", "hangup"])
        self.rows()[0].invoke("hangup")
        self.pump(lambda: len(self.app.calls_vm) == 0)

    def test_incoming_while_connected_shows_waiting_banner_and_three_buttons(self):
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.api.simulate_incoming("3000", "Maria")
        self.pump(lambda: len(self.app.calls_vm.waiting_calls) == 1)
        self.assertIn("Maria", self.app.calls_vm.banner())
        waiting = self.app.calls_vm.waiting_calls[0]
        self.pump()
        row = self.app.calls_panel.rows()[waiting.call_id]
        self.assertEqual([a for a, _ in row.button_actions], ["answer_hold", "answer_end", "reject"])

    def test_limit_failure_shows_message_not_crash(self):
        s = self.api.get_app_settings()
        s.max_calls = 1
        self.api.set_app_settings(s)
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.app.place_call("1003")
        self.pump()
        self.assertEqual(len(self.app.calls_vm), 1)

    def test_close_stops_service_and_threads(self):
        self.app.close()
        self.assertTrue(self.api._stopped)
        wait_until(lambda: not app_threads(), 2)
        self.app.close()  # idempotente


if __name__ == "__main__":
    unittest.main()
