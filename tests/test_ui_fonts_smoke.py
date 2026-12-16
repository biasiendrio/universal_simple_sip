"""Fontes embutidas na UI (precisa de DISPLAY): theme.apply com cada valor, fallback, SOFTPHONE_FONT e o diálogo."""

from __future__ import annotations

import dataclasses
import os
import time
import unittest
from unittest import mock

try:
    import tkinter as tk
    from tkinter import font as tkfont
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]
    tkfont = None  # type: ignore[assignment]

from softphone.config.models import VALID_FONTS, AppSettings, validate_app_settings

HAS_DISPLAY = bool(os.environ.get("DISPLAY")) and tk is not None
SKIP = "sem DISPLAY/Tk: smoke de fontes ignorado"


class _Base(unittest.TestCase):
    def setUp(self):
        from softphone.ui import theme

        self.theme = theme
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.root.withdraw()
        self.addCleanup(self._destroy)
        theme._WARNED_FONTS.clear()
        self.addCleanup(theme._WARNED_FONTS.clear)
        env = {k: v for k, v in os.environ.items() if k != "SOFTPHONE_FONT"}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def fresh_root(self):
        """Novo Tk (descarta o anterior): isolamento entre subTests. ``theme.apply`` já é reaplicável no mesmo Tk
        (ver ``test_ui_live_theme``); aqui só se evita que o resultado de uma combinação dependa da anterior."""
        self._destroy()
        self.root = tk.Tk()
        self.root.withdraw()
        return self.root

    def _destroy(self):
        # Os Font guardados no theme pertencem a este Tk: soltá-los antes de destruí-lo evita que o __del__ deles
        # apague, no próximo Tk, fontes de mesmo nome (artefato de ter vários Tk no mesmo processo de teste).
        self.theme._FONT_REFS.clear()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def family(self, kind):
        return tkfont.nametofont(self.theme.font(kind), root=self.root).actual("family")

    def families(self):
        self.theme.load_bundled_fonts()
        return set(tkfont.families(self.root))


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class ApplyFontsTest(_Base):
    def test_every_value_applies_and_resolves(self):
        fams = self.families()
        for ui in VALID_FONTS:
            for dg in VALID_FONTS:
                with self.subTest(ui=ui, digit=dg):
                    self.fresh_root()
                    self.theme.apply(self.root, "dark", ui, dg)
                    for kind in ("base", "dial", "key", "bold", "mono"):
                        self.assertNotIn(self.theme.font(kind), ("TkDefaultFont", "TkFixedFont"))
                        self.assertTrue(self.family(kind))
                    want_ui = self.theme.FONT_FAMILIES.get(ui)
                    want_dg = self.theme.FONT_FAMILIES.get(dg)
                    if want_ui in fams:
                        self.assertEqual(self.family("base"), want_ui)
                        self.assertEqual(self.family("title"), want_ui)
                    if want_dg in fams:
                        self.assertEqual(self.family("dial"), want_dg)
                        self.assertEqual(self.family("key"), want_dg)

    def test_bundled_fonts_are_listed_on_this_machine(self):
        fams = self.families()
        missing = [n for n in ("Inter", "JetBrains Mono") if n not in fams]
        if missing:
            self.skipTest(f"Tk sem Xft/fontconfig: famílias embutidas não listadas ({missing})")
        self.assertIn("Inter", fams)

    def test_system_mode_does_not_use_bundled_families(self):
        fams = self.families()
        if not any(f in fams for f in self.theme._FALLBACK_FAMILIES):
            self.skipTest("sem fonte do sistema conhecida neste Tk")
        with mock.patch.object(self.theme, "_gsettings", return_value=None):
            self.theme.apply(self.root, "dark", "system", "system")
        self.assertNotIn(self.family("base"), ("Inter", "JetBrains Mono"))
        self.assertNotIn(self.family("dial"), ("Inter", "JetBrains Mono"))
        self.assertNotIn(self.family("mono"), ("Inter", "JetBrains Mono"))

    def test_missing_family_falls_back_with_one_warning_and_no_exception(self):
        real = tkfont.families
        without = lambda root=None, displayof=None: tuple(f for f in real(root) if f not in ("Inter", "JetBrains Mono"))
        with mock.patch.object(self.theme.tkfont, "families", without):
            with self.assertLogs(self.theme.log, level="WARNING") as cm:
                self.theme.apply(self.root, "dark", "inter", "jetbrains_mono")
                self.theme.apply(self.root, "dark", "inter", "jetbrains_mono")  # segunda vez no mesmo Tk: sem novo aviso
                self.fresh_root()
                self.theme.apply(self.root, "dark", "inter", "jetbrains_mono")  # e num Tk novo também não
        msgs = [m for m in cm.output if "Inter" in m or "JetBrains Mono" in m]
        self.assertEqual(len(msgs), 2, cm.output)  # um por família, uma vez por processo
        self.assertTrue(self.family("base"))
        self.assertTrue(self.family("dial"))
        self.assertNotEqual(self.family("base"), "Inter")
        self.assertNotEqual(self.family("dial"), "JetBrains Mono")

    def test_font_helper_resolves_after_apply(self):
        self.theme.apply(self.root, "light", "inter", "jetbrains_mono")
        self.assertEqual(self.theme.font("dial"), "SfDial")
        self.assertEqual(self.theme.font("base"), "SfBase")
        self.assertEqual(self.theme.font("desconhecida"), "TkDefaultFont")

    def test_softphone_font_has_precedence_over_ui_font(self):
        fams = self.families()
        other = next((f for f in ("DejaVu Sans", "Liberation Sans", "Noto Sans", "Ubuntu", "Cantarell") if f in fams), None)
        if other is None:
            self.skipTest("nenhuma família de sistema conhecida para testar a precedência")
        with mock.patch.dict(os.environ, {"SOFTPHONE_FONT": other}):
            self.theme.apply(self.root, "dark", "inter", "jetbrains_mono")
        self.assertEqual(self.family("base"), other)

    def test_softphone_font_unknown_does_not_override(self):
        fams = self.families()
        if "Inter" not in fams:
            self.skipTest("Inter não listada neste Tk")
        with mock.patch.dict(os.environ, {"SOFTPHONE_FONT": "Familia Inexistente XYZ"}):
            self.theme.apply(self.root, "dark", "inter", "system")
        self.assertEqual(self.family("base"), "Inter")


class _StubApi:
    """Serviço mínimo em memória para o diálogo (o FakeSoftphoneService não guarda ui_font/digit_font)."""

    def __init__(self, settings: AppSettings):
        self.settings = settings

    def get_app_settings(self):
        return dataclasses.replace(self.settings)

    def set_app_settings(self, s):
        errors = validate_app_settings(s)
        if errors:
            raise ValueError(" ".join(errors))
        self.settings = s

    def set_audio_settings(self, a):
        pass

    def set_sip_trace(self, on):
        pass

    def list_audio_devices(self):
        return ([], [])

    def get_active_audio_backend(self):
        return "null"


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class SettingsDialogFontsTest(_Base):
    def open(self, on_changed=None, **kw):
        from softphone.ui import settings_dialog as sd

        self.sd = sd
        self.api = _StubApi(AppSettings(**kw))
        self.theme.apply(self.root, "dark", "system", "system")  # apply é idempotente: pode repetir a cada abertura
        dlg = sd.SettingsDialog(self.root, self.api, on_appearance_changed=on_changed)
        end = time.monotonic() + 3
        while not dlg.in_combo.cget("values") and time.monotonic() < end:  # _check_devices já rodou
            self.root.update()
            time.sleep(0.01)
        self.root.update()
        return dlg

    def save(self, dlg):
        with mock.patch.object(self.sd.messagebox, "showinfo") as info, mock.patch.object(self.sd.messagebox, "showerror") as err:
            dlg._save()
        err.assert_not_called()
        return info

    def test_loads_current_values_as_labels(self):
        dlg = self.open(ui_font="ubuntu_mono", digit_font="system")
        self.assertEqual(dlg.ui_font_name.get(), "Ubuntu Mono")
        self.assertEqual(dlg.digit_font_name.get(), "Sistema")
        dlg.destroy()

    def test_defaults_shown_for_default_settings(self):
        dlg = self.open()
        self.assertEqual((dlg.ui_font_name.get(), dlg.digit_font_name.get()), ("Inter", "JetBrains Mono"))
        dlg.destroy()

    def test_save_persists_both_fields_without_notice(self):
        dlg = self.open()
        dlg.ui_font_name.set("Sistema")
        dlg.digit_font_name.set("Ubuntu Mono")
        info = self.save(dlg)
        self.assertEqual((self.api.settings.ui_font, self.api.settings.digit_font), ("system", "ubuntu_mono"))
        info.assert_not_called()  # tema/fontes agora são aplicados ao vivo, sem aviso
        again = self.open(ui_font=self.api.settings.ui_font, digit_font=self.api.settings.digit_font)
        self.assertEqual((again.ui_font_name.get(), again.digit_font_name.get()), ("Sistema", "Ubuntu Mono"))
        again.destroy()

    def test_changing_only_one_font_saves_it_without_notice(self):
        for field, label in (("ui_font_name", "Ubuntu Mono"), ("digit_font_name", "Inter")):
            with self.subTest(field=field):
                dlg = self.open()
                getattr(dlg, field).set(label)
                info = self.save(dlg)
                info.assert_not_called()
                got = (self.api.settings.ui_font, self.api.settings.digit_font)
                self.assertEqual(got, ("ubuntu_mono", "jetbrains_mono") if field == "ui_font_name" else ("inter", "inter"))
                self.api.settings = AppSettings()  # volta ao padrão para o próximo campo

    def test_saving_unchanged_keeps_fonts_and_shows_no_notice(self):
        dlg = self.open()
        info = self.save(dlg)
        info.assert_not_called()
        self.assertEqual((self.api.settings.ui_font, self.api.settings.digit_font), ("inter", "jetbrains_mono"))

    def test_unknown_label_saves_as_system(self):
        dlg = self.open()
        dlg.ui_font_name.set("Papyrus")
        self.save(dlg)
        self.assertEqual(self.api.settings.ui_font, "system")


    # ---- aplicação ao vivo: callback de aparência
    def test_save_calls_appearance_callback_once_after_closing_and_persisting(self):
        seen = []

        def cb():
            seen.append((self.api.settings.ui_font, dlg.winfo_exists()))

        dlg = self.open(on_changed=cb)
        dlg.ui_font_name.set("Ubuntu Mono")
        info = self.save(dlg)
        self.assertEqual(seen, [("ubuntu_mono", 0)])  # 1x, já salvo e com o diálogo fechado
        info.assert_not_called()

    def test_save_never_shows_info_even_when_theme_and_fonts_change(self):
        dlg = self.open(on_changed=lambda: None)
        dlg.theme_name.set("Claro")
        dlg.ui_font_name.set("Sistema")
        dlg.digit_font_name.set("Inter")
        with mock.patch.object(self.sd.messagebox, "showinfo") as info, mock.patch.object(self.sd.messagebox, "showwarning") as warn, \
                mock.patch.object(self.sd.messagebox, "showerror") as err:
            dlg._save()
        info.assert_not_called()
        warn.assert_not_called()
        err.assert_not_called()
        self.assertEqual(self.api.settings.theme, "light")

    def test_callback_failure_is_only_logged(self):
        def boom():
            raise RuntimeError("falha de teste")

        dlg = self.open(on_changed=boom)
        with self.assertLogs(self.sd.log, level="ERROR") as cm:
            self.save(dlg)  # não propaga
        self.assertTrue(any("falha de teste" in line or "aplicar" in line.lower() for line in cm.output), cm.output)
        self.assertEqual(dlg.winfo_exists(), 0)
        self.assertEqual(self.api.settings.ui_font, "inter")  # o que foi salvo continua salvo

    def test_callback_not_called_on_validation_error(self):
        calls = []
        dlg = self.open(on_changed=lambda: calls.append(1))
        dlg.max_calls.set("abc")
        self.save(dlg)
        self.assertEqual(calls, [])
        self.assertTrue(dlg.winfo_exists())
        self.assertTrue(dlg.error.cget("text"))
        dlg.destroy()

    def test_callback_not_called_when_api_rejects_or_fails(self):
        calls = []
        for exc, shows_error in ((ValueError("inválido"), False), (RuntimeError("disco cheio"), True)):
            with self.subTest(exc=type(exc).__name__):
                dlg = self.open(on_changed=lambda: calls.append(1))
                with mock.patch.object(self.api, "set_app_settings", side_effect=exc), \
                        mock.patch.object(self.sd.messagebox, "showerror") as err, mock.patch.object(self.sd.messagebox, "showinfo") as info:
                    dlg._save()
                self.assertEqual(calls, [])
                self.assertEqual(err.called, shows_error)
                info.assert_not_called()
                self.assertTrue(dlg.winfo_exists())
                dlg.destroy()

    def test_cancel_and_default_callback_none(self):
        calls = []
        dlg = self.open(on_changed=lambda: calls.append(1))
        dlg.destroy()
        self.assertEqual(calls, [])
        dlg = self.open()  # sem callback: salvar funciona
        self.save(dlg)
        self.assertEqual(dlg.winfo_exists(), 0)

    def test_old_reopen_notice_label_is_gone(self):
        dlg = self.open()
        texts = []

        def walk(w):
            for c in w.winfo_children():
                try:
                    texts.append(str(c.cget("text")))
                except tk.TclError:
                    pass
                walk(c)

        walk(dlg)
        dlg.destroy()
        self.assertFalse([t for t in texts if "reabrir" in t.lower()], texts)


if __name__ == "__main__":
    unittest.main()
