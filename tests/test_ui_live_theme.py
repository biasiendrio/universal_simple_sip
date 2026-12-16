"""Tema e fontes ao vivo (spec 2026-12-16-tema-fonte-ao-vivo): ``theme.apply``/``reapply`` repetidos no mesmo Tk,
widgets que seguem a paleta e ``SoftphoneApp.apply_appearance``. Precisa de DISPLAY; sem ele, tudo é pulado.

Nada de rede nem de áudio: ``FakeSoftphoneService`` em memória. ``theme._gsettings`` é trocado por um falso para não
chamar o ``gsettings`` real (lento e dependente da máquina). Não testa pixels: só cores/fontes configuradas.
"""

from __future__ import annotations

import dataclasses
import gc
import os
import time
import unittest
from unittest import mock

try:
    import tkinter as tk
    from tkinter import font as tkfont
    from tkinter import ttk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]
    tkfont = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None
SKIP = "sem DISPLAY/Tk: testes de tema ao vivo ignorados"
SF_FONTS = ("SfBase", "SfBold", "SfSmall", "SfSmallBold", "SfTitle", "SfBig", "SfKey", "SfDial", "SfMono")


def _gs_factory(scaling: str | None = None):
    def fake(key: str, schema: str = "org.gnome.desktop.interface"):
        return scaling if key == "text-scaling-factor" else None

    return fake


class _LiveBase(unittest.TestCase):
    SHOW = False  # ``True``: janela principal mapeada (o Tk descarta eventos virtuais para widgets não mapeados)

    def setUp(self):
        from softphone.ui import theme

        self.theme = theme
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root.withdraw()
        self.addCleanup(self._destroy)
        if self.SHOW:
            self.root.deiconify()
            self.root.update()
            if not self.root.winfo_viewable():
                self.skipTest("a janela não foi mapeada neste X")
        old_current = theme._current
        theme._current = theme.Theme()  # estado limpo: ``fonts_ready`` de um Tk anterior não vale neste
        self.addCleanup(setattr, theme, "_current", old_current)
        theme._WARNED_FONTS.clear()
        env = {k: v for k, v in os.environ.items() if k not in ("SOFTPHONE_FONT", "SOFTPHONE_THEME", "GTK_THEME")}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self._original_gsettings = theme._gsettings  # o real (com cache), para os testes que observam ``_gsettings_run``
        g = mock.patch.object(theme, "_gsettings", _gs_factory())
        g.start()
        self.addCleanup(g.stop)
        theme._GS_CACHE.clear()

    def _destroy(self):
        try:
            self.root.update()  # esvazia os ``after idle`` do ttk (ttk::ThemeChanged) antes de destruir
        except tk.TclError:
            pass
        self.theme._FONT_REFS.clear()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def pump(self, n: int = 3):
        for _ in range(n):
            self.root.update()

    def pal(self, scheme):
        return self.theme.palette_for(scheme)

    def actual(self, kind, opt="family"):
        return tkfont.nametofont(self.theme.font(kind), root=self.root).actual(opt)

    def font_names(self):
        return set(tkfont.names(self.root))


# ---------------------------------------------------------------- apply/reapply sem janela
@unittest.skipUnless(HAS_DISPLAY, SKIP)
class ApplyIdempotentTest(_LiveBase):
    def test_apply_three_times_same_tk_no_tclerror_and_fonts_stable(self):
        th = self.theme
        th.apply(self.root, "dark", "inter", "jetbrains_mono")
        refs = dict(th._FONT_REFS)
        self.assertTrue(set(SF_FONTS) <= set(refs))
        for scheme, ui, dg in (("light", "system", "system"), ("dark", "ubuntu_mono", "inter")):
            th.apply(self.root, scheme, ui, dg)  # não pode levantar TclError
            gc.collect()
            self.assertTrue(set(SF_FONTS) <= self.font_names(), "fonte Sf* sumiu do Tcl")
            for name in SF_FONTS:
                self.assertIs(th._FONT_REFS[name], refs[name], f"{name} foi recriado em vez de reconfigurado")
        for kind in ("base", "bold", "small", "title", "big", "key", "dial", "mono"):
            self.assertTrue(self.actual(kind))  # todas continuam resolvíveis

    def test_font_survives_garbage_collection_after_repeated_apply(self):
        for _ in range(3):
            self.theme.apply(self.root, "dark", "inter", "jetbrains_mono")
        gc.collect()
        self.assertTrue(set(SF_FONTS) <= self.font_names())
        self.assertTrue(self.actual("base"))

    def test_named_font_reconfigures_existing_font_object(self):
        th = self.theme
        a = th._named_font(self.root, "SfBase", family="Helvetica", size=10)
        b = th._named_font(self.root, "SfBase", family="Helvetica", size=14)
        self.assertIs(a, b)
        self.assertEqual(int(b.cget("size")), 14)
        self.assertIn("SfBase", self.font_names())

    def test_named_font_recovers_when_tcl_font_was_deleted_behind_our_back(self):
        th = self.theme
        th._named_font(self.root, "SfBase", family="Helvetica", size=10)
        self.root.tk.call("font", "delete", "SfBase")
        f = th._named_font(self.root, "SfBase", family="Helvetica", size=12)  # cai no caminho antigo, sem exceção
        self.assertEqual(int(f.cget("size")), 12)
        self.assertIn("SfBase", self.font_names())

    def test_fonts_change_when_family_choice_changes(self):
        th = self.theme
        th.load_bundled_fonts()
        fams = set(tkfont.families(self.root))
        if not {"Inter", "JetBrains Mono"} <= fams:
            self.skipTest("Tk sem as famílias embutidas listadas (sem Xft/fontconfig)")
        th.apply(self.root, "dark", "inter", "jetbrains_mono")
        self.assertEqual((self.actual("base"), self.actual("dial"), self.actual("key")), ("Inter", "JetBrains Mono", "JetBrains Mono"))
        th.apply(self.root, "dark", "jetbrains_mono", "inter")
        self.assertEqual((self.actual("base"), self.actual("dial"), self.actual("key")), ("JetBrains Mono", "Inter", "Inter"))

    def test_bundled_fonts_loaded_once_per_process(self):
        th = self.theme
        with mock.patch.object(th, "_BUNDLED_LOADED", False), mock.patch.object(th, "load_bundled_fonts") as load:
            th.apply(self.root, "dark", "inter", "inter")
            th.apply(self.root, "light", "system", "system")
            th.apply(self.root, "dark", "inter", "inter")
        self.assertEqual(load.call_count, 1)

    def test_gsettings_queried_once_per_key_between_applies(self):
        th = self.theme
        calls = []
        with mock.patch.object(th, "_gsettings", self._original_gsettings), \
                mock.patch.object(th, "_gsettings_run", side_effect=lambda key, schema: calls.append(key)):
            th._GS_CACHE.clear()
            th.apply(self.root, "dark", "system", "system")
            th.apply(self.root, "light", "system", "system")
        self.assertTrue(calls)
        self.assertEqual(len(calls), len(set(calls)), f"gsettings consultado mais de 1x por chave: {calls}")

    def test_reapply_identical_returns_false_and_changes_nothing(self):
        th = self.theme
        self.assertTrue(th.reapply(self.root, "dark", "inter", "jetbrains_mono"))
        refs = dict(th._FONT_REFS)
        with mock.patch.object(th, "apply") as ap, mock.patch.object(th, "_restyle_native") as rs:
            self.assertFalse(th.reapply(self.root, "dark", "inter", "jetbrains_mono"))
            self.assertFalse(th.reapply(self.root, "dark", "inter", "jetbrains_mono"))
        ap.assert_not_called()
        rs.assert_not_called()
        self.assertEqual(th._FONT_REFS, refs)

    def test_reapply_each_axis_returns_true(self):
        th = self.theme
        th.reapply(self.root, "dark", "inter", "inter")
        for args in (("light", "inter", "inter"), ("light", "system", "inter"), ("light", "system", "system"), ("dark", "system", "system")):
            with self.subTest(args=args):
                self.assertTrue(th.reapply(self.root, *args))
                self.assertEqual(th.current().key, args)
                self.assertEqual(th.palette(), th.palette_for(args[0]))

    def test_reapply_first_call_on_fresh_theme_applies(self):
        # ``fonts_ready`` falso (nunca houve apply): mesmo que a chave coincida, aplica
        self.assertFalse(self.theme.current().fonts_ready)
        self.assertTrue(self.theme.reapply(self.root, self.theme.LIGHT, "system", "system"))
        self.assertTrue(self.theme.current().fonts_ready)

    def test_reapply_invalid_choice_does_not_raise(self):
        self.assertTrue(self.theme.reapply(self.root, "dark", "fonte-que-nao-existe", "tambem-nao"))
        self.assertTrue(self.actual("base"))

    def test_theme_key_is_effective_scheme_and_fonts(self):
        th = self.theme
        t = th.Theme(th.DARK)
        t.ui_font, t.digit_font = "inter", "ubuntu_mono"
        self.assertEqual(t.key, ("dark", "inter", "ubuntu_mono"))

    def test_reapply_generates_theme_changed_on_every_widget(self):
        th = self.theme
        th.apply(self.root, "dark", "system", "system")
        got = []
        frame = ttk.Frame(self.root)
        frame.pack()
        lab = ttk.Label(frame, text="x")
        lab.pack()
        for w in (self.root, frame, lab):
            w.bind("<<ThemeChanged>>", lambda e, w=w: got.append(str(w)), add="+")
        self.assertTrue(th.reapply(self.root, "light", "system", "system"))
        self.pump()
        self.assertTrue({str(frame), str(lab)} <= set(got), got)

    def test_reapply_clears_gsettings_cache(self):
        self.theme._GS_CACHE[("x", "y")] = "velho"
        self.theme.reapply(self.root, "dark", "system", "system")
        self.assertNotIn(("x", "y"), self.theme._GS_CACHE)

    def test_restyle_tolerates_destroyed_and_broken_widgets(self):
        th = self.theme
        th.apply(self.root, "dark", "system", "system")
        top = tk.Toplevel(self.root)
        m = tk.Menu(top)
        top.destroy()  # filhos já mortos: a passada não pode explodir
        self.assertTrue(th.reapply(self.root, "light", "system", "system"))
        del m


# ---------------------------------------------------------------- modo "Sistema"
@unittest.skipUnless(HAS_DISPLAY, SKIP)
class SystemModeTest(_LiveBase):
    def test_system_mode_follows_detect_scheme_each_time(self):
        th = self.theme
        with mock.patch.object(th, "detect_scheme", return_value="dark") as det:
            self.assertTrue(th.reapply(self.root, "system", "system", "system"))
            self.assertEqual(th.current().scheme, "dark")
            self.assertFalse(th.reapply(self.root, "system", "system", "system"))  # sistema não mudou
        with mock.patch.object(th, "detect_scheme", return_value="light"):
            self.assertTrue(th.reapply(self.root, "system", "system", "system"))  # mudou -> reavaliado
            self.assertEqual(th.current().scheme, "light")
            self.assertEqual(th.palette(), th.LIGHT_PALETTE)
        self.assertGreaterEqual(det.call_count, 2)

    def test_none_is_system_mode_too(self):
        th = self.theme
        with mock.patch.object(th, "detect_scheme", return_value="dark"):
            self.assertTrue(th.reapply(self.root, None, "system", "system"))
        self.assertEqual(th.current().scheme, "dark")

    def test_explicit_scheme_never_asks_the_system(self):
        th = self.theme
        with mock.patch.object(th, "detect_scheme", side_effect=AssertionError("não deveria detectar")):
            self.assertTrue(th.reapply(self.root, "dark", "system", "system"))
            self.assertTrue(th.reapply(self.root, "light", "system", "system"))

    def test_env_override_only_applies_in_system_mode(self):
        th = self.theme
        with mock.patch.dict(os.environ, {"SOFTPHONE_THEME": "dark"}):
            self.assertTrue(th.reapply(self.root, "light", "system", "system"))
            self.assertEqual(th.current().scheme, "light")  # escolha explícita vence a variável
            self.assertTrue(th.reapply(self.root, "system", "system", "system"))
            self.assertEqual(th.current().scheme, "dark")  # só no "Sistema" a variável vale
        with mock.patch.dict(os.environ, {"SOFTPHONE_THEME": "light"}):
            th.reapply(self.root, "dark", "system", "system")  # já estava escuro: pode devolver False
            self.assertEqual(th.current().scheme, "dark")
            self.assertTrue(th.reapply(self.root, "light", "system", "system"))
            self.assertTrue(th.reapply(self.root, "dark", "system", "system"))
            self.assertEqual(th.current().scheme, "dark")  # a variável não força o claro numa escolha explícita

    def test_env_garbage_is_ignored_in_system_mode(self):
        th = self.theme
        with mock.patch.dict(os.environ, {"SOFTPHONE_THEME": "roxo"}):
            self.assertTrue(th.reapply(self.root, "system", "system", "system"))
        self.assertIn(th.current().scheme, ("light", "dark"))

    def test_system_mode_picks_up_changed_gsettings_after_cache_clear(self):
        th = self.theme
        original = self._original_gsettings
        answers = {"color-scheme": "prefer-dark"}
        with mock.patch.object(th, "_gsettings", original), \
                mock.patch.object(th, "_gsettings_run", side_effect=lambda key, schema: answers.get(key)):
            self.assertTrue(th.reapply(self.root, "system", "system", "system"))
            self.assertEqual(th.current().scheme, "dark")
            answers["color-scheme"] = "prefer-light"  # o usuário mudou o SO entre dois salvamentos
            self.assertTrue(th.reapply(self.root, "system", "system", "system"))
            self.assertEqual(th.current().scheme, "light")


# ---------------------------------------------------------------- <Map>: repintar widgets que estavam ocultos
@unittest.skipUnless(HAS_DISPLAY, SKIP)
class RepaintOnMapTest(_LiveBase):
    """O Tk descarta <<ThemeChanged>> em widgets não mapeados; o <Map> compara ``theme.generation()`` e repinta."""

    def _hidden_toplevel(self):
        top = tk.Toplevel(self.root)
        top.withdraw()
        self.addCleanup(lambda: top.winfo_exists() and top.destroy())
        return top

    def _map_or_skip(self, top, widget):
        top.deiconify()
        for _ in range(10):
            self.root.update()
            if widget.winfo_ismapped():
                return
            time.sleep(0.02)
        self.skipTest("este X não mapeou o widget; não dá para exercitar <Map>")

    def test_canvas_button_hidden_is_repainted_when_mapped(self):
        from softphone.ui.widgets import KeyButton

        self.theme.apply(self.root, "light", "system", "system")
        top = self._hidden_toplevel()
        btn = KeyButton(top, text="1")
        btn.pack()
        self.root.update()
        self.assertEqual(btn._theme_gen, self.theme.generation())
        self.theme.reapply(self.root, "dark", "system", "system")  # janela oculta: sem <<ThemeChanged>> para o botão
        self.assertNotEqual(btn._theme_gen, self.theme.generation())
        self._map_or_skip(top, btn)
        self.assertEqual(btn._theme_gen, self.theme.generation())
        self.assertEqual(str(btn.cget("background")), getattr(self.theme.palette(), btn.BG_ROLE))

    def test_canvas_button_current_generation_is_not_restyled_on_map(self):
        from softphone.ui.widgets import KeyButton

        self.theme.apply(self.root, "light", "system", "system")
        top = self._hidden_toplevel()
        btn = KeyButton(top, text="1")
        btn.pack()
        with mock.patch.object(btn, "restyle") as rs:
            self._map_or_skip(top, btn)
        rs.assert_not_called()

    def test_status_chip_hidden_is_repainted_when_mapped(self):
        from softphone.ui.status_bar import _Chip

        self.theme.apply(self.root, "light", "system", "system")
        top = self._hidden_toplevel()
        chip = _Chip(top, lambda _row: None)
        chip.pack()
        self.root.update()
        self.theme.reapply(self.root, "dark", "system", "system")
        # o ttk pode entregar <<ThemeChanged>> mesmo oculto; força o estado "perdeu o evento" (geração velha)
        chip._theme_gen = self.theme.generation() - 1
        with mock.patch.object(chip, "restyle", wraps=chip.restyle) as rs:
            self._map_or_skip(top, chip)
        rs.assert_called()
        self.assertEqual(chip._theme_gen, self.theme.generation())


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class SystemFontsNeverBundledTest(_LiveBase):
    def test_digit_families_has_no_bundled_font(self):
        from softphone.config.models import FONT_FAMILIES

        bundled = set(FONT_FAMILIES.values())
        self.assertIn("Ubuntu Mono", bundled)
        self.assertFalse(bundled & set(self.theme._DIGIT_FAMILIES))

    def test_system_mode_never_uses_ubuntu_mono(self):
        th = self.theme
        th.load_bundled_fonts()  # Ubuntu Mono fica listada, mas "Sistema" não pode escolhê-la
        th.apply(self.root, "dark", "system", "system")
        for kind in ("base", "bold", "small", "title", "big", "key", "dial", "mono"):
            self.assertNotEqual(self.actual(kind), "Ubuntu Mono", kind)
        self.assertNotEqual(tkfont.nametofont("TkFixedFont", root=self.root).actual("family"), "Ubuntu Mono")


# ---------------------------------------------------------------- widgets reais, tema trocado ao vivo
@unittest.skipUnless(HAS_DISPLAY, SKIP)
class LiveWidgetsTest(_LiveBase):
    """Cada widget da tabela da spec muda de cor/fonte sem recriar nada."""

    SHOW = True

    def setUp(self):
        super().setUp()
        self.theme.apply(self.root, "light", "system", "system")

    def flip(self, scheme="dark", ui="system", dg="system"):
        self.assertTrue(self.theme.reapply(self.root, scheme, ui, dg))
        self.pump()
        return self.pal(scheme)

    def test_ttk_styles_follow_scheme(self):
        style = ttk.Style(self.root)
        for scheme in ("dark", "light", "dark"):
            p = self.flip(scheme)
            self.assertEqual(style.lookup("TFrame", "background"), p.bg)
            self.assertEqual(style.lookup("TLabel", "foreground"), p.fg)
            self.assertEqual(style.lookup("Surface.TFrame", "background"), p.surface)
            self.assertEqual(style.lookup("Error.TLabel", "foreground"), p.danger_text)
            self.assertEqual(style.lookup("Accent.TButton", "foreground"), p.on_accent)
            self.assertEqual(self.root.cget("background"), p.bg)

    def test_ttk_font_styles_follow_font_choice(self):
        th = self.theme
        th.load_bundled_fonts()
        if "Inter" not in set(tkfont.families(self.root)):
            self.skipTest("Inter não listada neste Tk")
        style = ttk.Style(self.root)
        self.flip("dark", "inter", "system")
        self.assertEqual(style.lookup("TLabel", "font"), "SfBase")
        self.assertEqual(self.actual("base"), "Inter")
        self.flip("dark", "ubuntu_mono", "system")
        fams = set(tkfont.families(self.root))
        if "Ubuntu Mono" in fams:
            self.assertEqual(self.actual("base"), "Ubuntu Mono")
        self.assertEqual(style.lookup("TLabel", "font"), "SfBase")  # o NOME é o mesmo: o Tk relê a fonte nomeada

    def test_toplevel_open_during_switch_is_repainted(self):
        top = tk.Toplevel(self.root)
        top.configure(background=self.pal("light").bg)
        self.assertEqual(top.cget("background"), self.pal("light").bg)
        p = self.flip("dark")
        self.assertEqual(top.cget("background"), p.bg)
        p = self.flip("light")
        self.assertEqual(top.cget("background"), p.bg)

    def test_menu_colors_and_font(self):
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="Item")
        sub = tk.Menu(menu, tearoff=False)
        menu.add_cascade(label="Sub", menu=sub)
        p = self.flip("dark")
        for m in (menu, sub):
            self.assertEqual(str(m.cget("background")), p.surface)
            self.assertEqual(str(m.cget("foreground")), p.fg)
            self.assertEqual(str(m.cget("activebackground")), p.accent)
            self.assertEqual(str(m.cget("activeforeground")), p.on_accent)
            self.assertEqual(str(m.cget("disabledforeground")), p.muted)
            self.assertEqual(str(m.cget("font")), "SfBase")
        p = self.flip("light")
        self.assertEqual(str(menu.cget("background")), p.surface)

    def test_text_widget_uses_style_text_palette(self):
        txt = tk.Text(self.root)
        self.theme.style_text(txt)
        p = self.flip("dark")
        self.assertEqual(txt.cget("background"), p.surface)
        self.assertEqual(txt.cget("foreground"), p.fg)
        self.assertEqual(txt.cget("insertbackground"), p.fg)
        self.assertEqual(txt.cget("selectbackground"), p.select_bg)
        self.assertEqual(txt.cget("highlightbackground"), p.border)
        self.assertEqual(str(txt.cget("font")), "SfMono")
        p = self.flip("light")
        self.assertEqual(txt.cget("background"), p.surface)

    def test_treeview_tags_follow_palette(self):
        tree = ttk.Treeview(self.root, columns=("a",), show="headings")
        self.theme.setup_tree(tree)
        tree.insert("", "end", values=("x",), tags=("odd", "missed"))
        for scheme in ("dark", "light"):
            p = self.flip(scheme)
            self.assertEqual(str(tree.tag_configure("even", "background")), p.surface)
            self.assertEqual(str(tree.tag_configure("odd", "background")), p.zebra)
            self.assertEqual(str(tree.tag_configure("missed", "foreground")), p.danger_text)
        self.assertEqual(len(tree.get_children()), 1)  # as linhas continuam lá

    def test_listbox_is_repainted(self):
        lb = tk.Listbox(self.root)
        p = self.flip("dark")
        self.assertEqual(lb.cget("background"), p.surface)
        self.assertEqual(lb.cget("selectbackground"), p.accent)
        self.assertEqual(lb.cget("selectforeground"), p.on_accent)

    def test_combobox_without_popdown_is_harmless(self):
        cb = ttk.Combobox(self.root, values=("a", "b"), state="readonly")
        cb.pack()
        self.assertFalse(self.root.tk.call("winfo", "exists", f"{cb}.popdown"))
        self.flip("dark")  # sem popdown criado: nada a repintar, sem erro
        self.flip("light")
        self.assertFalse(self.root.tk.call("winfo", "exists", f"{cb}.popdown"))

    def test_combobox_popdown_listbox_is_repainted(self):
        cb = ttk.Combobox(self.root, values=("a", "b"), state="readonly")
        cb.pack()
        try:
            self.root.tk.call("ttk::combobox::PopdownWindow", str(cb))  # cria o popdown sem abri-lo
        except tk.TclError as exc:
            self.skipTest(f"este Tk não cria o popdown assim: {exc}")
        lst = f"{cb}.popdown.f.l"
        if not self.root.tk.call("winfo", "exists", lst):
            self.skipTest("estrutura do popdown diferente neste Tk")
        for scheme in ("dark", "light"):
            p = self.flip(scheme)
            self.assertEqual(self.root.tk.call(lst, "cget", "-background"), p.surface)
            self.assertEqual(self.root.tk.call(lst, "cget", "-foreground"), p.fg)
            self.assertEqual(self.root.tk.call(lst, "cget", "-selectbackground"), p.accent)
            self.assertEqual(str(self.root.tk.call(lst, "cget", "-font")), "SfBase")

    def test_canvas_widgets_restyle_background_and_entry(self):
        from softphone.ui.widgets import CallButton, KeyButton, NumberField, PillTabs

        var = tk.StringVar()
        key, call = KeyButton(self.root, text="5", command=lambda: None), CallButton(self.root, command=lambda: None)
        field = NumberField(self.root, variable=var)
        tabs = PillTabs(self.root, on_select=lambda i: None)
        tabs.set_tabs(["A", "B"])
        for w in (key, call, field, tabs):
            w.pack()
        self.pump()
        for scheme in ("dark", "light", "dark"):
            p = self.flip(scheme)
            for w in (key, call, field, tabs):
                self.assertEqual(w.cget("background"), getattr(p, w.BG_ROLE), type(w).__name__)
            self.assertEqual(field.entry.cget("background"), p.field_bg)
            self.assertEqual(field.entry.cget("foreground"), p.digit_fg)
            self.assertEqual(str(field.entry.cget("font")), "SfDial")

    def test_canvas_widgets_redraw_after_fonts_change(self):
        from softphone.ui.widgets import KeyButton

        key = KeyButton(self.root, text="5", command=lambda: None)
        key.pack()
        self.pump()
        with mock.patch.object(KeyButton, "redraw", autospec=True) as redraw:
            self.theme.reapply(self.root, "light", "jetbrains_mono", "inter")
            self.pump()
        self.assertTrue(redraw.called)

    def test_chip_restyles_dot_and_label(self):
        from softphone.ui.status_bar import StatusBar
        from softphone.ui.dev_fake import FakeSoftphoneService
        from softphone.ui.viewmodel import AccountsViewModel

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.addCleanup(api.stop)
        vm = AccountsViewModel()
        vm.load(api.list_accounts(), api.get_account_statuses())
        bar = StatusBar(self.root, on_register=lambda _id: None)
        bar.pack()
        bar.set_rows(vm.rows)
        chips = list(bar._chips.values())
        self.assertTrue(chips)
        for scheme in ("dark", "light", "dark"):
            p = self.flip(scheme)
            for chip in chips:
                self.assertEqual(chip._dot.cget("bg"), p.surface)
                fills = {chip._dot.itemcget(i, "fill") or chip._dot.itemcget(i, "outline") for i in chip._dot.find_all()}
                self.assertIn(self.theme.chip_color(chip._row.color_key), fills)
                self.assertEqual(str(chip.cget("style")), "Chip.TFrame")
        # direto: restyle é idempotente e tolera chip sem linha
        from softphone.ui.status_bar import _Chip

        empty = _Chip(self.root, lambda r: None)
        empty.restyle()
        empty.restyle()

    def test_chip_restyle_after_destroy_does_not_raise(self):
        from softphone.ui.status_bar import _Chip

        chip = _Chip(self.root, lambda r: None)
        chip.destroy()
        chip.restyle()  # TclError engolido


def _api():
    from softphone.ui.dev_fake import FakeSoftphoneService

    api = FakeSoftphoneService(speed=20.0, autoplay=False)
    api.start()
    return api


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class AccountDialogLiveTest(_LiveBase):
    SHOW = True

    def test_amber_warning_follows_theme_and_fonts(self):
        from softphone.ui.account_dialog import AccountDialog

        api = _api()
        self.addCleanup(api.stop)
        self.theme.apply(self.root, "light", "system", "system")
        dlg = AccountDialog(self.root, api)
        self.addCleanup(lambda: dlg.winfo_exists() and dlg.destroy())
        seen = []
        for scheme in ("light", "dark", "light"):
            if scheme != self.theme.current().scheme:
                self.assertTrue(self.theme.reapply(self.root, scheme, "system", "system"))
                self.pump()
            p = self.pal(scheme)
            bg = self.theme.mix(p.surface, p.warning, 0.28)
            seen.append(bg)
            self.assertEqual(dlg._warn_box.cget("bg"), bg)
            self.assertEqual(dlg._warn_box.cget("highlightbackground"), p.warning)
            for w in (dlg._warn_title, dlg.warning_label):
                self.assertEqual(w.cget("bg"), bg)
                self.assertEqual(w.cget("fg"), p.fg)
            self.assertEqual(str(dlg._warn_title.cget("font")), "SfBold")
            self.assertEqual(str(dlg.warning_label.cget("font")), "SfBase")
            self.assertGreaterEqual(self.theme.contrast(p.fg, bg), 4.5)  # continua legível nos dois temas
        self.assertNotEqual(seen[0], seen[1])
        self.assertEqual(dlg.warning_label.cget("text").count("\n"), 1)  # texto intacto

    def test_dialog_toplevel_background_changes(self):
        from softphone.ui.account_dialog import AccountDialog

        api = _api()
        self.addCleanup(api.stop)
        self.theme.apply(self.root, "light", "system", "system")
        dlg = AccountDialog(self.root, api)
        self.addCleanup(lambda: dlg.winfo_exists() and dlg.destroy())
        self.theme.reapply(self.root, "dark", "system", "system")
        self.assertEqual(dlg.cget("background"), self.pal("dark").bg)

    def test_log_window_text_repainted(self):
        from softphone.ui.log_window import LogWindow

        api = _api()
        self.addCleanup(api.stop)
        self.theme.apply(self.root, "dark", "system", "system")
        win = LogWindow(self.root, api)
        self.addCleanup(lambda: win.winfo_exists() and win.destroy())
        self.theme.reapply(self.root, "light", "system", "system")
        p = self.pal("light")
        self.assertEqual(win.text.cget("background"), p.surface)
        self.assertEqual(win.text.cget("foreground"), p.fg)
        self.assertEqual(win.cget("background"), p.bg)


# ---------------------------------------------------------------- janela principal
@unittest.skipUnless(HAS_DISPLAY, SKIP)
class AppApplyAppearanceTest(unittest.TestCase):
    def setUp(self):
        from softphone.ui import theme
        from softphone.ui.app import SoftphoneApp

        self.theme = theme
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root.withdraw()
        old_current = theme._current
        theme._current = theme.Theme()
        self.addCleanup(setattr, theme, "_current", old_current)
        env = {k: v for k, v in os.environ.items() if k not in ("SOFTPHONE_FONT", "SOFTPHONE_THEME", "GTK_THEME")}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)
        g = mock.patch.object(theme, "_gsettings", _gs_factory())
        g.start()
        self.addCleanup(g.stop)
        theme._GS_CACHE.clear()
        self.api = _api()
        self.set_appearance("light", "system", "system")
        self.app = SoftphoneApp(self.root, self.api, demo=True)
        self.addCleanup(self._close)
        self.root.deiconify()  # o Tk descarta <<ThemeChanged>> para widgets não mapeados: a janela precisa estar visível
        for _ in range(10):
            self.root.update()
        if not self.root.winfo_viewable():
            self.skipTest("a janela não foi mapeada neste X")

    def _close(self):
        try:
            self.root.update()
            self.app.close()
        except tk.TclError:
            pass
        self.theme._FONT_REFS.clear()

    def set_appearance(self, scheme, ui, dg):
        s = self.api.get_app_settings()
        self.api.set_app_settings(dataclasses.replace(s, theme=scheme, ui_font=ui, digit_font=dg))

    def pump(self, n=5):
        for _ in range(n):
            self.root.update()
            time.sleep(0.005)

    def test_switching_theme_repaints_whole_window(self):
        app, th = self.app, self.theme
        self.pump()
        for scheme in ("dark", "light", "dark"):
            self.set_appearance(scheme, "system", "system")
            app.apply_appearance()
            self.pump()
            p = self.theme.palette_for(scheme)
            self.assertEqual(th.current().scheme, scheme)
            self.assertEqual(self.root.cget("background"), p.bg)
            for menu in app.menubar.menus:
                self.assertEqual(str(menu.cget("background")), p.surface)
            for key in app.dialpad.keys.values():
                self.assertEqual(key.cget("background"), getattr(p, key.BG_ROLE))
            self.assertEqual(app.dialpad.field.entry.cget("background"), p.field_bg)
            self.assertEqual(app.tabs.cget("background"), getattr(p, app.tabs.BG_ROLE))
            tree = app.history_view.tree
            self.assertEqual(str(tree.tag_configure("odd", "background")), p.zebra)
            self.assertEqual(str(tree.tag_configure("even", "background")), p.surface)
            for chip in app.status_bar._chips.values():
                self.assertEqual(chip._dot.cget("bg"), p.surface)
        self.assertEqual(ttk.Style(self.root).lookup("TFrame", "background"), self.theme.DARK_PALETTE.bg)

    def test_widgets_on_hidden_tab_are_repainted_too(self):
        app = self.app
        app.notebook.select(app.history_view)  # o Discador fica oculto
        self.pump(10)
        self.assertFalse(app.dialpad.winfo_ismapped())
        self.set_appearance("dark", "system", "system")
        app.apply_appearance()
        self.pump()
        app.notebook.select(app.dialpad)
        self.pump(10)
        p = self.theme.DARK_PALETTE
        for key in app.dialpad.keys.values():
            self.assertEqual(key.cget("background"), getattr(p, key.BG_ROLE))
        self.assertEqual(app.dialpad.field.entry.cget("background"), p.field_bg)

    def test_unchanged_settings_do_nothing(self):
        app = self.app
        self.set_appearance("dark", "system", "system")
        app.apply_appearance()
        with mock.patch.object(app.dialpad, "relayout") as rl, mock.patch.object(self.root, "after_idle") as after:
            app.apply_appearance()
            app.apply_appearance()
        rl.assert_not_called()
        after.assert_not_called()

    def test_change_relayouts_dialpad_and_schedules_fit(self):
        app = self.app
        self.set_appearance("dark", "system", "system")
        with mock.patch.object(app.dialpad, "relayout") as rl, mock.patch.object(app, "_fit_height") as fit:
            app.apply_appearance()
            self.pump()
        rl.assert_called_with()  # o <Configure> do discador pode chamar relayout de novo: basta ter sido chamado
        fit.assert_called_once_with()

    def test_system_theme_mode_uses_detect_scheme_and_env_only_there(self):
        app, th = self.app, self.theme
        with mock.patch.dict(os.environ, {"SOFTPHONE_THEME": "dark"}):
            self.set_appearance("light", "system", "system")
            app.apply_appearance()
            self.assertEqual(th.current().scheme, "light")
            self.set_appearance("system", "system", "system")
            app.apply_appearance()
            self.assertEqual(th.current().scheme, "dark")
        with mock.patch.object(th, "detect_scheme", return_value="light"):
            app.apply_appearance()  # settings seguem "system": reavalia ao salvar
            self.assertEqual(th.current().scheme, "light")

    def test_font_switch_keeps_state_and_widgets(self):
        app = self.app
        number = app.dialpad.number
        number.set("1234")
        before = (id(app.dialpad), id(app.status_bar), id(app.menubar), len(app.status_bar._chips))
        self.set_appearance("dark", "jetbrains_mono", "inter")
        app.apply_appearance()
        self.pump()
        self.assertEqual(number.get(), "1234")  # nada foi recriado
        self.assertEqual(before, (id(app.dialpad), id(app.status_bar), id(app.menubar), len(app.status_bar._chips)))

    def test_never_shrinks_and_grows_when_content_needs_more(self):
        app, root = self.app, self.root
        root.deiconify()
        self.pump(15)
        w0, h0 = root.winfo_width(), root.winfo_height()
        if w0 <= 1:
            self.skipTest("a janela não foi mapeada neste X (sem gerenciador de janelas?)")
        # (1) conteúdo pede menos: nunca encolhe
        with mock.patch.object(root, "winfo_reqwidth", return_value=w0 - 100), mock.patch.object(root, "winfo_reqheight", return_value=h0 - 100):
            app._fit_height()
            self.pump()
        self.assertEqual((root.winfo_width(), root.winfo_height()), (w0, h0))
        # (2) pede mais em largura e altura (dentro do que a tela comporta): cresce nos dois eixos
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        want_w, want_h = min(w0 + 60, sw - 60), min(h0 + 40, sh - 100)
        with mock.patch.object(root, "winfo_reqwidth", return_value=want_w), mock.patch.object(root, "winfo_reqheight", return_value=want_h):
            app._fit_height()
            self.pump()
        w1, h1 = root.winfo_width(), root.winfo_height()
        self.assertGreaterEqual((w1, h1), (w0, h0))
        if want_w > w0:
            self.assertEqual(w1, want_w)
        if want_h > h0:
            self.assertEqual(h1, want_h)
        # (3) cresce só em um eixo: o outro não encolhe
        with mock.patch.object(root, "winfo_reqwidth", return_value=w1 - 50), mock.patch.object(root, "winfo_reqheight", return_value=min(h1 + 20, sh - 100)):
            app._fit_height()
            self.pump()
        self.assertGreaterEqual(root.winfo_width(), w1)
        self.assertGreaterEqual(root.winfo_height(), h1)

    def test_real_font_change_never_shrinks_window(self):
        app, root, th = self.app, self.root, self.theme
        root.deiconify()
        self.pump(15)
        w0, h0 = root.winfo_width(), root.winfo_height()
        if w0 <= 1:
            self.skipTest("a janela não foi mapeada neste X")
        # fonte do sistema maior (text-scaling-factor 1.6): conteúdo pede mais
        with mock.patch.object(th, "_gsettings", _gs_factory("1.6")):
            self.set_appearance("dark", "jetbrains_mono", "jetbrains_mono")
            app.apply_appearance()
            self.pump(20)
        w1, h1 = root.winfo_width(), root.winfo_height()
        self.assertGreaterEqual((w1, h1), (w0, h0))
        self.assertGreater(int(tkfont.nametofont("SfBase", root=root).cget("size")), 0)
        # volta ao tamanho normal: a janela mantém o tamanho que já tinha
        self.set_appearance("dark", "system", "system")
        app.apply_appearance()
        self.pump(20)
        self.assertGreaterEqual((root.winfo_width(), root.winfo_height()), (w1, h1))

    def test_apply_appearance_bad_settings_do_not_raise(self):
        app = self.app
        with mock.patch.object(self.api, "get_app_settings", wraps=self.api.get_app_settings):
            s = self.api.get_app_settings()
            bad = dataclasses.replace(s)
            bad.theme, bad.ui_font = "roxo", "nao-existe"  # contorna a validação: só o app lê
            with mock.patch.object(self.api, "get_app_settings", return_value=bad):
                app.apply_appearance()  # tema desconhecido = modo Sistema; fonte inválida = sistema
        self.assertIn(self.theme.current().scheme, ("light", "dark"))


# ---------------------------------------------------------------- dev_fake guarda as fontes
class DevFakeFontsTest(unittest.TestCase):
    def setUp(self):
        try:
            from softphone.ui.dev_fake import FakeSoftphoneService
        except Exception as exc:  # Python sem Tk
            self.skipTest(f"dev_fake indisponível: {exc}")
        self.api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.addCleanup(self.api.stop)

    def test_fonts_are_kept_and_returned(self):
        s = self.api.get_app_settings()
        self.assertEqual((s.ui_font, s.digit_font), ("inter", "jetbrains_mono"))
        self.api.set_app_settings(dataclasses.replace(s, ui_font="ubuntu_mono", digit_font="system"))
        got = self.api.get_app_settings()
        self.assertEqual((got.ui_font, got.digit_font), ("ubuntu_mono", "system"))

    def test_other_fields_still_saved_with_fonts(self):
        s = self.api.get_app_settings()
        self.api.set_app_settings(dataclasses.replace(s, theme="dark", ui_font="system", digit_font="inter", max_calls=3))
        got = self.api.get_app_settings()
        self.assertEqual((got.theme, got.ui_font, got.digit_font, got.max_calls), ("dark", "system", "inter", 3))

    def test_invalid_font_rejected_and_not_stored(self):
        s = self.api.get_app_settings()
        with self.assertRaises(ValueError):
            self.api.set_app_settings(dataclasses.replace(s, ui_font="comic"))
        self.assertEqual(self.api.get_app_settings().ui_font, "inter")

    def test_returned_settings_are_a_copy(self):
        got = self.api.get_app_settings()
        got.ui_font = "system"
        self.assertEqual(self.api.get_app_settings().ui_font, "inter")


if __name__ == "__main__":
    unittest.main()
