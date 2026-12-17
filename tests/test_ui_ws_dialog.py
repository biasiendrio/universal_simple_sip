"""Campo "WebSocket (WebRTC)" no diálogo de conta e chip da barra de status. Precisa de display; sem ele, pula."""

from __future__ import annotations

import os
import unittest

try:
    import tkinter as tk
    from tkinter import ttk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]

from softphone.config.models import Account

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None
SKIP = "sem DISPLAY/Tk: testes do campo WebSocket ignorados (precisam de um display X/Wayland)"
MSG = "ws:// ou wss://"


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class WsDialogTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui import theme
        from softphone.ui.dev_fake import FakeSoftphoneService

        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.addCleanup(self._destroy)
        theme.apply(self.root, "light", "system", "system")
        self.api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.api.start()
        self.addCleanup(self.api.stop)

    def _destroy(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def dialog(self, account_id=None):
        from softphone.ui.account_dialog import AccountDialog

        dlg = AccountDialog(self.root, self.api, account_id) if account_id else AccountDialog(self.root, self.api)
        self.addCleanup(lambda: dlg.winfo_exists() and dlg.destroy())
        self.root.update()
        return dlg

    @staticmethod
    def labels(widget):
        out = []
        for w in widget.winfo_children():
            if isinstance(w, (ttk.Label, tk.Label)):
                out.append(str(w.cget("text")))
            out.extend(WsDialogTest.labels(w))
        return out

    def fill(self, dlg, **kw):
        base = dict(username="3001", domain="pbx.test", password="pw")
        base.update(kw)
        for k, v in base.items():
            dlg.vars[k].set(v)

    def test_field_exists_as_ttk_entry_with_label_and_hint(self):
        dlg = self.dialog()
        self.assertIsInstance(dlg.entries["ws_url"], ttk.Entry)
        texts = self.labels(dlg)
        self.assertIn("WebSocket (WebRTC)", texts)
        self.assertIn("opcional: wss://servidor:porta/ws", texts)
        self.assertTrue(any("tenta primeiro" in t and "G.711" in t for t in texts), texts)  # ajuda de fallback e mídia

    def test_label_above_ports_in_access_section(self):
        dlg = self.dialog()
        rows = {k: int(e.grid_info()["row"]) for k, e in dlg.entries.items()}
        self.assertLess(rows["server"], rows["ws_url"])
        self.assertLess(rows["ws_url"], rows["port"])

    def test_empty_by_default_and_prefilled_when_editing(self):
        self.assertEqual(self.dialog().vars["ws_url"].get(), "")
        aid = self.api.set_account(Account(username="3002", domain="pbx.test", password="pw", ws_url="wss://h/ws"))
        self.assertEqual(self.dialog(aid).vars["ws_url"].get(), "wss://h/ws")

    def test_plain_ws_shows_text_warning_and_clears(self):
        dlg = self.dialog()
        self.assertEqual(str(dlg.ws_warning.cget("text")), "")
        dlg.vars["ws_url"].set("ws://10.0.0.1:8088/ws")
        self.root.update()
        self.assertIn("ws:// não é criptografado. Prefira wss://.", str(dlg.ws_warning.cget("text")))
        dlg.vars["ws_url"].set("wss://10.0.0.1:8089/ws")
        self.assertEqual(str(dlg.ws_warning.cget("text")), "")
        dlg.vars["ws_url"].set("  WS://x ")
        self.assertNotEqual(str(dlg.ws_warning.cget("text")), "")
        dlg.vars["ws_url"].set("")
        self.assertEqual(str(dlg.ws_warning.cget("text")), "")

    def test_build_account_strips_and_reads_url(self):
        dlg = self.dialog()
        self.fill(dlg, ws_url="  wss://pbx.exemplo.com:8089/ws  ")
        acc, errors = dlg.build_account()
        self.assertEqual(errors, [])
        self.assertEqual(acc.ws_url, "wss://pbx.exemplo.com:8089/ws")

    def test_invalid_url_blocks_save_with_message(self):
        dlg = self.dialog()
        self.fill(dlg, ws_url="http://errado")
        _acc, errors = dlg.build_account()
        self.assertTrue(any(MSG in e for e in errors), errors)
        dlg._save()
        self.assertTrue(dlg.winfo_exists())
        self.assertIn(MSG, str(dlg.error.cget("text")))
        self.assertIsNone(dlg.saved_id)

    def test_save_with_valid_url_persists(self):
        dlg = self.dialog()
        self.fill(dlg, ws_url="wss://pbx.exemplo.com/ws")
        dlg._save()
        self.assertIsNotNone(dlg.saved_id)
        self.assertEqual(self.api.get_account(dlg.saved_id).ws_url, "wss://pbx.exemplo.com/ws")

    def test_save_with_plain_ws_is_allowed(self):
        dlg = self.dialog()
        self.fill(dlg, ws_url="ws://10.0.0.1:8088/ws")
        dlg._save()
        self.assertIsNotNone(dlg.saved_id)

    def test_save_without_url_keeps_udp_only(self):
        dlg = self.dialog()
        self.fill(dlg)
        dlg._save()
        self.assertEqual(self.api.get_account(dlg.saved_id).ws_url, "")

    def test_warning_label_readable_in_both_themes(self):
        from softphone.ui import theme

        for scheme in ("dark", "light"):
            theme.reapply(self.root, scheme, "system", "system")
            dlg = self.dialog()
            dlg.vars["ws_url"].set("ws://x")
            self.root.update()
            pal = theme.palette()
            self.assertEqual(str(ttk.Style().lookup("Error.TLabel", "foreground")), pal.danger_text)
            self.assertGreaterEqual(theme.contrast(pal.danger_text, pal.bg), 4.5, scheme)  # aviso também é texto, não só cor
            self.assertTrue(str(dlg.ws_warning.cget("text")).startswith("Atenção:"))
            dlg.destroy()


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class WsChipTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui import theme

        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.addCleanup(self.root.destroy)
        theme.apply(self.root, "light", "system", "system")

    def test_chip_shows_path_text(self):
        from softphone.core.api import AccountStatus
        from softphone.domain.enums import RegState
        from softphone.ui.status_bar import _Chip
        from softphone.ui.viewmodel import AccountsViewModel

        acc = Account(id="a", username="1001", domain="pbx.x", label="Casa")
        m = AccountsViewModel()
        chip = _Chip(self.root, lambda r: None)
        chip.pack()
        for path, note, expected in (("ws", "", "Casa · Registrada · WebSocket"),
                                     ("sip", "WebSocket indisponível: x", "Casa · Registrada · SIP (WebSocket falhou)"),
                                     ("", "", "Casa · Registrada")):
            m.load([acc], [AccountStatus("a", RegState.REGISTERED, None, "", True, False, 0, path, note)])
            chip.update_row(m.rows[0])
            self.root.update()
            self.assertEqual(str(chip._label.cget("text")), expected)


if __name__ == "__main__":
    unittest.main()
