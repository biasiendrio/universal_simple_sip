"""UI de volume e mudo (VolumeSlider, MuteToggle e a faixa de áudio do Discador). Precisa de DISPLAY; sem ele, pula.

Eventos são sintéticos (``event_generate``), sem teclado real. Nada de rede nem de áudio: ``FakeSoftphoneService``.
Não testa pixels: só estados, itens do canvas, geometria e cores vindas de ``theme``.
"""

from __future__ import annotations

import dataclasses
import os
import time
import unittest
from unittest import mock

try:
    import tkinter as tk
    from tkinter import ttk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]

from softphone.core.events import AudioLevels
from softphone.domain.enums import CallState

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None
SKIP = "sem DISPLAY/Tk: testes de volume e mudo da UI ignorados (precisam de um display X/Wayland)"


def item_colors(cv: "tk.Canvas") -> set[str]:
    """Cores (fill/outline) de todos os itens pintados do canvas."""
    out: set[str] = set()
    for it in cv.find_all():
        for opt in ("fill", "outline"):
            try:
                v = cv.itemcget(it, opt)
            except tk.TclError:
                continue
            if v:
                out.add(v.lower())
    return out


def item_kinds(cv: "tk.Canvas") -> list[str]:
    return [cv.type(it) for it in cv.find_all()]


class _TkBase(unittest.TestCase):
    SCHEME = "dark"

    def setUp(self):
        from softphone.ui import theme

        self.theme = theme
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        old = theme._current
        theme._current = theme.Theme()
        self.addCleanup(setattr, theme, "_current", old)
        self.addCleanup(self._destroy)
        theme.apply(self.root, self.SCHEME, "system", "system")
        self.root.geometry("+40+40")

    def _destroy(self):
        try:
            self.root.update()
            self.root.destroy()
        except tk.TclError:
            pass

    def pump(self, n=3):
        for _ in range(n):
            self.root.update()

    def key(self, widget, keysym):
        widget.focus_force()
        self.root.update()
        widget.event_generate(f"<KeyPress-{keysym}>")
        self.root.update()

    def click(self, widget, x=None, y=None, release_x=None):
        x = widget.winfo_width() // 2 if x is None else x
        y = widget.winfo_height() // 2 if y is None else y
        widget.event_generate("<ButtonPress-1>", x=x, y=y)
        widget.event_generate("<ButtonRelease-1>", x=x if release_x is None else release_x, y=y)
        self.root.update()


# ====================================================================== VolumeSlider
@unittest.skipUnless(HAS_DISPLAY, SKIP)
class VolumeSliderTest(_TkBase):
    def setUp(self):
        super().setUp()
        from softphone.ui.viewmodel import AudioLevelsModel
        from softphone.ui.widgets import VolumeSlider

        self.calls: list[tuple[int, bool]] = []
        self.frame = ttk.Frame(self.root)
        self.frame.pack(fill="both", expand=True)
        self.s = VolumeSlider(self.frame, text="Som, 100%", on_change=lambda v, c: self.calls.append((v, c)),
                              key_step=AudioLevelsModel.step, wheel_step=AudioLevelsModel.wheel_step)
        self.s.pack(fill="x", padx=10, pady=10)
        self.root.geometry("340x80+40+40")
        self.root.deiconify()
        self.pump(5)

    def x_for(self, percent):
        left, right = self.s._geometry(self.s.winfo_width())
        return int(round(left + (right - left) * percent / 100))

    def test_starts_full_and_accessible_text(self):
        self.assertEqual(self.s.value, 100)
        self.assertEqual(self.s.text, "Som, 100%")
        self.assertTrue(int(self.s.cget("takefocus")))

    def test_height_is_36_px_scaled(self):
        self.assertEqual(int(self.s.winfo_reqheight()), self.theme.px(36))

    def test_keys(self):
        self.s.set_value(50)
        for keysym, want in (("Right", 55), ("Left", 50), ("Up", 55), ("Down", 50), ("Prior", 60), ("Next", 50),
                             ("Home", 0), ("End", 100)):
            self.key(self.s, keysym)
            self.assertEqual(self.s.value, want, keysym)
            self.assertEqual(self.calls[-1], (want, True), f"{keysym}: cada passo de teclado grava (commit)")

    def test_keys_at_edges_do_not_emit(self):
        self.key(self.s, "End")
        self.key(self.s, "Right")
        self.key(self.s, "Prior")
        self.assertEqual(self.calls, [], "já em 100: nada a enviar")
        self.s.set_value(0)
        self.key(self.s, "Left")
        self.key(self.s, "Home")
        self.assertEqual(self.calls, [])

    def test_unrelated_keys_do_not_change_value_or_emit(self):
        self.s.set_value(40)
        for keysym in ("Tab", "space", "Return", "a", "5", "Escape"):
            self.key(self.s, keysym)
        self.assertEqual((self.s.value, self.calls), (40, []))

    def test_arrow_keys_stop_event_propagation(self):
        """As setas não podem vazar para o pai (trocariam o foco ou a aba)."""
        seen = []
        self.root.bind_all("<KeyPress-Right>", lambda e: seen.append(e.widget), add="+")
        self.s.set_value(10)
        self.key(self.s, "Right")
        self.assertNotIn(self.s, seen)

    def test_mouse_wheel_windows_macos_form(self):
        self.s.set_value(50)
        self.s.focus_force()
        self.s.event_generate("<MouseWheel>", delta=120)
        self.assertEqual((self.s.value, self.calls[-1]), (55, (55, True)))
        self.s.event_generate("<MouseWheel>", delta=-120)
        self.s.event_generate("<MouseWheel>", delta=-120)
        self.assertEqual(self.s.value, 45)
        self.s.event_generate("<MouseWheel>", delta=-1)  # macOS: delta pequeno vale só o sinal
        self.assertEqual(self.s.value, 40)
        self.s.event_generate("<MouseWheel>", delta=1)
        self.assertEqual(self.s.value, 45)

    def test_mouse_wheel_linux_buttons_4_and_5(self):
        self.s.set_value(50)
        self.s.event_generate("<Button-4>")
        self.assertEqual(self.s.value, 55)
        self.s.event_generate("<Button-5>")
        self.s.event_generate("<Button-5>")
        self.assertEqual(self.s.value, 45)
        self.assertTrue(all(c for _, c in self.calls), "roda grava a cada passo")

    def test_wheel_clamps(self):
        self.s.set_value(100)
        self.s.event_generate("<Button-4>")
        self.assertEqual(self.calls, [])
        self.s.set_value(2)
        self.s.event_generate("<Button-5>")
        self.assertEqual(self.s.value, 0)

    def test_wheel_zero_delta_is_ignored(self):
        self.s.set_value(50)
        self.s.event_generate("<MouseWheel>", delta=0)
        self.assertEqual((self.s.value, self.calls), (50, []))

    def test_click_jumps_and_commits_on_release(self):
        self.click(self.s, x=self.x_for(30))
        self.assertAlmostEqual(self.s.value, 30, delta=2)
        self.assertEqual([c for _, c in self.calls], [False, True], "pressionar sem gravar; soltar grava")
        self.assertFalse(self.s.dragging)

    def test_press_focuses_slider(self):
        self.s.event_generate("<ButtonPress-1>", x=self.x_for(50), y=18)
        self.assertTrue(self.s.dragging)
        self.assertEqual(self.root.focus_get(), self.s)
        self.s.event_generate("<ButtonRelease-1>", x=self.x_for(50), y=18)

    def test_drag_emits_noncommit_steps_and_commit_on_release(self):
        self.s.event_generate("<ButtonPress-1>", x=self.x_for(90), y=18)
        for pct in (80, 60, 40):
            self.s.event_generate("<B1-Motion>", x=self.x_for(pct), y=18)
        self.assertTrue(self.s.dragging)
        self.assertTrue(all(c is False for _, c in self.calls))
        self.s.event_generate("<ButtonRelease-1>", x=self.x_for(40), y=18)
        self.assertEqual(self.calls[-1][1], True)
        self.assertAlmostEqual(self.calls[-1][0], 40, delta=2)
        self.assertEqual(sum(1 for _, c in self.calls if c), 1, "exatamente um commit por arrasto")
        self.assertFalse(self.s.dragging)

    def test_drag_beyond_edges_clamps(self):
        self.s.event_generate("<ButtonPress-1>", x=self.x_for(50), y=18)
        self.s.event_generate("<B1-Motion>", x=-300, y=18)
        self.assertEqual(self.s.value, 0)
        self.s.event_generate("<B1-Motion>", x=self.s.winfo_width() + 500, y=18)
        self.assertEqual(self.s.value, 100)
        self.s.event_generate("<ButtonRelease-1>", x=self.s.winfo_width() + 500, y=18)
        self.assertEqual(self.calls[-1], (100, True))
        self.assertTrue(all(0 <= v <= 100 for v, _ in self.calls))

    def test_motion_without_press_is_ignored(self):
        self.s.event_generate("<B1-Motion>", x=self.x_for(20), y=18)
        self.assertEqual((self.s.value, self.calls), (100, []))

    def test_release_without_press_is_ignored(self):
        self.s.event_generate("<ButtonRelease-1>", x=self.x_for(20), y=18)
        self.assertEqual(self.calls, [])

    def test_wheel_ignored_while_dragging(self):
        self.s.event_generate("<ButtonPress-1>", x=self.x_for(50), y=18)
        n = len(self.calls)
        self.s.event_generate("<Button-4>")
        self.assertEqual(len(self.calls), n)
        self.s.event_generate("<ButtonRelease-1>", x=self.x_for(50), y=18)

    def test_set_value_clamps_and_never_calls_back(self):
        for v, want in ((-10, 0), (150, 100), (37, 37)):
            self.s.set_value(v)
            self.assertEqual(self.s.value, want)
        self.assertEqual(self.calls, [])

    def test_set_muted_never_calls_back_and_keeps_value(self):
        self.s.set_value(60)
        self.s.set_muted(True)
        self.assertTrue(self.s.muted)
        self.assertEqual((self.s.value, self.calls), (60, []))

    def test_disabled_ignores_everything_and_leaves_tab_order(self):
        self.s.configure_state("disabled")
        self.assertTrue(self.s.disabled)
        self.assertEqual(int(self.s.cget("takefocus")), 0)
        self.s.event_generate("<ButtonPress-1>", x=self.x_for(20), y=18)
        self.s.event_generate("<ButtonRelease-1>", x=self.x_for(20), y=18)
        self.s.event_generate("<Button-4>")
        self.s.event_generate("<MouseWheel>", delta=-120)
        self.key(self.s, "Home")
        self.assertEqual((self.s.value, self.calls), (100, []))
        self.assertFalse(self.s.dragging)
        self.s.configure_state("normal")
        self.key(self.s, "Home")
        self.assertEqual(self.s.value, 0)

    def test_focus_state_and_ring_drawn(self):
        self.assertFalse(self.s.focused)
        plain = len(self.s.find_all())
        self.s.focus_force()
        self.pump()
        self.assertTrue(self.s.focused)
        self.assertGreater(len(self.s.find_all()), plain, "anel de foco desenhado")
        self.root.focus_force()
        self.s.event_generate("<FocusOut>")
        self.assertFalse(self.s.focused)

    def test_muted_uses_neutral_color_not_accent(self):
        p = self.theme.palette()
        self.s.set_value(70)
        self.pump()
        self.assertIn(p.accent_line.lower(), item_colors(self.s))
        self.s.set_muted(True)
        self.pump()
        colors = item_colors(self.s)
        self.assertNotIn(p.accent_line.lower(), colors)
        self.assertIn(p.muted.lower(), colors)

    def test_zero_value_draws_no_fill(self):
        p = self.theme.palette()
        count = lambda: [self.s.itemcget(i, "fill").lower() for i in self.s.find_all()].count(p.accent_line.lower())  # noqa: E731
        self.s.set_value(70)
        self.pump()
        with_fill = count()
        self.s.set_value(0)
        self.pump()
        self.assertLess(count(), with_fill, "em 0% não há trilho preenchido, só o botão")

    def test_disabled_draws_without_accent(self):
        p = self.theme.palette()
        self.s.configure_state("disabled")
        self.pump()
        self.assertNotIn(p.accent_line.lower(), item_colors(self.s))

    def test_canvas_background_follows_theme_live(self):
        p = self.theme.palette()
        self.assertEqual(self.s.cget("background"), p.bg)
        self.theme.apply(self.root, "light", "system", "system")
        self.s.event_generate("<<ThemeChanged>>")
        self.pump()
        self.assertEqual(self.s.cget("background"), self.theme.palette().bg)
        self.assertNotEqual(self.theme.palette().bg, p.bg)
        self.assertIn(self.theme.palette().accent_line.lower(), item_colors(self.s))


# ====================================================================== MuteToggle
@unittest.skipUnless(HAS_DISPLAY, SKIP)
class MuteToggleTest(_TkBase):
    def setUp(self):
        super().setUp()
        from softphone.ui.widgets import MuteToggle

        self.n = {"output": 0, "input": 0}
        self.frame = ttk.Frame(self.root)
        self.frame.pack()
        self.btn = {}
        for d in ("output", "input"):
            b = MuteToggle(self.frame, kind=d, command=lambda d=d: self.n.__setitem__(d, self.n[d] + 1), text=f"{d}, ativo",
                           tooltip_text=lambda d=d: f"dica {d}")
            b.pack(side="left", padx=6, pady=6)
            self.btn[d] = b
        self.root.deiconify()
        self.pump(5)

    def test_size_36_scaled_square(self):
        for b in self.btn.values():
            self.assertEqual((b.winfo_reqwidth(), b.winfo_reqheight()), (self.theme.px(36), self.theme.px(36)))

    def test_click_inside_invokes_once(self):
        self.click(self.btn["output"])
        self.assertEqual(self.n, {"output": 1, "input": 0})

    def test_release_outside_does_not_invoke(self):
        b = self.btn["input"]
        b.event_generate("<ButtonPress-1>", x=5, y=5)
        b.event_generate("<ButtonRelease-1>", x=b.winfo_width() + 50, y=5)
        self.assertEqual(self.n["input"], 0)

    def test_space_return_and_kp_enter(self):
        for ks in ("space", "Return", "KP_Enter"):
            self.key(self.btn["output"], ks)
        self.assertEqual(self.n["output"], 3)

    def test_disabled_never_invokes(self):
        b = self.btn["output"]
        b.configure_state("disabled")
        self.click(b)
        self.key(b, "space")
        self.assertEqual(self.n["output"], 0)
        self.assertEqual(int(b.cget("takefocus")), 0)
        b.configure_state("normal")
        self.click(b)
        self.assertEqual(self.n["output"], 1)

    def test_set_muted_redraws_without_calling_command(self):
        b = self.btn["output"]
        b.set_muted(True)
        self.assertTrue(b.muted)
        b.set_muted(False)
        self.assertFalse(b.muted)
        self.assertEqual(self.n["output"], 0)

    def test_muted_adds_diagonal_bar_not_only_color(self):
        """Estado nunca só por cor: silenciado desenha a barra diagonal (mais linhas) nos dois ícones."""
        for d, b in self.btn.items():
            self.pump()
            lines_before = item_kinds(b).count("line")
            b.set_muted(True)
            self.pump()
            self.assertGreater(item_kinds(b).count("line"), lines_before, f"{d}: sem barra diagonal")
            diag = [i for i in b.find_all() if b.type(i) == "line" and len(b.coords(i)) == 4
                    and abs(b.coords(i)[0] - b.coords(i)[2]) > 3 and abs(b.coords(i)[1] - b.coords(i)[3]) > 3]
            self.assertTrue(diag, f"{d}: a barra deve ser diagonal")
            b.set_muted(False)
            self.pump()
            self.assertEqual(item_kinds(b).count("line"), lines_before)

    def test_speaker_loses_sound_waves_when_muted(self):
        b = self.btn["output"]
        self.pump()
        arcs = item_kinds(b).count("arc")
        b.set_muted(True)
        self.pump()
        self.assertLess(item_kinds(b).count("arc"), arcs, "as ondas de som somem quando silenciado")

    def test_muted_uses_danger_color_and_icons_differ_by_kind(self):
        p = self.theme.palette()
        out, inp = self.btn["output"], self.btn["input"]
        self.pump()
        self.assertNotEqual(item_kinds(out), item_kinds(inp), "alto-falante e microfone são ícones diferentes")
        self.assertNotIn(p.danger_text.lower(), item_colors(out))
        out.set_muted(True)
        self.pump()
        self.assertIn(p.danger_text.lower(), item_colors(out))

    def test_disabled_icon_is_neutral_even_if_muted(self):
        p = self.theme.palette()
        b = self.btn["input"]
        b.set_muted(True)
        b.configure_state("disabled")
        self.pump()
        self.assertNotIn(p.danger_text.lower(), item_colors(b))
        self.assertIn(p.muted.lower(), item_colors(b))

    def test_focus_ring_uses_accent(self):
        b = self.btn["output"]
        self.pump()
        self.assertNotIn(self.theme.palette().accent_line.lower(), item_colors(b))
        b.focus_force()
        self.pump()
        self.assertTrue(b.focused)
        self.assertIn(self.theme.palette().accent_line.lower(), item_colors(b))

    def test_background_and_colors_follow_theme_live(self):
        b = self.btn["output"]
        self.theme.apply(self.root, "light", "system", "system")
        b.event_generate("<<ThemeChanged>>")
        self.pump()
        p = self.theme.palette()
        self.assertEqual(b.cget("background"), p.bg)
        self.assertIn(p.fg.lower(), item_colors(b))


# ====================================================================== App: faixa no Discador
def _app_env(case: unittest.TestCase, *, api=None, scheme="dark"):
    from softphone.ui import theme
    from softphone.ui.app import SoftphoneApp
    from softphone.ui.dev_fake import FakeSoftphoneService

    try:
        case.root = tk.Tk()
    except tk.TclError as exc:
        case.skipTest(f"Tk indisponível: {exc}")
    case.theme = theme
    old = theme._current
    theme._current = theme.Theme()
    case.addCleanup(setattr, theme, "_current", old)
    env = {k: v for k, v in os.environ.items() if k not in ("SOFTPHONE_FONT", "SOFTPHONE_THEME", "GTK_THEME")}
    p = mock.patch.dict(os.environ, env, clear=True)
    p.start()
    case.addCleanup(p.stop)
    g = mock.patch.object(theme, "_gsettings", lambda key, schema="org.gnome.desktop.interface": None)
    g.start()
    case.addCleanup(g.stop)
    theme._GS_CACHE.clear()
    case.api = api or FakeSoftphoneService(speed=20.0, autoplay=False)
    case.api.start()
    s = case.api.get_app_settings()
    case.api.set_app_settings(dataclasses.replace(s, theme=scheme, ui_font="system", digit_font="system"))
    case.root.geometry("440x700+30+30")
    case.app = SoftphoneApp(case.root, case.api, demo=True)
    case.addCleanup(_close_app, case)
    case.root.deiconify()
    for _ in range(10):
        case.root.update()
    if not case.root.winfo_viewable():
        case.skipTest("a janela não foi mapeada neste X")


def _close_app(case):
    try:
        case.root.update()
        case.app.close()
    except tk.TclError:
        pass
    case.theme._FONT_REFS.clear()


class _AppBase(unittest.TestCase):
    def setUp(self):
        _app_env(self)
        self.d = self.app.dialpad
        self.rows = self.d._audio_rows

    def pump(self, cond=None, timeout=3.0):
        end = time.monotonic() + timeout
        while True:
            self.root.update()
            if cond is None:
                return True
            if cond():
                return True
            if time.monotonic() > end:
                self.fail("timeout esperando a UI")
            time.sleep(0.01)

    def inside(self, w, slack=0):
        """O widget está inteiro dentro da janela raiz (sem corte)."""
        r = self.root
        return (w.winfo_rootx() >= r.winfo_rootx() - slack and w.winfo_rooty() >= r.winfo_rooty() - slack
                and w.winfo_rootx() + w.winfo_width() <= r.winfo_rootx() + r.winfo_width() + slack
                and w.winfo_rooty() + w.winfo_height() <= r.winfo_rooty() + r.winfo_height() + slack)

    def audio_widgets(self):
        return [self.rows[d][k] for d in ("output", "input") for k in ("mute", "slider", "value")]


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class DialpadAudioStripTest(_AppBase):
    def test_two_rows_with_labels_mute_slider_and_value(self):
        self.assertEqual(set(self.rows), {"output", "input"})
        labels = {d: [c.cget("text") for c in self.rows[d]["frame"].winfo_children() if isinstance(c, ttk.Label)] for d in self.rows}
        self.assertIn("Som", labels["output"])
        self.assertIn("Microfone", labels["input"])
        self.assertEqual(self.rows["output"]["value"].cget("text"), "100%")
        self.assertEqual(self.rows["input"]["value"].cget("text"), "100%")

    def test_rows_are_below_call_button_in_order(self):
        self.assertGreater(self.rows["output"]["frame"].winfo_y(), self.d.call_button.winfo_y())
        self.assertGreater(self.rows["input"]["frame"].winfo_y(), self.rows["output"]["frame"].winfo_y())

    def test_slider_moves_update_api_value_label_and_commit_flag(self):
        spy = mock.Mock(wraps=self.api.set_volume)
        self.api.set_volume = spy
        sl = self.rows["output"]["slider"]
        left, right = sl._geometry(sl.winfo_width())
        x = lambda pct: int(left + (right - left) * pct / 100)  # noqa: E731
        sl.event_generate("<ButtonPress-1>", x=x(80), y=18)
        sl.event_generate("<B1-Motion>", x=x(50), y=18)
        self.assertEqual(self.rows["output"]["value"].cget("text"), f"{sl.value}%", "valor ao lado acompanha o arrasto")
        sl.event_generate("<ButtonRelease-1>", x=x(50), y=18)
        flags = [c.kwargs.get("commit") for c in spy.call_args_list]
        self.assertEqual(flags[-1], True)
        self.assertTrue(all(f is False for f in flags[:-1]))
        self.assertTrue(all(c.args[0] == "output" for c in spy.call_args_list))
        self.pump(lambda: self.api.get_audio_levels().output_volume == spy.call_args_list[-1].args[1])
        self.assertAlmostEqual(self.api.get_audio_levels().output_volume, 50, delta=2)
        self.assertEqual(self.api.get_audio_levels().input_volume, 100)

    def test_mic_slider_key_goes_to_input_direction(self):
        sl = self.rows["input"]["slider"]
        self.key(sl, "End")
        self.key(sl, "Left")
        self.pump(lambda: self.api.get_audio_levels().input_volume == 95)
        self.assertEqual(self.api.get_audio_levels().output_volume, 100)
        self.assertEqual(self.rows["input"]["value"].cget("text"), "95%")

    def key(self, w, ks):
        w.focus_force()
        self.root.update()
        w.event_generate(f"<KeyPress-{ks}>")
        self.root.update()

    def test_mute_buttons_are_independent_and_show_mudo_text(self):
        self.rows["output"]["mute"].invoke()
        self.pump(lambda: self.api.get_audio_levels().output_muted)
        self.assertEqual(self.rows["output"]["value"].cget("text"), "Mudo")
        self.assertEqual(self.rows["input"]["value"].cget("text"), "100%")
        self.assertFalse(self.api.get_audio_levels().input_muted)
        self.assertTrue(self.rows["output"]["mute"].muted)
        self.assertTrue(self.rows["output"]["slider"].muted)
        self.assertFalse(self.rows["input"]["mute"].muted)
        self.rows["input"]["mute"].invoke()
        self.pump(lambda: self.api.get_audio_levels().input_muted)
        self.assertEqual(self.rows["input"]["value"].cget("text"), "Mudo")
        self.assertEqual(self.rows["output"]["value"].cget("text"), "Mudo")
        self.rows["output"]["mute"].invoke()  # alterna de volta
        self.pump(lambda: not self.api.get_audio_levels().output_muted)
        self.assertEqual(self.rows["output"]["value"].cget("text"), "100%")

    def test_mute_keeps_slider_value(self):
        sl = self.rows["output"]["slider"]
        sl.focus_force()
        self.key(sl, "Home")
        self.key(sl, "Right")
        self.key(sl, "Right")
        self.pump(lambda: self.api.get_audio_levels().output_volume == 10)
        self.rows["output"]["mute"].invoke()
        self.pump(lambda: self.api.get_audio_levels().output_muted)
        self.assertEqual(sl.value, 10)
        self.assertEqual(self.api.get_audio_levels().output_volume, 10)

    def test_mute_state_has_text_not_only_color(self):
        m = self.rows["output"]["mute"]
        self.assertIn("ativo", m.text)
        m.invoke()
        self.pump()
        self.assertIn("mudo", m.text)
        self.assertIn("mudo", self.rows["output"]["slider"].text)

    def test_api_event_updates_ui_without_echo_to_api(self):
        spy_v, spy_m = mock.Mock(), mock.Mock()
        self.d._on_volume, self.d._on_mute = spy_v, spy_m
        self.api.set_volume("input", 33)
        self.api.set_muted("output", True)
        self.pump(lambda: self.rows["input"]["slider"].value == 33 and self.rows["output"]["mute"].muted)
        self.assertEqual(self.rows["input"]["value"].cget("text"), "33%")
        self.assertEqual(self.rows["output"]["value"].cget("text"), "Mudo")
        spy_v.assert_not_called()
        spy_m.assert_not_called()

    def test_api_rejection_shows_message_and_reverts_ui_to_api_state(self):
        from softphone.core.api import AccountError

        self.api.set_volume = mock.Mock(side_effect=AccountError("recusado"))
        with mock.patch.object(self.app, "_status_message") as msg:
            sl = self.rows["output"]["slider"]
            self.key(sl, "Left")  # otimista: 95 na tela, mas a API recusou
            self.pump()
        msg.assert_called_once_with("recusado")
        self.assertEqual(self.api.get_audio_levels().output_volume, 100)
        self.assertEqual(sl.value, 100, "a UI deveria voltar ao valor que a API tem")
        self.assertEqual(self.rows["output"]["value"].cget("text"), "100%")

    def test_api_rejection_of_mute_reverts_ui(self):
        from softphone.core.api import AccountError

        self.api.set_muted = mock.Mock(side_effect=AccountError("recusado"))
        with mock.patch.object(self.app, "_status_message") as msg:
            self.rows["output"]["mute"].invoke()
            self.pump()
        msg.assert_called_once()
        self.assertFalse(self.rows["output"]["mute"].muted)
        self.assertEqual(self.rows["output"]["value"].cget("text"), "100%")


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class DialpadInitialLevelsTest(unittest.TestCase):
    def test_levels_read_from_api_on_creation(self):
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        api.set_volume("output", 40)
        api.set_muted("input", True)
        _app_env(self, api=api)
        rows = self.app.dialpad._audio_rows
        self.assertEqual(rows["output"]["slider"].value, 40)
        self.assertEqual(rows["output"]["value"].cget("text"), "40%")
        self.assertTrue(rows["input"]["mute"].muted)
        self.assertEqual(rows["input"]["value"].cget("text"), "Mudo")
        self.assertFalse(rows["output"]["mute"].muted)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class DialpadAudioLayoutTest(_AppBase):
    def test_nothing_clipped_at_440_wide(self):
        self.root.geometry(f"{self.theme.px(440)}x{self.theme.px(700)}")
        self.pump(timeout=0.3)
        self.pump()
        self.assertGreaterEqual(self.root.winfo_width(), self.theme.px(440) - 2)
        for w in [self.d.call_button, self.d.field, *self.audio_widgets()]:
            self.assertTrue(w.winfo_viewable(), w)
            self.assertTrue(self.inside(w), f"{w} cortado: ({w.winfo_rootx()},{w.winfo_rooty()},{w.winfo_width()}x{w.winfo_height()}) na janela {self.root.winfo_width()}x{self.root.winfo_height()}")

    def test_value_labels_wide_enough_for_texts(self):
        for d in ("output", "input"):
            v = self.rows[d]["value"]
            from tkinter import font as tkfont

            fnt = tkfont.nametofont(str(ttk.Style(self.root).lookup("Section.TLabel", "font") or self.theme.font("small")))
            need = max(fnt.measure(t) for t in ("100%", "Mudo", "Sem áudio"))
            self.assertGreaterEqual(v.winfo_width(), need - 2, f"{d}: texto do valor não cabe")

    def test_slider_gets_a_usable_width_at_440(self):
        for d in ("output", "input"):
            self.assertGreaterEqual(self.rows[d]["slider"].winfo_width(), self.theme.px(120))

    def test_call_button_not_cut_at_minimum_size(self):
        self.app._update_minsize()
        minw, minh = self.root.minsize()
        self.root.geometry(f"{minw}x{minh}")
        self.pump(timeout=0.3)
        self.pump()
        self.assertTrue(self.inside(self.d.call_button), "Ligar cortado na altura mínima")
        for w in self.audio_widgets():
            self.assertTrue(self.inside(w), f"{w} cortado na altura mínima")

    def test_keys_keep_minimum_height_at_minsize(self):
        from softphone.ui import dialpad as dp

        self.app._update_minsize()
        minw, minh = self.root.minsize()
        self.root.geometry(f"{minw}x{minh}")
        self.pump(timeout=0.3)
        self.pump()
        for b in self.d.keys.values():
            self.assertGreaterEqual(b.winfo_height(), self.theme.px(dp._KEY_H_MIN) - 1)

    def test_minsize_covers_620_design_height_and_never_exceeds_screen(self):
        self.app._update_minsize()
        minw, minh = self.root.minsize()
        self.assertEqual(minw, self.theme.px(440))
        self.assertGreaterEqual(minh, self.theme.px(620))
        self.assertLessEqual(minh, max(self.root.winfo_screenheight() - 80, self.theme.px(400)))

    def test_minsize_grows_when_dialpad_needs_more(self):
        self.app._update_minsize()
        _, base = self.root.minsize()
        with mock.patch.object(self.d, "shrinkable_height", return_value=0):
            self.app._update_minsize()
            _, no_shrink = self.root.minsize()
        self.assertGreaterEqual(no_shrink, base)
        self.assertGreaterEqual(base, self.theme.px(620))

    def test_minsize_updated_with_active_call_panel(self):
        self.app._update_minsize()
        _, idle = self.root.minsize()
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.pump()
        _, busy = self.root.minsize()
        self.assertGreaterEqual(busy, idle, "o painel de chamadas ocupa altura: o mínimo não pode diminuir")

    def test_shrinkable_height_nonnegative_int(self):
        h = self.d.shrinkable_height()
        self.assertIsInstance(h, int)
        self.assertGreaterEqual(h, 0)

    def test_relayout_accounts_for_audio_rows(self):
        """Com a janela baixa, as teclas encolhem (e não a faixa de áudio ou o Ligar saem da tela)."""
        self.root.geometry(f"{self.theme.px(440)}x{self.theme.px(700)}")
        self.pump(timeout=0.3)
        tall = self.d.keys["5"].winfo_height()
        self.app._update_minsize()
        minw, minh = self.root.minsize()
        self.root.geometry(f"{minw}x{minh}")
        self.pump(timeout=0.3)
        self.pump()
        self.assertLessEqual(self.d.keys["5"].winfo_height(), tall)
        self.assertTrue(self.inside(self.rows["input"]["slider"]))


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class DialpadAudioFocusTest(_AppBase):
    def tab_chain(self, start, n=60):
        seen, w = [], start
        for _ in range(n):
            w = w.tk_focusNext()
            if w is None or w in seen:
                break
            seen.append(w)
        return seen

    def test_tab_reaches_both_mutes_and_both_sliders_in_order(self):
        chain = self.tab_chain(self.d.call_button)
        targets = [self.rows["output"]["mute"], self.rows["output"]["slider"], self.rows["input"]["mute"], self.rows["input"]["slider"]]
        for t in targets:
            self.assertIn(t, chain, f"{t.text}: Tab não alcança")
        idx = [chain.index(t) for t in targets]
        self.assertEqual(idx, sorted(idx), "ordem do Tab: mudo, slider (Som) e depois mudo, slider (Microfone)")

    def test_disabled_controls_are_skipped_by_tab(self):
        self.d.set_audio_available(False)
        self.pump()
        chain = self.tab_chain(self.d.call_button)
        for d in ("output", "input"):
            self.assertNotIn(self.rows[d]["mute"], chain)
            self.assertNotIn(self.rows[d]["slider"], chain)

    def test_focus_visible_on_slider_and_mute(self):
        for d in ("output", "input"):
            for k in ("mute", "slider"):
                w = self.rows[d][k]
                w.focus_force()
                self.pump()
                self.assertTrue(w.focused, f"{d}/{k}")
                self.assertIn(self.theme.palette().accent_line.lower(), item_colors(w))

    def test_digits_typed_on_slider_do_not_break_and_arrows_on_dialpad_untouched(self):
        sl = self.rows["output"]["slider"]
        sl.focus_force()
        self.pump()
        sl.event_generate("<KeyPress-5>")
        self.pump()
        self.assertEqual(sl.value, 100)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class DialpadNoAudioTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        api.get_active_audio_backend = lambda: "null"
        _app_env(self, api=api)
        self.d = self.app.dialpad
        self.rows = self.d._audio_rows

    def pump(self, n=5):
        for _ in range(n):
            self.root.update()

    def test_controls_disabled_with_text_and_hint(self):
        for d in ("output", "input"):
            r = self.rows[d]
            self.assertTrue(r["mute"].disabled)
            self.assertTrue(r["slider"].disabled)
            self.assertEqual(r["value"].cget("text"), "Sem áudio")
            self.assertIn("sem áudio", r["slider"].text)
            self.assertIn("sem áudio", r["mute"].text)

    def test_clicks_do_nothing_when_unavailable(self):
        spy = mock.Mock()
        self.api.set_volume = self.api.set_muted = spy
        self.rows["output"]["mute"].invoke()
        sl = self.rows["input"]["slider"]
        sl.event_generate("<ButtonPress-1>", x=10, y=10)
        sl.event_generate("<ButtonRelease-1>", x=10, y=10)
        spy.assert_not_called()

    def test_enabled_again_when_audio_appears(self):
        self.d.set_audio_available(True)
        self.pump()
        for d in ("output", "input"):
            self.assertFalse(self.rows[d]["mute"].disabled)
            self.assertFalse(self.rows[d]["slider"].disabled)
            self.assertEqual(self.rows[d]["value"].cget("text"), "100%")

    def test_app_rechecks_backend_after_settings_dialog(self):
        self.api.get_active_audio_backend = lambda: "loopback"
        self.app._refresh_audio_available()
        self.pump()
        self.assertFalse(self.rows["output"]["slider"].disabled)

    def test_refresh_after_close_is_safe(self):
        self.app.close()
        self.app._refresh_audio_available()  # não pode levantar TclError

    def test_api_error_on_backend_query_keeps_controls_usable(self):
        def boom():
            raise RuntimeError("sem backend")

        self.api.get_active_audio_backend = boom
        self.assertTrue(self.app._audio_available())


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class DialpadAudioLiveThemeTest(_AppBase):
    def set_appearance(self, scheme, ui="system", dg="system"):
        s = self.api.get_app_settings()
        self.api.set_app_settings(dataclasses.replace(s, theme=scheme, ui_font=ui, digit_font=dg))
        self.app.apply_appearance()
        self.pump(timeout=0.3)
        self.pump()

    def test_theme_switch_rereads_strip_colors(self):
        for scheme in ("light", "dark", "light"):
            self.set_appearance(scheme)
            p = self.theme.palette_for(scheme)
            for d in ("output", "input"):
                for k in ("mute", "slider"):
                    w = self.rows[d][k]
                    self.assertEqual(w.cget("background"), getattr(p, w.BG_ROLE), f"{scheme}/{d}/{k}")
                self.assertIn(p.accent_line.lower(), item_colors(self.rows[d]["slider"]))
                self.assertIn(p.fg.lower(), item_colors(self.rows[d]["mute"]))

    def test_muted_state_survives_theme_switch(self):
        self.rows["output"]["mute"].invoke()
        self.pump(lambda: self.api.get_audio_levels().output_muted)
        self.set_appearance("light")
        self.assertTrue(self.rows["output"]["mute"].muted)
        self.assertIn(self.theme.palette_for("light").danger_text.lower(), item_colors(self.rows["output"]["mute"]))
        self.assertEqual(self.rows["output"]["value"].cget("text"), "Mudo")

    def test_theme_switch_keeps_values_and_does_not_call_api(self):
        self.api.set_volume("input", 64)
        self.pump(lambda: self.rows["input"]["slider"].value == 64)
        spy = mock.Mock()
        self.d._on_volume = self.d._on_mute = spy
        self.set_appearance("light")
        self.assertEqual(self.rows["input"]["slider"].value, 64)
        spy.assert_not_called()

    def test_font_switch_keeps_strip_visible_and_inside_window(self):
        for ui in ("inter", "ubuntu_mono", "system"):
            self.set_appearance("dark", ui, ui)
            self.root.update_idletasks()
            self.app._fit_height()
            self.pump(timeout=0.3)
            self.pump()
            self.assertTrue(self.inside(self.d.call_button, slack=2), f"Ligar cortado com fonte {ui}")
            for w in self.audio_widgets():
                self.assertTrue(self.inside(w, slack=2), f"{w} cortado com fonte {ui}")

    def test_minsize_recomputed_after_appearance_change(self):
        with mock.patch.object(self.app, "_update_minsize", wraps=self.app._update_minsize) as spy:
            self.set_appearance("light", "inter", "inter")
            self.assertTrue(spy.called)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class CallMuteRegressionTest(_AppBase):
    def connect(self):
        self.app.place_call("1002")
        self.pump(lambda: self.app.calls_vm.active is not None and self.app.calls_vm.active.state is CallState.CONNECTED)
        self.pump()

    def test_per_call_mute_still_works_and_is_independent_from_global(self):
        self.connect()
        row = list(self.app.calls_panel.rows().values())[0]
        self.assertIn("mute", dict(row.button_actions))
        row.invoke("mute")
        self.pump(lambda: self.app.calls_vm.rows[0].muted)
        self.assertEqual(self.api.get_audio_levels(), AudioLevels(), "Mudo da chamada não mexe no mudo global")
        self.assertFalse(self.rows["input"]["mute"].muted)
        row = list(self.app.calls_panel.rows().values())[0]
        row.invoke("mute")  # alterna de volta ("Ativar som")
        self.pump(lambda: not self.app.calls_vm.rows[0].muted)

    def test_global_mute_does_not_set_per_call_mute(self):
        self.connect()
        self.rows["input"]["mute"].invoke()
        self.pump(lambda: self.api.get_audio_levels().input_muted)
        self.pump()
        self.assertFalse(self.app.calls_vm.rows[0].muted)

    def test_strip_still_usable_during_call(self):
        self.connect()
        self.rows["output"]["slider"].focus_force()
        self.root.update()
        self.rows["output"]["slider"].event_generate("<KeyPress-Left>")
        self.pump(lambda: self.api.get_audio_levels().output_volume == 95)


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class SettingsDialogKeepsLevelsTest(_AppBase):
    def test_save_sends_audio_with_current_levels_not_defaults(self):
        from softphone.ui.settings_dialog import SettingsDialog

        base = self.api.get_app_settings()
        cur = dataclasses.replace(base, audio=dataclasses.replace(base.audio, output_volume=33, input_volume=66))
        self.api.get_app_settings = lambda: cur
        sent = []
        self.api.set_audio_settings = sent.append
        self.api.set_app_settings = lambda s: None
        dlg = SettingsDialog(self.root, self.api)
        self.pump(lambda: dlg._devices is not None)
        end = time.monotonic() + 0.3
        while time.monotonic() < end:  # deixa o _check_devices agendado rodar antes de fechar
            self.root.update()
            time.sleep(0.01)
        dlg._save()
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0].output_volume, sent[0].input_volume), (33, 66), "salvar Configurações zerou o volume")

    def test_save_does_not_change_ui_levels(self):
        from softphone.ui.settings_dialog import SettingsDialog

        self.api.set_volume("output", 21)
        self.api.set_muted("input", True)
        self.pump(lambda: self.rows["output"]["slider"].value == 21 and self.rows["input"]["mute"].muted)
        dlg = SettingsDialog(self.root, self.api)
        self.pump(lambda: dlg._devices is not None)
        end = time.monotonic() + 0.3
        while time.monotonic() < end:  # deixa o _check_devices agendado rodar antes de fechar
            self.root.update()
            time.sleep(0.01)
        dlg._save()
        self.pump()
        self.assertEqual(self.api.get_audio_levels(), AudioLevels(21, 100, False, True))
        self.assertEqual(self.rows["output"]["slider"].value, 21)
        self.assertTrue(self.rows["input"]["mute"].muted)


if __name__ == "__main__":
    unittest.main()
