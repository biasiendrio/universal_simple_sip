"""``AudioLevelsModel`` (viewmodel de volume e mudo do Discador). Sem Tk."""

from __future__ import annotations

import unittest

from softphone.core.events import AudioLevels
from softphone.ui.viewmodel import AudioLevelsModel as M


class ClampAndStepTest(unittest.TestCase):
    def test_clamp(self):
        self.assertEqual([M.clamp(v) for v in (-50, -1, 0, 49.6, 100, 101, 400)], [0, 0, 0, 50, 100, 100, 100])

    def test_clamp_returns_int(self):
        self.assertIsInstance(M.clamp(33.3), int)

    def test_arrow_steps_are_five(self):
        for key, want in (("Left", 45), ("Down", 45), ("Right", 55), ("Up", 55)):
            self.assertEqual(M.step(50, key), want, key)

    def test_page_steps_are_ten(self):
        self.assertEqual(M.step(50, "Prior"), 60)  # PageUp
        self.assertEqual(M.step(50, "Next"), 40)  # PageDown

    def test_home_end(self):
        self.assertEqual(M.step(50, "Home"), 0)
        self.assertEqual(M.step(50, "End"), 100)

    def test_steps_clamp_at_edges(self):
        self.assertEqual(M.step(3, "Left"), 0)
        self.assertEqual(M.step(0, "Left"), 0)
        self.assertEqual(M.step(98, "Right"), 100)
        self.assertEqual(M.step(100, "Up"), 100)  # nunca passa de 100%
        self.assertEqual(M.step(95, "Prior"), 100)
        self.assertEqual(M.step(4, "Next"), 0)

    def test_other_keys_are_not_for_the_slider(self):
        for key in ("Tab", "space", "Return", "Escape", "a", "5", "ISO_Left_Tab", ""):
            self.assertIsNone(M.step(50, key), key)

    def test_wheel(self):
        self.assertEqual(M.wheel_step(50, 1), 55)
        self.assertEqual(M.wheel_step(50, -1), 45)
        self.assertEqual(M.wheel_step(50, 120), 55)  # só o sinal vale (macOS manda delta pequeno)
        self.assertEqual(M.wheel_step(50, -3), 45)
        self.assertEqual(M.wheel_step(100, 1), 100)
        self.assertEqual(M.wheel_step(2, -1), 0)


class StateTest(unittest.TestCase):
    def test_defaults(self):
        m = M()
        self.assertEqual(m.levels, AudioLevels(100, 100, False, False))
        self.assertTrue(m.available)

    def test_initial_levels_clamped(self):
        m = M(AudioLevels(output_volume=250, input_volume=-3, output_muted=True))
        self.assertEqual(m.levels, AudioLevels(100, 0, True, False))

    def test_invalid_direction_raises(self):
        m = M()
        for call in (lambda: m.volume("x"), lambda: m.muted(""), lambda: m.set_volume("both", 5, commit=True),
                     lambda: m.set_muted("x", True), lambda: m.percent_text("x"), lambda: m.slider_text("x"),
                     lambda: m.label("x"), lambda: m.mute_text("x"), lambda: m.mute_hint("x"), lambda: m.slider_hint("x"),
                     lambda: m.toggled("x")):
            with self.assertRaises(ValueError):
                call()

    def test_set_volume_clamps_and_returns_value_to_send(self):
        m = M()
        self.assertEqual(m.set_volume("output", 140, commit=True), 100)
        self.assertEqual(m.set_volume("output", -9, commit=False), 0)
        self.assertEqual(m.volume("output"), 0)
        self.assertEqual(m.volume("input"), 100)

    def test_mute_toggle_and_independence_from_volume(self):
        m = M()
        m.set_volume("output", 37, commit=True)
        self.assertTrue(m.toggled("output"))
        self.assertFalse(m.muted("output"), "toggled não altera o estado")
        m.set_muted("output", True)
        self.assertTrue(m.muted("output"))
        self.assertFalse(m.muted("input"))
        self.assertEqual(m.volume("output"), 37)
        self.assertFalse(m.toggled("output"))

    def test_dragging_flag(self):
        m = M()
        m.set_volume("input", 70, commit=False)
        self.assertTrue(m.dragging("input"))
        self.assertFalse(m.dragging("output"))
        m.set_volume("input", 70, commit=True)
        self.assertFalse(m.dragging("input"))


class EventEchoTest(unittest.TestCase):
    def test_event_updates_when_idle_and_reports_change(self):
        m = M()
        self.assertTrue(m.apply_event(AudioLevels(40, 100, False, True)))
        self.assertEqual(m.levels, AudioLevels(40, 100, False, True))
        self.assertFalse(m.apply_event(AudioLevels(40, 100, False, True)), "sem mudança visível: False")

    def test_event_during_drag_does_not_move_slider(self):
        m = M()
        m.set_volume("output", 80, commit=False)
        m.set_volume("output", 60, commit=False)
        self.assertFalse(m.apply_event(AudioLevels(80, 100, False, False)))  # eco atrasado do 1º passo
        self.assertEqual(m.volume("output"), 60)
        m.apply_event(AudioLevels(70, 100, False, False))
        self.assertEqual(m.volume("output"), 60)

    def test_drag_does_not_block_the_other_direction(self):
        m = M()
        m.set_volume("output", 60, commit=False)
        self.assertTrue(m.apply_event(AudioLevels(60, 25, False, False)))
        self.assertEqual(m.volume("input"), 25)
        self.assertEqual(m.volume("output"), 60)

    def test_late_echoes_after_release_are_ignored_until_last_value_arrives(self):
        m = M()
        for v in (90, 70, 50):
            m.set_volume("output", v, commit=False)
        m.set_volume("output", 50, commit=True)  # solta em 50; a API ainda não confirmou nada
        for late in (90, 70):
            m.apply_event(AudioLevels(late, 100, False, False))
            self.assertEqual(m.volume("output"), 50, f"eco atrasado {late} fez o slider pular")
        m.apply_event(AudioLevels(50, 100, False, False))
        self.assertEqual(m.volume("output"), 50)
        # o controle de eco acabou: uma mudança externa (outro cliente da API) agora vale
        self.assertTrue(m.apply_event(AudioLevels(20, 100, False, False)))
        self.assertEqual(m.volume("output"), 20)

    def test_release_on_value_already_confirmed_does_not_wait_for_echo(self):
        m = M()
        m.set_volume("output", 60, commit=False)
        m.apply_event(AudioLevels(60, 100, False, False))  # a API já confirmou o último passo durante o arrasto
        m.set_volume("output", 60, commit=True)
        self.assertTrue(m.apply_event(AudioLevels(30, 100, False, False)))
        self.assertEqual(m.volume("output"), 30)

    def test_mute_event_applies_even_while_dragging(self):
        m = M()
        m.set_volume("output", 60, commit=False)
        m.apply_event(AudioLevels(100, 100, True, False))
        self.assertTrue(m.muted("output"))
        self.assertEqual(m.volume("output"), 60)

    def test_optimistic_mute_then_confirmation(self):
        m = M()
        m.set_muted("input", True)
        self.assertFalse(m.apply_event(AudioLevels(100, 100, False, True)), "o eco confirma o que já se vê")
        self.assertTrue(m.muted("input"))

    def test_event_volume_out_of_range_is_clamped(self):
        m = M()
        m.apply_event(AudioLevels(900, -4, False, False))
        self.assertEqual((m.volume("output"), m.volume("input")), (100, 0))


class TextTest(unittest.TestCase):
    def setUp(self):
        self.m = M(AudioLevels(80, 35, False, False))

    def test_labels(self):
        self.assertEqual((self.m.label("output"), self.m.label("input")), ("Som", "Microfone"))

    def test_percent_text(self):
        self.assertEqual(self.m.percent_text("output"), "80%")
        self.assertEqual(self.m.percent_text("input"), "35%")
        self.m.set_volume("input", 0, commit=True)
        self.assertEqual(self.m.percent_text("input"), "0%")
        self.m.set_volume("input", 100, commit=True)
        self.assertEqual(self.m.percent_text("input"), "100%")

    def test_muted_shows_word_not_percent(self):
        self.m.set_muted("output", True)
        self.assertEqual(self.m.percent_text("output"), "Mudo")
        self.assertEqual(self.m.percent_text("input"), "35%")

    def test_slider_text(self):
        self.assertEqual(self.m.slider_text("output"), "Som, 80%")
        self.m.set_muted("output", True)
        self.assertEqual(self.m.slider_text("output"), "Som, mudo")
        self.assertEqual(self.m.slider_text("input"), "Microfone, 35%")

    def test_mute_text_has_state_in_words(self):
        self.assertEqual(self.m.mute_text("input"), "Microfone, ativo")
        self.m.set_muted("input", True)
        self.assertEqual(self.m.mute_text("input"), "Microfone, mudo")

    def test_mute_hint_flips(self):
        self.assertEqual(self.m.mute_hint("output"), "Silenciar o som")
        self.assertEqual(self.m.mute_hint("input"), "Silenciar o microfone")
        self.m.set_muted("output", True)
        self.m.set_muted("input", True)
        self.assertEqual(self.m.mute_hint("output"), "Ativar o som")
        self.assertEqual(self.m.mute_hint("input"), "Ativar o microfone")

    def test_slider_hint_mentions_keys(self):
        self.assertIn("Home", self.m.slider_hint("output"))
        self.assertIn("som", self.m.slider_hint("output"))
        self.assertIn("microfone", self.m.slider_hint("input"))

    def test_without_audio_everything_says_so(self):
        m = M(AudioLevels(80, 35, True, False), available=False)
        for d in M.DIRECTIONS:
            self.assertEqual(m.percent_text(d), "Sem áudio")
            self.assertIn("sem áudio", m.slider_text(d))
            self.assertIn("sem áudio", m.mute_text(d))
            self.assertEqual(m.mute_hint(d), M.NO_AUDIO_HINT)
            self.assertEqual(m.slider_hint(d), M.NO_AUDIO_HINT)
        self.assertEqual(m.percent_text("output"), "Sem áudio", "mesmo mudo, o texto é 'Sem áudio'")

    def test_availability_back(self):
        m = M(available=False)
        m.available = True
        self.assertEqual(m.percent_text("output"), "100%")

    def test_texts_in_portuguese_without_english(self):
        for d in M.DIRECTIONS:
            for t in (self.m.label(d), self.m.mute_hint(d), self.m.slider_hint(d), self.m.mute_text(d)):
                self.assertNotRegex(t.lower(), r"\b(mute|volume level|speaker)\b")


if __name__ == "__main__":
    unittest.main()
