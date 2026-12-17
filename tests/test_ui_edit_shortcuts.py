"""Ctrl+A seleciona tudo nos campos de texto (precisa de display)."""
import tkinter as tk
import unittest
from tkinter import ttk

from softphone.ui.widgets import install_edit_shortcuts


class EditShortcutsTest(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("sem DISPLAY/Tk")
        self.root.deiconify()
        install_edit_shortcuts(self.root)

    def tearDown(self) -> None:
        if hasattr(self, "root"):
            self.root.destroy()

    def _press(self, w: tk.Misc) -> None:
        w.focus_force()
        self.root.update()
        w.event_generate("<Control-a>")
        self.root.update()

    def test_entry_and_ttk_entry_select_all(self) -> None:
        for cls in (tk.Entry, ttk.Entry):
            w = cls(self.root)
            w.pack()
            w.insert(0, "olá mundo")
            self._press(w)
            self.assertEqual(w.selection_get(), "olá mundo", cls.__name__)

    def test_text_select_all(self) -> None:
        w = tk.Text(self.root)
        w.pack()
        w.insert("1.0", "linha 1\nlinha 2")
        self._press(w)
        self.assertEqual(w.get("sel.first", "sel.last"), "linha 1\nlinha 2")

    def test_read_only_text_select_all(self) -> None:
        w = tk.Text(self.root)
        w.pack()
        w.insert("1.0", "log")
        w.configure(state="disabled")
        self._press(w)
        self.assertEqual(w.get("sel.first", "sel.last"), "log")


    def test_account_dialog_websocket_entry_select_all(self) -> None:
        """O campo novo "WebSocket (WebRTC)" também aceita Ctrl+A (ttk.Entry dentro de um Toplevel)."""
        from softphone.ui.account_dialog import AccountDialog
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        api.start()
        self.addCleanup(api.stop)
        dlg = AccountDialog(self.root, api)  # o root inteiro é destruído no tearDown
        entry = dlg.entries["ws_url"]
        self.assertIsInstance(entry, ttk.Entry)
        dlg.vars["ws_url"].set("wss://pbx.exemplo.com:8089/ws")
        self.root.update()
        entry.focus_force()
        self.root.update()
        if dlg.focus_get() is not entry:
            self.skipTest("sem foco de teclado neste X (sem gerenciador de janelas)")
        entry.event_generate("<Control-a>")
        self.root.update()
        self.assertEqual(entry.selection_get(), "wss://pbx.exemplo.com:8089/ws")


if __name__ == "__main__":
    unittest.main()
