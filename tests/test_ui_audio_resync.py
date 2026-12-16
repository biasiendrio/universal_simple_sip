"""``AudioLevelsModel.resync`` / ``DialpadView.resync_levels`` e a proteção de eco do mudo (viewmodel sem Tk + Discador)."""

from __future__ import annotations

import unittest
from unittest import mock

from softphone.core.events import AudioLevels
from softphone.ui.viewmodel import AudioLevelsModel as M
from tests.test_ui_volume import HAS_DISPLAY, SKIP, _AppBase


def L(ov=100, iv=100, om=False, im=False):
    return AudioLevels(ov, iv, om, im)


class ResyncModelTest(unittest.TestCase):
    def test_clears_drag_and_applies_levels(self):
        m = M(L())
        m.set_volume("output", 40, commit=False)
        self.assertTrue(m.dragging("output"))
        changed = m.resync(L(70, 20, True, False))
        self.assertTrue(changed)
        self.assertFalse(m.dragging("output"))
        self.assertEqual((m.volume("output"), m.volume("input")), (70, 20))
        self.assertEqual((m.muted("output"), m.muted("input")), (True, False))

    def test_volume_echo_filter_is_dropped_after_rejection(self):
        m = M(L())
        m.set_volume("output", 95, commit=True)  # espera o eco 95; a API recusou
        m.resync(L())
        self.assertTrue(m.apply_event(L(60)), "evento seguinte não pode ficar preso ao 95 esperado")
        self.assertEqual(m.volume("output"), 60)

    def test_mute_echo_filter_is_dropped_after_rejection(self):
        m = M(L())
        m.set_muted("input", True)
        m.resync(L())
        self.assertFalse(m.muted("input"))
        m.apply_event(L(im=True))
        self.assertTrue(m.muted("input"), "o mudo vindo da API volta a ser aceito")

    def test_resync_returns_false_when_nothing_changed(self):
        m = M(L(50, 50, False, False))
        self.assertFalse(m.resync(L(50, 50, False, False)))

    def test_resync_after_rejected_mute_reverts_model(self):
        m = M(L())
        m.set_muted("output", True)
        self.assertTrue(m.muted("output"))
        self.assertTrue(m.resync(L()))
        self.assertFalse(m.muted("output"))

    def test_resync_clamps_levels(self):
        m = M(L())
        m.resync(L(250, -5))
        self.assertEqual((m.volume("output"), m.volume("input")), (100, 0))


class MuteEchoTest(unittest.TestCase):
    def test_single_click_ignores_stale_echo_until_expected_arrives(self):
        m = M(L())
        m.set_muted("output", True)
        m.apply_event(L(om=False))  # eco de algo anterior
        self.assertTrue(m.muted("output"), "não pisca de volta para 'ativo'")
        m.apply_event(L(om=True))
        self.assertTrue(m.muted("output"))
        m.apply_event(L(om=True))
        self.assertTrue(m.muted("output"))

    def test_unmute_click_ignores_stale_muted_echo(self):
        m = M()
        m.apply_event(L(om=True))
        m.set_muted("output", False)
        m.apply_event(L(om=True))
        self.assertFalse(m.muted("output"))
        m.apply_event(L(om=False))
        self.assertFalse(m.muted("output"))

    def test_unmute_click_after_constructor_with_muted_api_ignores_stale_echo(self):
        # o Discador abre com a API já muda (levels=api.get_audio_levels()): o construtor deve confirmar o mudo inicial
        m = M(L(om=True, im=True))
        m.set_muted("output", False)
        m.apply_event(L(om=True, im=True))  # eco atrasado do estado antigo
        self.assertFalse(m.muted("output"))
        self.assertTrue(m.muted("input"))
        m.apply_event(L(om=False, im=True))
        self.assertFalse(m.muted("output"))

    def test_mute_guard_is_per_direction(self):
        m = M(L())
        m.set_muted("output", True)
        m.apply_event(L(im=True))  # o microfone muda por fora, sem relação com o clique no som
        self.assertTrue(m.muted("input"))
        self.assertTrue(m.muted("output"))

    def test_double_click_converges_to_final_state(self):
        """Dois cliques rápidos (mudo e volta): a API emite True e depois False. Limitação conhecida (A,B,A): o eco
        intermediário pode aparecer por um instante; o que se exige é terminar no estado final e sem ficar preso."""
        m = M(L())
        m.set_muted("output", m.toggled("output"))  # True
        m.set_muted("output", m.toggled("output"))  # False
        for ev in (L(om=True), L(om=False)):
            m.apply_event(ev)
        self.assertFalse(m.muted("output"))
        m.apply_event(L(om=True))  # mudo vindo de fora é aceito depois (nada ficou preso)
        self.assertTrue(m.muted("output"))

    def test_double_click_when_api_never_emits_stays_final(self):
        m = M(L())
        m.set_muted("output", True)
        m.set_muted("output", False)
        m.apply_event(L())
        self.assertFalse(m.muted("output"))


@unittest.skipUnless(HAS_DISPLAY, SKIP)
class ResyncUiTest(_AppBase):
    def test_rejected_mute_shows_api_state_and_later_events_work(self):
        from softphone.core.api import AccountError

        self.api.set_muted = mock.Mock(side_effect=AccountError("recusado"))
        with mock.patch.object(self.app, "_status_message") as msg:
            self.rows["output"]["mute"].invoke()
            self.pump()
        msg.assert_called_once_with("recusado")
        self.assertFalse(self.d.audio.muted("output"))
        self.assertFalse(self.rows["output"]["mute"].muted)
        self.assertFalse(self.rows["output"]["slider"].muted)
        self.assertEqual(self.rows["output"]["value"].cget("text"), "100%")
        self.assertIn("ativo", self.rows["output"]["mute"].text)
        del self.api.set_muted  # volta ao método real
        self.api.set_muted("output", True)
        self.pump(lambda: self.rows["output"]["mute"].muted)
        self.assertEqual(self.rows["output"]["value"].cget("text"), "Mudo")

    def test_rejected_volume_during_drag_reverts_slider_text_and_drag_flag(self):
        from softphone.core.api import AccountError

        self.api.set_volume = mock.Mock(side_effect=AccountError("recusado"))
        sl = self.rows["output"]["slider"]
        with mock.patch.object(self.app, "_status_message"):
            left, right = sl._geometry(sl.winfo_width())
            sl.event_generate("<ButtonPress-1>", x=int((left + right) / 2), y=18)
            self.pump()
        self.assertFalse(self.d.audio.dragging("output"))
        self.assertEqual(sl.value, 100)
        self.assertEqual(self.rows["output"]["value"].cget("text"), "100%")
        sl.event_generate("<ButtonRelease-1>", x=int((left + right) / 2), y=18)
        self.pump()
        self.assertEqual(sl.value, 100)

    def test_resync_levels_applies_given_levels_to_widgets(self):
        self.d.resync_levels(L(33, 44, True, False))
        self.assertEqual(self.rows["output"]["slider"].value, 33)
        self.assertEqual(self.rows["input"]["slider"].value, 44)
        self.assertEqual(self.rows["output"]["value"].cget("text"), "Mudo")
        self.assertEqual(self.rows["input"]["value"].cget("text"), "44%")
        self.assertTrue(self.rows["output"]["mute"].muted)

    def test_rejected_volume_message_not_shown_on_success(self):
        with mock.patch.object(self.app, "_status_message") as msg:
            self.rows["output"]["mute"].invoke()
            self.pump(lambda: self.api.get_audio_levels().output_muted)
        msg.assert_not_called()

    def test_mute_double_click_through_api_converges(self):
        m = self.rows["output"]["mute"]
        m.invoke()
        m.invoke()
        self.pump(lambda: not self.api.get_audio_levels().output_muted)
        self.pump()
        self.assertFalse(m.muted)
        self.assertFalse(self.d.audio.muted("output"))
        self.assertEqual(self.rows["output"]["value"].cget("text"), "100%")

    def test_mute_single_click_does_not_flash_back_through_api(self):
        m = self.rows["output"]["mute"]
        states = []
        orig = self.d.set_levels

        def spy(levels):
            orig(levels)
            states.append(self.d.audio.muted("output"))

        self.d.set_levels = spy
        m.invoke()
        self.pump(lambda: self.api.get_audio_levels().output_muted)
        self.pump()
        self.assertTrue(m.muted)
        self.assertNotIn(False, states, f"voltou a 'ativo' no meio: {states}")


if __name__ == "__main__":
    unittest.main()
