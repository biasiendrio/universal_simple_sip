"""Contraste dos botões arredondados por variante x estado x tema (sem Tk).

Regras da spec (``docs/specs/2026-12-16-botoes-arredondados.md``): texto >= 4,5:1 em normal, hover e pressed nos dois
temas; anel de foco >= 3:1 sobre ``bg``, ``surface`` e os tons dos cartões de chamada (Active/Wait/Held).
Desabilitado: documentado (não exigido) abaixo; o rótulo permanece, o foco pula o botão e o fundo muda.
Os limites são estritos de propósito: se falhar, é bug do tema, não do teste.
"""

from __future__ import annotations

import unittest

from softphone.ui import theme

SCHEMES = ("light", "dark")
TEXT_MIN = 4.5
RING_MIN = 3.0


def card_tones(p: theme.Palette) -> dict[str, str]:
    """Mesmas misturas de ``theme.apply`` (``{v}Card.TFrame``); ``test_card_tones_match_theme`` (Tk) guarda a cópia."""
    dark = p.dark
    return {
        "Active": theme.mix(p.surface, p.success, 0.14 if not dark else 0.22),
        "Wait": theme.mix(p.surface, p.warning, 0.22 if not dark else 0.24),
        "Held": theme.mix(p.surface, p.info, 0.10 if not dark else 0.2),
    }


class ButtonTextContrastTest(unittest.TestCase):
    def test_text_contrast_per_variant_state_scheme(self):
        failures = []
        for scheme in SCHEMES:
            for variant in theme.BUTTON_VARIANTS:
                c = theme.button_colors(variant, scheme)
                for state in ("bg", "hover", "pressed"):
                    ratio = theme.contrast(c.fg, getattr(c, state))
                    if ratio < TEXT_MIN:
                        failures.append(f"{scheme}/{variant}/{state}: {c.fg} sobre {getattr(c, state)} = {ratio:.2f}")
        self.assertEqual(failures, [], "texto abaixo de 4,5:1:\n" + "\n".join(failures))

    def test_flat_variants_text_over_parent_background(self):
        """``menu`` e ``icon`` desenham o estado normal com a cor do pai (barra de menu / ``bg``)."""
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            for variant, parent in (("menu", p.surface_alt), ("icon", p.bg)):
                c = theme.button_colors(variant, scheme)
                ratio = theme.contrast(c.fg, parent)
                if ratio < TEXT_MIN:
                    failures.append(f"{scheme}/{variant} sobre o pai {parent}: {ratio:.2f}")
        self.assertEqual(failures, [])

    def test_states_are_distinct(self):
        """Estado nunca só por cor ou invisível: normal, hover e pressed têm preenchimentos diferentes."""
        for scheme in SCHEMES:
            for variant in theme.BUTTON_VARIANTS:
                c = theme.button_colors(variant, scheme)
                self.assertEqual(len({c.bg, c.hover, c.pressed}), 3, f"{scheme}/{variant}")

    def test_disabled_is_documented_and_distinct(self):
        """Desabilitado não tem mínimo de contraste (WCAG isenta), mas o texto fica legível (>= 3:1 aqui) e o
        preenchimento difere do normal em todas as variantes preenchidas."""
        for scheme in SCHEMES:
            for variant in theme.BUTTON_VARIANTS:
                c = theme.button_colors(variant, scheme)
                self.assertGreaterEqual(theme.contrast(c.disabled_fg, c.disabled_bg), 3.0, f"{scheme}/{variant}")
                if variant in ("accent", "success", "danger", "warning", "neutral", "chip"):
                    self.assertNotEqual(c.disabled_bg, c.bg, f"{scheme}/{variant}")
                self.assertNotEqual(c.disabled_fg, c.fg, f"{scheme}/{variant}")


class FocusRingContrastTest(unittest.TestCase):
    def test_ring_over_backgrounds_and_card_tones(self):
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            surfaces = {"bg": p.bg, "surface": p.surface, "surface_alt": p.surface_alt, **card_tones(p)}
            for variant in theme.BUTTON_VARIANTS:
                ring = theme.button_colors(variant, scheme).ring
                for name, bg in surfaces.items():
                    ratio = theme.contrast(ring, bg)
                    if ratio < RING_MIN:
                        failures.append(f"{scheme}/{variant} anel {ring} sobre {name} {bg} = {ratio:.2f}")
        self.assertEqual(failures, [], "anel abaixo de 3:1:\n" + "\n".join(failures))

    def test_ring_is_the_accent_line(self):
        for scheme in SCHEMES:
            self.assertEqual(theme.button_colors("neutral", scheme).ring, theme.palette_for(scheme).accent_line)


class ButtonColorsApiTest(unittest.TestCase):
    def test_every_variant_resolves_in_both_schemes_and_by_palette(self):
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            for variant in theme.BUTTON_VARIANTS:
                self.assertEqual(theme.button_colors(variant, scheme), theme.button_colors(variant, p))

    def test_unknown_variant_falls_back_to_neutral(self):
        self.assertEqual(theme.button_colors("nao_existe", "dark"), theme.button_colors("neutral", "dark"))

    def test_style_variants_point_to_known_variants(self):
        for style, variant in theme.STYLE_VARIANTS.items():
            self.assertIn(variant, theme.BUTTON_VARIANTS, style)

    def test_filled_variants_use_bold(self):
        for v in ("accent", "success", "danger", "warning"):
            self.assertEqual(theme.button_font_kind(v), "bold")
        for v in ("neutral", "menu", "chip", "icon", "danger_soft"):
            self.assertEqual(theme.button_font_kind(v), "base")


import os

try:
    import tkinter as tk
    from tkinter import ttk
except Exception:  # Python sem Tk
    tk = None  # type: ignore[assignment]


@unittest.skipUnless(bool(os.environ.get("DISPLAY")) and tk is not None, "sem DISPLAY/Tk: conferência dos tons dos cartões ignorada")
class CardTonesMatchThemeTest(unittest.TestCase):
    def test_card_tones_match_theme(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk indisponível: {exc}")
        self.addCleanup(root.destroy)
        for scheme in SCHEMES:
            theme.apply(root, scheme, "system", "system")
            style = ttk.Style(root)
            for name, tone in card_tones(theme.palette_for(scheme)).items():
                self.assertEqual(str(style.lookup(f"{name}Card.TFrame", "background")), tone, f"{scheme}/{name}")


if __name__ == "__main__":
    unittest.main()
