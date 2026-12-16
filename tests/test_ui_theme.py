"""Paleta do tema (sem Tk em execução): contraste, campos novos e cores válidas (spec discador moderno, §3.1)."""

from __future__ import annotations

import dataclasses
import re
import unittest

try:
    from softphone.ui import theme
except Exception:  # Python sem tkinter
    theme = None  # type: ignore[assignment]

HEX = re.compile(r"^#[0-9a-f]{6}$")


@unittest.skipIf(theme is None, "tkinter indisponível: theme não importa")
class PaletteContrastTest(unittest.TestCase):
    def palettes(self):
        return (("claro", theme.LIGHT_PALETTE), ("escuro", theme.DARK_PALETTE))

    def check(self, name, a, b, minimum, label):
        ratio = theme.contrast(a, b)
        self.assertGreaterEqual(ratio, minimum, f"{name}: {label} {a} sobre {b} = {ratio:.2f} (mínimo {minimum})")

    def test_text_on_backgrounds_is_aaa(self):
        for name, p in self.palettes():
            for bg in (p.bg, p.surface, p.surface_alt):
                self.check(name, p.fg, bg, 7.0, "fg")

    def test_digits_on_field_and_keys(self):
        for name, p in self.palettes():
            self.check(name, p.digit_fg, p.field_bg, 7.0, "digit_fg/field_bg")
            for key_bg in (p.key_bg, p.key_hover, p.key_pressed):
                self.check(name, p.digit_fg, key_bg, 7.0, "digit_fg/tecla")

    def test_muted_text(self):
        for name, p in self.palettes():
            for bg in (p.bg, p.surface):
                self.check(name, p.muted, bg, 4.5, "muted")

    def test_text_on_accent_fill(self):
        for name, p in self.palettes():
            self.check(name, p.on_accent, p.accent, 4.5, "on_accent/accent")

    def test_accent_text_and_line_on_surfaces(self):
        for name, p in self.palettes():
            for bg in (p.bg, p.surface):
                self.check(name, p.accent_text, bg, 4.5, "accent_text")
                self.check(name, p.accent_line, bg, 4.5, "accent_line")
            self.check(name, p.accent_text, p.tab_active, 4.5, "accent_text/aba ativa")

    def test_accent_line_soft_for_borders(self):
        for name, p in self.palettes():
            for bg in (p.bg, p.surface):
                self.check(name, p.accent_line_soft, bg, 3.0, "accent_line_soft")

    def test_danger_text_and_info_readable(self):
        for name, p in self.palettes():
            for bg in (p.bg, p.surface):
                self.check(name, p.danger_text, bg, 4.5, "danger_text")
                self.check(name, p.info, bg, 3.0, "info")

    def _on_color_check(self, field, only=None):
        for name, p in self.palettes():
            if only is None or name == only:
                fill = getattr(p, field)
                self.check(name, theme.on_color(fill), fill, 4.5, f"on_color({field})")

    def test_on_color_over_danger_warning_info(self):
        for field in ("danger", "warning", "info"):
            self._on_color_check(field)

    def test_on_color_over_success_light(self):
        self._on_color_check("success", only="claro")

    # Botão Atender/selos "Success": contraste mínimo de 4,5:1 da spec §3.1 também no escuro.
    def test_on_color_over_success_dark(self):
        self._on_color_check("success", only="escuro")

    def test_muted_on_disabled_fill_keeps_text_readable(self):
        # Ligar desabilitado mantém o texto: muted sobre disabled_bg.
        for name, p in self.palettes():
            self.check(name, p.muted, p.disabled_bg, 3.0, "muted/disabled_bg")

    def test_focus_ring_visible_on_both_themes(self):
        for name, p in self.palettes():
            self.check(name, p.accent_line, p.bg, 3.0, "anel de foco")


@unittest.skipIf(theme is None, "tkinter indisponível: theme não importa")
class PaletteStructureTest(unittest.TestCase):
    def test_every_color_field_is_valid_hex_in_both_themes(self):
        for p in (theme.LIGHT_PALETTE, theme.DARK_PALETTE):
            for f in dataclasses.fields(p):
                value = getattr(p, f.name)
                if f.name == "dark":
                    continue
                self.assertRegex(value, HEX, f"{f.name}={value!r} não é #rrggbb minúsculo")

    def test_new_fields_exist(self):
        names = {f.name for f in dataclasses.fields(theme.Palette)}
        for needed in ("accent_line", "accent_line_soft", "accent_text", "info", "danger_text", "dark",
                       "key_bg", "key_hover", "key_pressed", "key_border", "tab_track", "tab_active", "field_bg"):
            self.assertIn(needed, names)

    def test_dark_flag_matches_palette(self):
        self.assertTrue(theme.DARK_PALETTE.dark)
        self.assertFalse(theme.LIGHT_PALETTE.dark)

    def test_palette_for_scheme(self):
        self.assertIs(theme.palette_for(theme.DARK), theme.DARK_PALETTE)
        self.assertIs(theme.palette_for(theme.LIGHT), theme.LIGHT_PALETTE)
        self.assertIs(theme.palette_for("qualquer"), theme.LIGHT_PALETTE)

    def test_palette_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            theme.DARK_PALETTE.bg = "#000000"  # type: ignore[misc]

    def test_derived_properties_are_valid_hex(self):
        for p in (theme.LIGHT_PALETTE, theme.DARK_PALETTE):
            for attr in ("disabled_bg", "zebra", "select_bg"):
                self.assertRegex(getattr(p, attr), HEX, attr)

    def test_derived_colors_differ_from_their_base(self):
        for p in (theme.LIGHT_PALETTE, theme.DARK_PALETTE):
            self.assertNotEqual(p.disabled_bg, p.bg)
            self.assertNotEqual(p.zebra, p.surface)
            self.assertNotEqual(p.select_bg, p.surface)

    def test_key_states_are_distinct(self):
        for p in (theme.LIGHT_PALETTE, theme.DARK_PALETTE):
            self.assertEqual(len({p.key_bg, p.key_hover, p.key_pressed}), 3)

    def test_themes_differ_and_fill_accent_is_shared_lime(self):
        self.assertNotEqual(theme.LIGHT_PALETTE.bg, theme.DARK_PALETTE.bg)
        self.assertEqual(theme.LIGHT_PALETTE.accent, theme.DARK_PALETTE.accent)
        self.assertEqual(theme.LIGHT_PALETTE.accent_text, theme.LIGHT_PALETTE.accent_line)

    def test_light_accent_text_is_darker_than_the_fill(self):
        # Limão sobre claro não serve para texto: o texto usa o verde derivado.
        p = theme.LIGHT_PALETTE
        self.assertNotEqual(p.accent_text, p.accent)
        self.assertLess(theme._luminance(p.accent_text), theme._luminance(p.accent))


@unittest.skipIf(theme is None, "tkinter indisponível: theme não importa")
class ColorHelpersTest(unittest.TestCase):
    def test_contrast_extremes_and_symmetry(self):
        self.assertAlmostEqual(theme.contrast("#000000", "#ffffff"), 21.0, places=1)
        self.assertAlmostEqual(theme.contrast("#777777", "#777777"), 1.0)
        self.assertEqual(theme.contrast("#123456", "#abcdef"), theme.contrast("#abcdef", "#123456"))

    def test_mix_endpoints_and_midpoint(self):
        self.assertEqual(theme.mix("#000000", "#ffffff", 0), "#000000")
        self.assertEqual(theme.mix("#000000", "#ffffff", 1), "#ffffff")
        self.assertEqual(theme.mix("#000000", "#ffffff", 0.5), "#808080")

    def test_on_color_picks_readable_side(self):
        self.assertEqual(theme.on_color("#000000"), "#ffffff")
        self.assertEqual(theme.on_color("#ffffff"), "#1b1b1b")


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(theme is None, "tkinter indisponível: theme não importa")
class FontMappingTest(unittest.TestCase):
    """Mapeamento ui_font/digit_font -> família, sem Tk em execução."""

    def setUp(self):
        theme._WARNED_FONTS.clear()
        self.addCleanup(theme._WARNED_FONTS.clear)

    def test_font_families_mapping(self):
        self.assertEqual(theme.FONT_FAMILIES["inter"], "Inter")
        self.assertEqual(theme.FONT_FAMILIES["jetbrains_mono"], "JetBrains Mono")
        self.assertEqual(theme.FONT_FAMILIES["ubuntu_mono"], "Ubuntu Mono")

    def test_chosen_family_each_value_when_present(self):
        fams = {"Inter", "JetBrains Mono", "Ubuntu Mono", "DejaVu Sans"}
        for key, name in theme.FONT_FAMILIES.items():
            self.assertEqual(theme._chosen_family(key, fams), name)

    def test_chosen_family_system_and_invalid_are_none_without_warning(self):
        for key in ("system", "", "xyz"):
            with self.assertNoLogs(theme.log, level="WARNING"):
                self.assertIsNone(theme._chosen_family(key, {"Inter"}))

    def test_chosen_family_missing_falls_back_and_warns_once(self):
        with self.assertLogs(theme.log, level="WARNING") as cm:
            self.assertIsNone(theme._chosen_family("inter", {"DejaVu Sans"}))
        self.assertEqual(len(cm.output), 1)
        self.assertIn("Inter", cm.output[0])
        with self.assertNoLogs(theme.log, level="WARNING"):
            self.assertIsNone(theme._chosen_family("inter", {"DejaVu Sans"}))

    def test_system_mode_fallback_lists_do_not_use_bundled_inter_or_jetbrains(self):
        self.assertNotIn("Inter", theme._FALLBACK_FAMILIES)
        self.assertNotIn("JetBrains Mono", theme._DIGIT_FAMILIES)
        self.assertNotIn("Inter", theme._DIGIT_FAMILIES)
        self.assertNotIn("JetBrains Mono", theme._FALLBACK_FAMILIES)
