"""RoundButton / RoundMenuButton / ButtonRow (botões arredondados do app inteiro).

Precisa de DISPLAY (a janela de teste fica visível, sem teclado real: os eventos são sintéticos). Sem display o módulo
é pulado com mensagem. Nenhuma rede, nenhum áudio. Contraste por variante fica em ``test_ui_button_contrast.py``.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from unittest import mock

try:
    import tkinter as tk
    from tkinter import font as tkfont
    from tkinter import ttk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None
SKIP = "sem DISPLAY/Tk: testes de RoundButton ignorados (precisam de um display X/Wayland)"
UI_DIR = Path(__file__).resolve().parent.parent / "softphone" / "ui"


class _TkCase(unittest.TestCase):
    """Raiz Tk visível, tema claro; ``pump`` processa eventos sem ``mainloop``."""

    SCHEME = "light"

    def setUp(self):
        from softphone.ui import theme

        self.theme = theme
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.addCleanup(self._destroy_root)
        theme.apply(self.root, self.SCHEME, "system", "system")
        self.root.geometry("+40+40")
        self.root.update()

    def _destroy_root(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def pump(self, n=3):
        for _ in range(n):
            self.root.update_idletasks()
            self.root.update()

    def make(self, text="OK", **kw):
        from softphone.ui.widgets import RoundButton

        host = kw.pop("host", None) or ttk.Frame(self.root)
        if host.master is self.root and not host.winfo_ismapped():
            host.pack()
        btn = RoundButton(host, text=text, **kw)
        btn.pack(padx=4, pady=4)
        self.pump()
        return btn

    @staticmethod
    def fills(btn):
        """Cores (fill) de tudo o que o botão desenhou."""
        return [btn.itemcget(i, "fill") for i in btn.find_all()]

    def press(self, btn, x=None, y=None):
        x = btn.winfo_width() // 2 if x is None else x
        y = btn.winfo_height() // 2 if y is None else y
        btn.event_generate("<ButtonPress-1>", x=x, y=y)
        self.pump(1)

    def release(self, btn, x=None, y=None):
        x = btn.winfo_width() // 2 if x is None else x
        y = btn.winfo_height() // 2 if y is None else y
        btn.event_generate("<ButtonRelease-1>", x=x, y=y)
        self.pump(1)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class ApiEmulationTest(_TkCase):
    def test_configure_text_command_state_style(self):
        calls = []
        b = self.make("A", command=lambda: calls.append("1"))
        b.configure(text="Novo texto")
        b.config(command=lambda: calls.append("2"))
        self.assertEqual(b.cget("text"), "Novo texto")
        b.invoke()
        self.assertEqual(calls, ["2"])
        b.configure(state="disabled")
        self.assertEqual(b.cget("state"), "disabled")
        b.configure(state="normal")
        self.assertEqual(b.cget("state"), "normal")
        b.configure(style="Danger.TButton")
        self.assertEqual(b.cget("style"), "Danger.TButton")
        self.assertEqual(b.variant, "danger")

    def test_getitem_setitem_and_cget_defaults(self):
        b = self.make("X")
        self.assertEqual(b["text"], "X")
        b["text"] = "Y"
        self.assertEqual(b["text"], "Y")
        self.assertEqual(b["state"], "normal")
        self.assertEqual(b.cget("style"), "TButton")
        self.assertEqual(b.variant, "neutral")

    def test_state_list_and_instate(self):
        b = self.make("X")
        self.assertFalse(b.instate(["disabled"]))
        self.assertTrue(b.instate(["!disabled"]))
        self.assertEqual(b.state(["disabled"]), ("!disabled",))  # devolve o estado anterior de quem mudou
        self.assertTrue(b.instate(["disabled"]))
        self.assertIn("disabled", b.state())
        self.assertEqual(b.state(["disabled"]), ())  # já estava: nada mudou
        self.assertEqual(b.state(["!disabled"]), ("disabled",))
        self.assertFalse(b.instate(["disabled"]))
        seen = []
        self.assertEqual(b.instate(["!disabled"], lambda v: seen.append(v) or "r", 5), "r")
        self.assertEqual(seen, [5])
        b.state(["disabled"])
        self.assertFalse(b.instate(["!disabled"], lambda: seen.append("nao")))
        self.assertNotIn("nao", seen)

    def test_invoke_returns_command_result_and_disabled_does_nothing(self):
        calls = []
        b = self.make("X", command=lambda: calls.append(1) or "valor")
        self.assertEqual(b.invoke(), "valor")
        b.state(["disabled"])
        self.assertIsNone(b.invoke())
        self.assertEqual(calls, [1])

    def test_invoke_without_command_is_none(self):
        self.assertIsNone(self.make("X").invoke())

    def test_initial_disabled_keeps_text(self):
        b = self.make("Copiar número", state="disabled")
        self.assertEqual(b.cget("state"), "disabled")
        texts = [b.itemcget(i, "text") for i in b.find_all() if b.type(i) == "text"]
        self.assertEqual(texts, ["Copiar número"])  # desabilitado nunca esconde o rótulo

    def test_unknown_style_falls_back_to_neutral(self):
        self.assertEqual(self.make("X", style="Inexistente.TButton").variant, "neutral")


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class StyleMappingTest(_TkCase):
    def test_every_ttk_style_name_maps_to_a_variant(self):
        expected = {
            "TButton": "neutral", "Accent.TButton": "accent", "Success.TButton": "success", "Danger.TButton": "danger",
            "Warning.TButton": "warning", "DangerSoft.TButton": "danger_soft", "MenuBar.TMenubutton": "menu",
            "Chip.TButton": "chip", "Icon.TButton": "icon",
        }
        for style, variant in expected.items():
            with self.subTest(style=style):
                self.assertEqual(self.theme.STYLE_VARIANTS[style], variant)
                self.assertIn(variant, self.theme.BUTTON_VARIANTS)
                self.assertEqual(self.make("X", style=style).variant, variant)

    def test_variant_argument_wins_and_size_default(self):
        b = self.make("X", variant="warning")
        self.assertEqual(b.variant, "warning")
        self.assertEqual(b.size_name, "md")
        self.assertEqual(self.make("X", variant="menu").size_name, "menu")
        self.assertEqual(self.make("X", size="compact").size_name, "compact")

    def test_height_follows_size(self):
        m = self.theme.button_metrics
        for size in ("md", "compact", "menu"):
            b = self.make("X", size=size)
            self.assertEqual(b.winfo_reqheight(), m(size).height + 2 * m(size).margin, size)

    def test_every_variant_paints_its_colors(self):
        for variant in self.theme.BUTTON_VARIANTS:
            with self.subTest(variant=variant):
                b = self.make("X", variant=variant)
                c = self.theme.button_colors(variant)
                self.assertIn(c.fg, self.fills(b))


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class WidthTest(_TkCase):
    def expected_width(self, b):
        m = self.theme.button_metrics(b.size_name)
        fnt = tkfont.nametofont(self.theme.font(self.theme.button_font_kind(b.variant)), root=self.root)
        return max(fnt.measure(b.cget("text")) + 2 * m.pad_x, m.min_width) + 2 * m.margin

    def test_width_follows_text(self):
        b = self.make("Ok")
        self.assertEqual(b.winfo_reqwidth(), self.expected_width(b))
        short = b.winfo_reqwidth()
        b.configure(text="Adicionar contato... com texto bem longo")
        self.pump()
        self.assertGreater(b.winfo_reqwidth(), short)
        self.assertEqual(b.winfo_reqwidth(), self.expected_width(b))

    def test_minimum_width(self):
        m = self.theme.button_metrics("md")
        self.assertEqual(self.make("I").winfo_reqwidth(), m.min_width + 2 * m.margin)

    def test_width_follows_font_size(self):
        b = self.make("Copiar número")
        before = b.winfo_reqwidth()
        fnt = tkfont.nametofont(self.theme.font("base"), root=self.root)
        old = fnt.cget("size")
        self.addCleanup(lambda: fnt.configure(size=old))
        fnt.configure(size=int(old) - 4 if int(old) > 0 else int(old) + 4)
        b.restyle()
        self.pump()
        self.assertNotEqual(b.winfo_reqwidth(), before)
        self.assertEqual(b.winfo_reqwidth(), self.expected_width(b))

    def test_filled_variant_uses_bold_font_width(self):
        plain = self.make("Atender e encerrar")
        bold = self.make("Atender e encerrar", style="Success.TButton")
        self.assertEqual(self.theme.button_font_kind("success"), "bold")
        self.assertGreaterEqual(bold.winfo_reqwidth(), plain.winfo_reqwidth())

    def test_size_listener_called_when_width_changes(self):
        b = self.make("A")
        seen = []
        b.add_size_listener(lambda: seen.append(1))
        b.configure(text="Um texto muito mais comprido que antes")
        self.assertTrue(seen)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class KeyboardTest(_TkCase):
    def focus(self, b):
        b.focus_force()
        self.pump()
        self.assertIs(self.root.focus_get(), b, "foco não chegou ao botão (sem gerenciador de janelas?)")

    def test_enter_and_space_invoke_and_break(self):
        calls = []
        b = self.make("X", command=lambda: calls.append(1))
        self.focus(b)
        for seq in ("<Return>", "<space>", "<KP_Enter>"):
            with self.subTest(seq=seq):
                n = len(calls)
                b.event_generate(seq)
                self.pump(1)
                self.assertEqual(len(calls), n + 1)
        # o "break" impede que Enter suba ao Toplevel (onde os diálogos ligam "salvar")
        parent_hits = []
        self.root.bind("<Return>", lambda _e: parent_hits.append(1))
        b.event_generate("<Return>")
        self.pump(1)
        self.assertEqual(parent_hits, [])
        self.assertEqual(b._on_key(None), "break")

    def test_keys_ignored_when_disabled(self):
        calls = []
        b = self.make("X", command=lambda: calls.append(1), state="disabled")
        b._on_key(None)
        self.assertEqual(calls, [])

    def test_takefocus_off_when_disabled_and_back_on(self):
        b = self.make("X")
        self.assertEqual(str(b.cget("takefocus")), "1")
        b.state(["disabled"])
        self.assertEqual(str(b.cget("takefocus")), "0")
        b.configure(state="normal")
        self.assertEqual(str(b.cget("takefocus")), "1")
        self.assertEqual(str(self.make("Y", state="disabled").cget("takefocus")), "0")

    def test_takefocus_false_option_survives_enable(self):
        b = self.make("X", takefocus=False)
        self.assertEqual(str(b.cget("takefocus")), "0")
        b.state(["disabled"])
        b.state(["!disabled"])
        self.assertEqual(str(b.cget("takefocus")), "0")

    def test_disabled_is_skipped_by_tab_order(self):
        host = ttk.Frame(self.root)
        host.pack()
        a = self.make("A", host=host)
        mid = self.make("B", host=host, state="disabled")
        c = self.make("C", host=host)
        self.focus(a)
        self.assertIs(a.tk_focusNext(), c)
        self.assertIsNot(a.tk_focusNext(), mid)

    def test_enter_on_cancel_cancels_and_does_not_save(self):
        from softphone.ui.account_dialog import AccountDialog
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        api.start()
        self.addCleanup(api.stop)
        with mock.patch.object(api, "set_account", wraps=api.set_account) as set_account:
            dlg = AccountDialog(self.root, api)
            self.pump()
            cancel = self.find_button(dlg, "Cancelar")
            self.assertIsNotNone(cancel)
            cancel.focus_force()
            self.pump()
            if dlg.focus_get() is not cancel:
                self.skipTest("sem foco de teclado neste X (sem gerenciador de janelas)")
            cancel.event_generate("<Return>")
            self.pump()
            self.assertFalse(dlg.winfo_exists())  # cancelou
            set_account.assert_not_called()  # e não salvou
            self.assertIsNone(dlg.saved_id)

    def test_enter_in_a_field_still_saves_in_dialog(self):
        """Só o botão ganhou o Enter: nos campos o Toplevel segue acionando "salvar"."""
        from softphone.ui.account_dialog import AccountDialog
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        api.start()
        self.addCleanup(api.stop)
        dlg = AccountDialog(self.root, api)
        self.addCleanup(lambda: dlg.winfo_exists() and dlg.destroy())
        self.pump()
        entry = dlg.entries["label"]
        entry.focus_force()
        self.pump()
        if dlg.focus_get() is not entry:
            self.skipTest("sem foco de teclado neste X (sem gerenciador de janelas)")
        with mock.patch.object(dlg, "_save") as save:
            entry.event_generate("<Return>")
            self.pump(1)
        save.assert_called_once()

    @staticmethod
    def find_button(widget, text):
        from softphone.ui.widgets import RoundButton

        for w in widget.winfo_children():
            if isinstance(w, RoundButton) and w.cget("text") == text:
                return w
            found = KeyboardTest.find_button(w, text)
            if found is not None:
                return found
        return None


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class MouseAndVisualStateTest(_TkCase):
    def test_click_inside_invokes(self):
        calls = []
        b = self.make("X", command=lambda: calls.append(1))
        self.press(b)
        self.release(b)
        self.assertEqual(calls, [1])

    def test_release_outside_does_not_invoke(self):
        calls = []
        b = self.make("X", command=lambda: calls.append(1))
        self.press(b)
        self.release(b, x=b.winfo_width() + 30, y=b.winfo_height() // 2)
        self.assertEqual(calls, [])
        self.assertNotEqual(b.visual_state, "pressed")

    def test_pressed_only_while_pointer_inside(self):
        b = self.make("X")
        self.press(b)
        self.assertEqual(b.visual_state, "pressed")
        b.event_generate("<B1-Motion>", x=b.winfo_width() + 40, y=5)
        self.pump(1)
        self.assertNotEqual(b.visual_state, "pressed")
        b.event_generate("<B1-Motion>", x=b.winfo_width() // 2, y=b.winfo_height() // 2)
        self.pump(1)
        self.assertEqual(b.visual_state, "pressed")
        self.release(b)
        self.assertNotEqual(b.visual_state, "pressed")

    def test_press_then_leave_and_return_release_inside_invokes(self):
        calls = []
        b = self.make("X", command=lambda: calls.append(1))
        self.press(b)
        b.event_generate("<B1-Motion>", x=-20, y=5)
        b.event_generate("<B1-Motion>", x=5, y=5)
        self.release(b, x=5, y=5)
        self.assertEqual(calls, [1])

    def test_disabled_ignores_mouse_and_never_looks_pressed(self):
        calls = []
        b = self.make("X", command=lambda: calls.append(1), state="disabled")
        self.press(b)
        self.assertEqual(b.visual_state, "disabled")
        self.release(b)
        self.assertEqual(calls, [])

    def test_disabling_while_hovered_clears_hover(self):
        b = self.make("X")
        b.event_generate("<Enter>")
        self.pump(1)
        self.assertEqual(b.visual_state, "hover")
        b.state(["disabled"])
        self.assertEqual(b.visual_state, "disabled")
        b.state(["!disabled"])
        self.assertEqual(b.visual_state, "normal")

    def test_hover_pressed_focus_change_drawing(self):
        for variant in ("neutral", "accent", "success", "danger_soft"):
            with self.subTest(variant=variant):
                b = self.make("X", variant=variant)
                c = self.theme.button_colors(variant)
                normal = self.fills(b)
                self.assertIn(c.bg, normal)
                b.event_generate("<Enter>")
                self.pump(1)
                hover = self.fills(b)
                self.assertIn(c.hover, hover)
                self.assertNotEqual(hover, normal)
                self.press(b)
                pressed = self.fills(b)
                self.assertIn(c.pressed, pressed)
                self.assertNotEqual(pressed, hover)
                self.release(b)
                b.event_generate("<Leave>")
                b.event_generate("<FocusIn>")
                self.pump(1)
                focused = self.fills(b)
                self.assertNotEqual(focused, normal)
                self.assertIn(c.ring, focused)
                self.assertGreater(len(b.find_all()), len(self._items_without_focus(b)))
                b.event_generate("<FocusOut>")
                self.pump(1)
                self.assertEqual(self.fills(b), normal)

    @staticmethod
    def _items_without_focus(b):
        b.event_generate("<FocusOut>")
        b.update_idletasks()
        items = b.find_all()
        b.event_generate("<FocusIn>")
        b.update_idletasks()
        return items

    def test_disabled_draws_disabled_colors_and_no_focus_ring(self):
        b = self.make("X", variant="accent", state="disabled")
        c = self.theme.button_colors("accent")
        fills = self.fills(b)
        self.assertIn(c.disabled_bg, fills)
        self.assertIn(c.disabled_fg, fills)
        self.assertNotIn(c.bg, fills)
        b.event_generate("<FocusIn>")
        self.pump(1)
        if c.ring not in (c.disabled_bg, c.disabled_fg):
            self.assertNotIn(c.ring, self.fills(b))

    def test_flat_variants_blend_into_parent_until_hover(self):
        b = self.make("Arquivo", variant="menu")
        parent_bg = str(b.cget("background"))
        self.assertIn(parent_bg, self.fills(b))
        b.event_generate("<Enter>")
        self.pump(1)
        self.assertIn(self.theme.button_colors("menu").hover, self.fills(b))


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class LiveRestyleTest(_TkCase):
    def test_theme_switch_updates_canvas_background_and_colors(self):
        host = ttk.Frame(self.root)
        host.pack()
        b = self.make("X", host=host, style="Accent.TButton")
        b2 = self.make("Y", host=host)
        light = self.theme.palette_for("light")
        self.assertEqual(str(b.cget("background")), light.bg)
        self.assertTrue(self.theme.reapply(self.root, "dark", "system", "system"))
        self.pump()
        dark = self.theme.palette_for("dark")
        self.assertEqual(str(b.cget("background")), dark.bg)
        self.assertEqual(str(b2.cget("background")), dark.bg)
        self.assertIn(self.theme.button_colors("neutral", "dark").bg, self.fills(b2))
        self.assertIn(self.theme.button_colors("neutral", "dark").fg, self.fills(b2))
        self.assertNotIn(self.theme.button_colors("neutral", "light").bg, self.fills(b2))
        self.assertTrue(self.theme.reapply(self.root, "light", "system", "system"))
        self.pump()
        self.assertEqual(str(b.cget("background")), light.bg)
        self.assertIn(self.theme.button_colors("neutral", "light").bg, self.fills(b2))

    def test_font_switch_updates_width(self):
        b = self.make("Texto de teste")
        before = b.winfo_reqwidth()
        fnt = tkfont.nametofont(self.theme.font("base"), root=self.root)
        old = fnt.cget("size")
        self.addCleanup(lambda: fnt.configure(size=old))
        fnt.configure(size=abs(int(old)) + 6)
        b.restyle()
        self.pump()
        self.assertGreater(b.winfo_reqwidth(), before)

    def test_hidden_toplevel_catches_up_on_map(self):
        top = tk.Toplevel(self.root)
        top.withdraw()
        b = self.make("X", host=ttk.Frame(top))
        b.master.pack()
        self.theme.reapply(self.root, "dark", "system", "system")
        b._theme_gen = self.theme.generation() - 1  # perdeu o <<ThemeChanged>>
        top.deiconify()
        self.pump(5)
        self.assertEqual(b._theme_gen, self.theme.generation())
        self.assertEqual(str(b.cget("background")), self.theme.palette_for("dark").bg)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class CallRowCardTest(_TkCase):
    def make_row(self, **kw):
        from softphone.domain.enums import CallState
        from softphone.ui.calls_panel import CallRow
        from softphone.ui.viewmodel import CallItem

        host = ttk.Frame(self.root)
        host.pack(fill="x")
        item = CallItem(call_id="c1", remote_number="1001", **kw)
        item_state = item
        row = CallRow(host, item_state, {a: (lambda _i: None) for a in (
            "answer", "answer_hold", "answer_end", "reject", "mute", "hold", "resume", "hangup")})
        row.pack(fill="x")
        self.pump()
        return row, CallState

    def card_bg(self, row, variant):
        return str(ttk.Style(self.root).lookup(f"{variant}Card.TFrame", "background"))

    def check_buttons_follow_card(self, row, variant):
        bg = self.card_bg(row, variant)
        self.assertTrue(row._buttons)
        for action, btn in row._buttons.items():
            with self.subTest(variant=variant, action=action, scheme=self.theme.palette().dark):
                self.assertEqual(str(btn.cget("background")), bg)

    def scenarios(self):
        from softphone.domain.enums import CallState

        return {
            "Active": dict(state=CallState.CONNECTED, is_active=True),
            "Wait": dict(state=CallState.INCOMING),
            "Held": dict(state=CallState.HELD),
        }

    def test_button_background_follows_tinted_card_light_and_dark(self):
        for scheme in ("light", "dark"):
            self.theme.reapply(self.root, scheme, "system", "system")
            self.pump()
            for variant, kw in self.scenarios().items():
                row, _ = self.make_row(**kw)
                self.assertEqual(row._variant, variant)
                self.check_buttons_follow_card(row, variant)
                self.assertNotEqual(self.card_bg(row, variant), self.theme.palette().bg, "cartão deveria ser tingido")
                row.master.destroy()

    def test_state_change_restyles_existing_buttons(self):
        from softphone.domain.enums import CallState
        from softphone.ui.viewmodel import CallItem

        row, _ = self.make_row(state=CallState.CONNECTED, is_active=True)
        self.assertEqual(row._variant, "Active")
        # HELD mantém a assinatura dos botões diferente, então os botões renascem; INCOMING->INCOMING (mudo) mantém
        item = CallItem(call_id="c1", remote_number="1001", state=CallState.CONNECTED, is_active=False)
        row.update_item(item)
        self.pump()
        self.assertEqual(row._variant, "Row")
        self.check_buttons_follow_card(row, "Row")
        row.update_item(CallItem(call_id="c1", remote_number="1001", state=CallState.HELD))
        self.pump()
        self.assertEqual(row._variant, "Held")
        self.check_buttons_follow_card(row, "Held")

    def test_variant_change_with_same_buttons_restyles_children(self):
        """Discando: ativa (cartão verde) -> não ativa (cartão neutro) com os mesmos botões (só Desligar). Os botões não
        renascem; o ``restyle`` do cartão precisa repintar as quinas."""
        from softphone.domain.enums import CallState
        from softphone.ui.viewmodel import CallItem

        row, _ = self.make_row(state=CallState.DIALING, is_active=True)
        self.assertEqual(row._variant, "Active")
        before = dict(row._buttons)
        row.update_item(CallItem(call_id="c1", remote_number="1001", state=CallState.DIALING, is_active=False))
        self.pump()
        self.assertEqual(row._variant, "Row")
        self.assertEqual(dict(row._buttons), before)  # mesmas instâncias
        self.check_buttons_follow_card(row, "Row")

    def test_live_theme_switch_repaints_buttons_on_card(self):
        row, _ = self.make_row(**self.scenarios()["Wait"])
        self.theme.reapply(self.root, "dark", "system", "system")
        self.pump()
        self.check_buttons_follow_card(row, "Wait")
        self.theme.reapply(self.root, "light", "system", "system")
        self.pump()
        self.check_buttons_follow_card(row, "Wait")

    def test_disabled_buttons_keep_label_on_card(self):
        from softphone.domain.enums import CallState

        row, _ = self.make_row(state=CallState.CONNECTED, is_active=False)  # Mudo/Espera desabilitados
        disabled = [b for b in row._buttons.values() if b.cget("state") == "disabled"]
        self.assertTrue(disabled)
        for b in disabled:
            self.assertTrue(b.cget("text"))

    def test_resolve_bg_walks_up_plain_tk_parent(self):
        from softphone.ui.widgets import _resolve_bg

        plain = tk.Frame(self.root, background=self.theme.palette().surface_alt)
        plain.pack()
        b = self.make("X", host=plain)
        self.assertEqual(_resolve_bg(b), self.theme.palette().surface_alt)
        self.assertEqual(str(b.cget("background")), self.theme.palette().surface_alt)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class ButtonRowTest(_TkCase):
    def build(self, width, labels=("Ligar", "Adicionar contato...", "Copiar número", "Apagar")):
        from softphone.ui.widgets import ButtonRow, RoundButton

        holder = ttk.Frame(self.root, width=width, height=10)
        holder.pack(fill="x")
        holder.pack_propagate(False)
        holder.configure(width=width)
        self.root.geometry(f"{width}x300")
        row = ButtonRow(holder)
        row.pack(fill="x")
        buttons = []
        for i, t in enumerate(labels):
            buttons.append(row.add(RoundButton(row, text=t), "right" if i == len(labels) - 1 else "left"))
        self.pump(5)
        return row, buttons

    def test_wide_window_single_line(self):
        row, buttons = self.build(900)
        self.assertEqual(row.lines, 1)
        self.assertEqual(len({b.winfo_y() for b in buttons}), 1)

    def test_narrow_window_wraps_to_extra_lines_without_cutting(self):
        row, buttons = self.build(300)
        self.assertGreaterEqual(row.lines, 2)
        self.assertGreaterEqual(len({b.winfo_y() for b in buttons}), 2)
        for b in buttons:
            self.assertLessEqual(b.winfo_x() + b.winfo_width(), 300 + 1, b.cget("text"))
            self.assertGreaterEqual(b.winfo_x(), 0)
            self.assertEqual(b.winfo_width(), b.winfo_reqwidth())  # texto não cortado
        self.assertGreater(row.winfo_reqheight(), buttons[0].winfo_reqheight())

    def test_row_does_not_widen_the_window(self):
        row, _ = self.build(300)
        self.assertLessEqual(row.winfo_reqwidth(), 2)
        self.assertLessEqual(self.root.winfo_reqwidth(), 330)

    def test_widening_back_returns_to_one_line(self):
        row, buttons = self.build(300)
        self.assertGreaterEqual(row.lines, 2)
        row.master.configure(width=900)
        self.root.geometry("900x300")
        self.pump(5)
        self.assertEqual(row.lines, 1)

    def test_destroyed_button_leaves_the_row(self):
        row, buttons = self.build(900)
        buttons[1].destroy()
        self.pump(5)
        self.assertEqual(len(row._items), 3)

    def test_destroy_row_cancels_pending_job(self):
        row, buttons = self.build(300)
        row.schedule()
        row.destroy()
        self.pump(3)  # não deve levantar TclError em job pendente

    def test_right_aligned_button_sits_at_right_edge_when_it_fits(self):
        row, buttons = self.build(900)
        last = buttons[-1]
        self.assertLessEqual(abs((last.winfo_x() + last.winfo_width()) - row.winfo_width()), 1)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class MenuButtonTest(_TkCase):
    def make_bar(self):
        from softphone.ui.menubar import MenuBar

        top = tk.Toplevel(self.root)
        top.geometry("+60+60")
        bar = MenuBar(top)
        bar.pack(fill="x")
        menus = [bar.add_menu("Arquivo", 0), bar.add_menu("Contas", 0), bar.add_menu("Ferramentas", 0)]
        for m in menus:
            m.add_command(label="Item")
        self.pump()
        return top, bar, menus

    def test_buttons_text_menu_and_flat_takefocus(self):
        from softphone.ui.widgets import RoundMenuButton

        top, bar, menus = self.make_bar()
        self.assertEqual([b.cget("text") for b in bar.buttons], ["Arquivo", "Contas", "Ferramentas"])
        for b, m in zip(bar.buttons, menus):
            self.assertIsInstance(b, RoundMenuButton)
            self.assertEqual(str(b.cget("menu")), str(m))
            self.assertEqual(str(b.cget("takefocus")), "0")
            self.assertEqual(b.variant, "menu")
            self.assertEqual(b.size_name, "menu")

    def test_click_opens_tk_popup_below_button(self):
        top, bar, menus = self.make_bar()
        btn = bar.buttons[1]
        with mock.patch.object(tk.Menu, "tk_popup") as popup:
            self.press(btn)
            self.release(btn)
        popup.assert_called_once_with(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())

    def test_invoke_opens_menu_without_post_hook_directly(self):
        from softphone.ui.widgets import RoundMenuButton

        menu = tk.Menu(self.root, tearoff=False)
        b = RoundMenuButton(ttk.Frame(self.root), text="Arq", menu=menu, underline=0)
        b.master.pack()
        b.pack()
        self.pump()
        with mock.patch.object(tk.Menu, "tk_popup") as popup:
            b.invoke()
        popup.assert_called_once()

    def test_popup_tclerror_is_swallowed_and_grab_released(self):
        top, bar, menus = self.make_bar()
        with mock.patch.object(tk.Menu, "tk_popup", side_effect=tk.TclError("boom")), \
                mock.patch.object(tk.Menu, "grab_release") as rel:
            bar.post(bar.buttons[0])  # não propaga
        rel.assert_called_once()

    def test_post_accepts_index_and_button(self):
        top, bar, menus = self.make_bar()
        with mock.patch.object(tk.Menu, "tk_popup") as popup:
            bar.post(2)
            bar.post(bar.buttons[0])
        self.assertEqual(popup.call_count, 2)
        empty = __import__("softphone.ui.menubar", fromlist=["MenuBar"]).MenuBar(top)
        with mock.patch.object(tk.Menu, "tk_popup") as popup2:
            empty.post()  # sem botões: não faz nada
        popup2.assert_not_called()

    def test_alt_letter_opens_each_menu(self):
        top, bar, menus = self.make_bar()
        top.focus_force()
        self.pump()
        if self.root.focus_get() is None:
            self.skipTest("sem foco de teclado neste X (sem gerenciador de janelas)")
        called = []
        with mock.patch.object(tk.Menu, "tk_popup", lambda self_, *a: called.append(str(self_))):
            for key, menu in (("a", menus[0]), ("c", menus[1]), ("f", menus[2])):
                top.event_generate(f"<Alt-{key}>")
                self.pump(1)
                self.assertIn(str(menu), called, f"Alt+{key}")

    def test_f10_opens_first_menu_in_app(self):
        from softphone.ui.app import SoftphoneApp
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        api.start()
        self.addCleanup(api.stop)
        app = SoftphoneApp(self.root, api, demo=True)
        self.addCleanup(lambda: self._safe_close(app))
        self.root.deiconify()
        self.root.focus_force()
        self.pump()
        with mock.patch.object(tk.Menu, "tk_popup") as popup:
            self.root.event_generate("<F10>")
            self.pump(1)
        if not popup.called and self.root.focus_get() is None:
            self.skipTest("sem foco de teclado neste X (sem gerenciador de janelas)")
        popup.assert_called_once()
        self.assertEqual(app.menubar.buttons[0].cget("text"), "Arquivo")

    @staticmethod
    def _safe_close(app):
        try:
            app.close()
        except tk.TclError:
            pass

    def test_underline_is_drawn_for_alt_letter(self):
        top, bar, menus = self.make_bar()
        b = bar.buttons[0]
        lines = [i for i in b.find_all() if b.type(i) == "line"]
        self.assertEqual(len(lines), 1)

    def test_menu_theme_switch_keeps_buttons_in_bar_color(self):
        top, bar, menus = self.make_bar()
        self.theme.reapply(self.root, "dark", "system", "system")
        self.pump()
        dark = self.theme.palette_for("dark")
        style_bg = str(ttk.Style(self.root).lookup("MenuBar.TFrame", "background"))
        self.assertEqual(style_bg, dark.surface_alt)
        for b in bar.buttons:
            self.assertEqual(str(b.cget("background")), style_bg)


class SweepTest(unittest.TestCase):
    """Varredura do código-fonte (não precisa de Tk)."""

    def py_files(self):
        return sorted(p for p in UI_DIR.glob("*.py"))

    def test_no_ttk_button_or_menubutton_outside_theme(self):
        pat = re.compile(r"ttk\.(Button|Menubutton)\s*\(|\bButton\s*\(\s*\w+|tk\.(Button|Menubutton)\s*\(")
        offenders = []
        for p in self.py_files():
            if p.name == "theme.py":
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if pat.search(line) and not line.lstrip().startswith("#"):
                    offenders.append(f"{p.name}:{n}: {line.strip()}")
        self.assertEqual(offenders, [])

    def test_no_literal_hex_color_outside_theme(self):
        pat = re.compile(r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3}){0,2}(?![0-9a-zA-Z_])")
        offenders = []
        for p in self.py_files():
            if p.name == "theme.py":
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if pat.search(line):
                    offenders.append(f"{p.name}:{n}: {line.strip()}")
        self.assertEqual(offenders, [])

    def test_theme_ttk_button_only_in_legacy_styles(self):
        text = (UI_DIR / "theme.py").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"ttk\.Button\s*\(")
        self.assertNotRegex(text, r"ttk\.Menubutton\s*\(")

    def test_migrated_modules_import_round_button(self):
        for name in ("calls_panel", "history_view", "contacts_view", "account_dialog", "accounts_dialog",
                     "settings_dialog", "log_window", "menubar"):
            src = (UI_DIR / f"{name}.py").read_text(encoding="utf-8")
            self.assertRegex(src, r"RoundButton|RoundMenuButton", name)


if __name__ == "__main__":
    unittest.main()
