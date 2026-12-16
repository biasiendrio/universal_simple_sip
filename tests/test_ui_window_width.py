"""A janela principal não alarga além de 440 px (largura de design) ao trocar tema/fonte ao vivo. Precisa de DISPLAY."""

from __future__ import annotations

import dataclasses
import time
import unittest
from tkinter import ttk

from tests.test_ui_volume import HAS_DISPLAY, SKIP, _app_env

MIN_W = 440


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class WindowWidthTest(unittest.TestCase):
    SCHEME = "dark"

    def setUp(self):
        _app_env(self, scheme=self.SCHEME)

    def pump(self, n=8):
        for _ in range(n):
            self.root.update()
            time.sleep(0.005)

    def appearance(self, scheme, ui="system", digit="system"):
        s = self.api.get_app_settings()
        self.api.set_app_settings(dataclasses.replace(s, theme=scheme, ui_font=ui, digit_font=digit))
        self.app.apply_appearance()
        self.pump()

    def test_starts_at_440(self):
        self.assertEqual(self.root.winfo_width(), self.theme.px(MIN_W))

    def test_width_stays_after_switching_theme_both_ways(self):
        w = self.theme.px(MIN_W)
        for scheme in ("light", "dark", "light", "dark"):
            self.appearance(scheme)
            self.assertEqual(self.root.winfo_width(), w, f"tema {scheme}")

    def test_width_stays_after_switching_fonts(self):
        w = self.theme.px(MIN_W)
        for ui, digit in (("inter", "jetbrains_mono"), ("inter", "ubuntu_mono"), ("system", "system")):
            self.appearance(self.SCHEME, ui, digit)
            self.assertEqual(self.root.winfo_width(), w, f"fontes {ui}/{digit}")

    def test_wide_ui_font_grows_only_as_much_as_content_needs(self):
        """Ubuntu Mono como fonte da interface é larga e pode pedir mais que 440 px (decisão: cresce, não corta)."""
        self.appearance(self.SCHEME, "ubuntu_mono", "system")
        self.root.update_idletasks()
        self.assertGreaterEqual(self.root.winfo_width(), self.theme.px(MIN_W))
        self.assertGreaterEqual(self.root.winfo_width(), self.root.winfo_reqwidth(), "nada cortado")
        self.assertEqual(self.root.winfo_width(), max(self.theme.px(MIN_W), self.root.winfo_reqwidth()))

    def test_minsize_width_is_440_and_height_not_below_620_design(self):
        self.pump()
        mw, mh = self.root.minsize()
        self.assertEqual(mw, self.theme.px(MIN_W))
        self.assertGreaterEqual(mh, min(self.theme.px(620), self.root.winfo_screenheight() - 80))
        self.appearance("light" if self.SCHEME == "dark" else "dark")
        mw2, mh2 = self.root.minsize()
        self.assertEqual(mw2, mw)
        self.assertEqual(mh2, mh, "trocar só o tema não muda a altura mínima")

    def test_minsize_height_unchanged_when_only_width_could_have_changed(self):
        self.pump()
        before = self.root.minsize()
        self.app.apply_appearance()  # nada mudou: não mexe em nada
        self.pump()
        self.assertEqual(self.root.minsize(), before)

    def test_still_grows_when_content_requires_more(self):
        self.appearance("light" if self.SCHEME == "dark" else "dark")
        wide = ttk.Label(self.root, text="x" * 160)
        wide.pack(side="bottom")
        self.root.update_idletasks()
        need = self.root.winfo_reqwidth()
        self.assertGreater(need, self.theme.px(MIN_W))
        self.appearance(self.SCHEME)
        cap = max(self.root.winfo_screenwidth() - 40, 400)
        self.assertEqual(self.root.winfo_width(), min(need, cap), "a janela cresce até o conteúdo (limitada à tela)")

    def test_tree_columns_still_stretch_in_wide_window(self):
        self.root.geometry("1000x700")
        for tab, tree in ((1, self.app.history_view.tree), (2, self.app.contacts_view.tree)):
            self.app.notebook.select(tab)
            self.pump()
            narrow = sum(int(tree.column(c, "width")) for c in tree["columns"])
            self.assertGreaterEqual(tree.winfo_width(), self.theme.px(900))
            self.assertGreaterEqual(narrow, tree.winfo_width() - 20, f"aba {tab}: colunas devem ocupar a largura do Treeview")
            self.assertTrue(all(tree.column(c, "stretch") for c in tree["columns"]) or narrow > 0)

    def test_history_and_contacts_request_less_than_440(self):
        for tree in (self.app.history_view.tree, self.app.contacts_view.tree):
            self.assertLess(tree.winfo_reqwidth(), self.theme.px(MIN_W))


class WindowWidthLightTest(WindowWidthTest):
    SCHEME = "light"


if __name__ == "__main__":
    unittest.main()
