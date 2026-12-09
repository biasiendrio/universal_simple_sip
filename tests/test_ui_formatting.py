"""Formatação de textos da UI (puro: sem Tk) (spec v2, §11.3)."""

from __future__ import annotations

import unittest
from datetime import timedelta, timezone

from softphone.domain.enums import CallState, EndReason, RegState
from softphone.ui import formatting as f


class DurationTest(unittest.TestCase):
    def test_formats(self):
        cases = [(0, "00:00"), (5, "00:05"), (59.9, "00:59"), (60, "01:00"), (125, "02:05"), (3599, "59:59"),
                 (3600, "1:00:00"), (3725, "1:02:05"), (36000, "10:00:00")]
        for secs, text in cases:
            self.assertEqual(f.format_duration(secs), text, secs)

    def test_none_and_negative(self):
        self.assertEqual(f.format_duration(None), "00:00")
        self.assertEqual(f.format_duration(-5), "00:00")

    def test_elapsed(self):
        self.assertEqual(f.elapsed_text(None, 1000), "")
        self.assertEqual(f.elapsed_text(1000.0, 1065.9), "01:05")
        self.assertEqual(f.elapsed_text(1000.0, 900.0), "00:00")  # relógio recuou: nunca negativo


class DisplayNameTest(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(f.display_name("Ana", "1002"), "Ana (1002)")
        self.assertEqual(f.display_name("1002", "1002"), "1002")
        self.assertEqual(f.display_name("", "1002"), "1002")
        self.assertEqual(f.display_name("Ana", ""), "Ana")
        self.assertEqual(f.display_name("", ""), "Desconhecido")
        self.assertEqual(f.display_name("  Ana ", " 1002 "), "Ana (1002)")
        self.assertEqual(f.display_name(None, None), "Desconhecido")  # type: ignore[arg-type]


class StateTextTest(unittest.TestCase):
    def test_every_call_state_has_text(self):
        for s in CallState:
            self.assertTrue(f.call_state_text(s), s)
            self.assertIn(s, f.CALL_STATE_TEXT)

    def test_every_reg_state_has_text_and_color(self):
        for s in RegState:
            self.assertTrue(f.reg_state_text(s), s)
            self.assertIn(f.reg_chip_color(s), f.CHIP_COLORS)

    def test_special_states(self):
        self.assertEqual(f.call_state_text(CallState.INCOMING, waiting=True), "Chamada em espera (toque)")
        self.assertEqual(f.call_state_text(CallState.INCOMING), "Recebendo chamada")
        self.assertIn("áudio do servidor", f.call_state_text(CallState.RINGING, early_media=True))
        self.assertIn("outro lado em espera", f.call_state_text(CallState.CONNECTED, remote_hold=True))
        self.assertEqual(f.call_state_text(CallState.ENDED, reason="Ocupado"), "Encerrada: Ocupado")
        self.assertEqual(f.call_state_text(CallState.ENDED), "Encerrada")
        self.assertEqual(f.call_state_text(CallState.HELD), "Em espera")

    def test_flags_only_apply_to_their_state(self):
        self.assertEqual(f.call_state_text(CallState.HELD, waiting=True, early_media=True, remote_hold=True), "Em espera")
        self.assertEqual(f.call_state_text(CallState.CONNECTED, reason="x"), "Em chamada")

    def test_color_never_the_only_signal(self):
        # cada estado de registro tem TEXTO distinto (a cor sozinha não basta)
        texts = {f.reg_state_text(s) for s in RegState}
        self.assertEqual(len(texts), len(RegState))

    def test_chip_colors_mapping(self):
        self.assertEqual(f.reg_chip_color(RegState.REGISTERED), "green")
        self.assertEqual(f.reg_chip_color(RegState.REGISTERING), "yellow")
        self.assertEqual(f.reg_chip_color(RegState.UNREGISTERING), "yellow")
        self.assertEqual(f.reg_chip_color(RegState.FAILED), "red")
        self.assertEqual(f.reg_chip_color(RegState.UNREGISTERED), "gray")
        self.assertEqual(f.reg_chip_color(RegState.REGISTERED, enabled=False), "gray")


class EndReasonTest(unittest.TestCase):
    def test_every_end_reason_has_text(self):
        for r in EndReason:
            self.assertIn(r.value, f.END_REASON_TEXT, r)
            self.assertTrue(f.end_reason_text(r))

    def test_with_code_enum_and_str(self):
        self.assertEqual(f.end_reason_text(EndReason.BUSY, 486), "Ocupado (486)")
        self.assertEqual(f.end_reason_text("BUSY", 486), "Ocupado (486)")
        self.assertEqual(f.end_reason_text("BUSY"), "Ocupado")
        self.assertEqual(f.end_reason_text("BUSY", 0), "Ocupado")
        self.assertEqual(f.end_reason_text(None, 486), "")
        self.assertEqual(f.end_reason_text("DESCONHECIDO"), "DESCONHECIDO")

    def test_history_direction_and_result(self):
        self.assertEqual(f.history_direction_text("in"), "Recebida")
        self.assertEqual(f.history_direction_text("out"), "Realizada")
        self.assertEqual(f.history_direction_text("missed"), "Perdida")
        self.assertEqual(f.history_result_text("missed", ""), "Perdida")
        self.assertEqual(f.history_result_text("in", None), "Concluída")
        self.assertEqual(f.history_result_text("in", "REMOTE_HANGUP"), "Encerrada pelo outro lado")


class DatesTest(unittest.TestCase):
    def test_started_at_utc_to_given_tz(self):
        brt = timezone(timedelta(hours=-3))
        self.assertEqual(f.format_started_at("2026-01-02T10:30:00+00:00", brt), "02/01/2026 07:30")
        self.assertEqual(f.format_started_at("2026-01-02T10:30:00", timezone.utc), "02/01/2026 10:30")  # sem fuso = UTC

    def test_empty_and_invalid(self):
        self.assertEqual(f.format_started_at(""), "")
        self.assertEqual(f.format_started_at("não é data"), "não é data")


class AccountTextTest(unittest.TestCase):
    def test_endpoint_and_label(self):
        self.assertEqual(f.account_endpoint("1001", "pbx.x"), "1001@pbx.x")
        self.assertEqual(f.account_endpoint("1001", "", "10.0.0.1"), "1001@10.0.0.1")
        self.assertEqual(f.account_endpoint("1001", ""), "1001")
        self.assertEqual(f.account_label_of("Casa", "1001", "pbx.x"), "Casa")
        self.assertEqual(f.account_label_of("  ", "1001", "pbx.x"), "1001@pbx.x")

    def test_waiting_banner(self):
        self.assertEqual(f.waiting_banner("Ana", "1002", "Casa"), "Chamada em espera de Ana (1002) na conta Casa")
        self.assertEqual(f.waiting_banner("", "1002", ""), "Chamada em espera de 1002")

    def test_secret_warning(self):
        first, second = f.secret_warning("file", "/x/secrets.json")
        self.assertIn("texto claro", first)
        self.assertIn("/x/secrets.json", first)
        self.assertIn("0600", first)
        self.assertIn("UDP", second)
        first, _ = f.secret_warning("keyring", "SecretService")
        self.assertIn("chaveiro", first)
        self.assertNotIn("texto claro", first)


if __name__ == "__main__":
    unittest.main()
