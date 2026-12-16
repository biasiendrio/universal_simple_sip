"""Contraste dos elementos novos de volume e mudo (sem Tk): não textual >= 3:1 (WCAG 1.4.11), texto >= 4,5:1.

As cores são as mesmas que ``VolumeSlider._paint`` e ``MuteToggle._paint`` usam (misturas de ``theme.palette``).
Se falhar, é bug do tema/widget, não do teste.
"""

from __future__ import annotations

import unittest

from softphone.ui import theme

SCHEMES = ("light", "dark")
NON_TEXT = 3.0
TEXT = 4.5


class SliderContrastTest(unittest.TestCase):
    def check(self, failures, scheme, what, a, b, minimum=NON_TEXT):
        r = theme.contrast(a, b)
        if r < minimum:
            failures.append(f"{scheme}: {what} {a} sobre {b} = {r:.2f} (< {minimum})")

    def test_track_edge_visible_over_background(self):
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            self.check(failures, scheme, "borda do trilho", theme.mix(p.bg, p.fg, 0.5), p.bg)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_fill_and_thumb_over_background_and_empty_track(self):
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            empty = theme.mix(p.bg, p.fg, 0.12)
            for name, color in (("destaque", p.accent_line), ("mudo", p.muted)):
                self.check(failures, scheme, f"preenchimento/botão ({name}) sobre o fundo", color, p.bg)
                self.check(failures, scheme, f"preenchimento ({name}) sobre o trilho vazio", color, empty)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_focus_ring_over_background(self):
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            self.check(failures, scheme, "anel de foco do slider", p.accent_line, p.bg)
        self.assertEqual(failures, [], "\n".join(failures))

    def test_muted_slider_differs_from_active_slider_in_color(self):
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            self.assertNotEqual(p.muted, p.accent_line)  # e o estado também vem em texto ("Mudo"), nunca só cor


class MuteToggleContrastTest(unittest.TestCase):
    def test_icon_over_button_fill_in_every_state(self):
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            for state, fill in (("normal", p.key_bg), ("hover", p.key_hover), ("pressed", p.key_pressed)):
                r = theme.contrast(p.fg, fill)
                if r < NON_TEXT:
                    failures.append(f"{scheme}/{state}: ícone {p.fg} sobre {fill} = {r:.2f}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_muted_icon_and_bar_over_tinted_fill(self):
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            for state, fill in (("normal", p.key_bg), ("hover", p.key_hover), ("pressed", p.key_pressed)):
                tinted = theme.mix(fill, p.danger_text, 0.16)
                r = theme.contrast(p.danger_text, tinted)
                if r < NON_TEXT:
                    failures.append(f"{scheme}/{state}: ícone mudo {p.danger_text} sobre {tinted} = {r:.2f}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_focus_ring_over_button_and_background(self):
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            for name, bg in (("fundo", p.bg), ("tecla", p.key_bg), ("tecla com mudo", theme.mix(p.key_bg, p.danger_text, 0.16))):
                r = theme.contrast(p.accent_line, bg)
                if r < NON_TEXT:
                    failures.append(f"{scheme}: anel {p.accent_line} sobre {name} {bg} = {r:.2f}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_muted_state_differs_from_normal_fill(self):
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            self.assertNotEqual(theme.mix(p.key_bg, p.danger_text, 0.16), p.key_bg)

    def test_disabled_icon_is_readable(self):
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            self.assertGreaterEqual(theme.contrast(p.muted, p.disabled_bg), NON_TEXT, f"{scheme}: ícone desabilitado")


class ValueTextContrastTest(unittest.TestCase):
    def test_value_label_text_over_background(self):
        """O valor ao lado do slider ("80%", "Mudo", "Sem áudio") usa ``Section.TLabel`` (cor ``muted``) sobre ``bg``."""
        failures = []
        for scheme in SCHEMES:
            p = theme.palette_for(scheme)
            r = theme.contrast(p.muted, p.bg)
            if r < TEXT:
                failures.append(f"{scheme}: texto do valor {p.muted} sobre {p.bg} = {r:.2f}")
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
