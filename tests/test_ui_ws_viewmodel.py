"""Caminho de registro (WebSocket/SIP) em formatting, viewmodel e no serviço simulado. Sem Tk."""

from __future__ import annotations

import unittest

from softphone.config.models import Account
from softphone.core.api import AccountStatus
from softphone.core.events import RegistrationChanged
from softphone.domain.enums import RegState
from softphone.ui import formatting as f
from softphone.ui import viewmodel as vm
from tests.helpers import wait_until


class PathTextTest(unittest.TestCase):
    def test_texts(self):
        self.assertEqual(f.reg_path_text("ws"), "WebSocket")
        self.assertEqual(f.reg_path_text("sip"), "SIP")
        self.assertEqual(f.reg_path_text("sip", fallback=True), "SIP (WebSocket falhou)")
        self.assertEqual(f.reg_path_text(""), "")
        self.assertEqual(f.reg_path_text("xyz"), "")
        self.assertEqual(f.reg_path_text("ws", fallback=True), "WebSocket")

    def test_never_uses_colon(self):
        for p in ("ws", "sip", ""):
            for fb in (False, True):
                self.assertNotIn(":", f.reg_path_text(p, fb))


class RowTest(unittest.TestCase):
    def setUp(self):
        self.acc = Account(id="a", username="1001", domain="pbx.x", label="Casa")
        self.m = vm.AccountsViewModel()

    def row(self, state, **kw):
        base = dict(code=None, reason="", has_password=True, is_default=False, active_calls=0)
        base.update(kw)
        self.m.load([self.acc], [AccountStatus("a", state, **base)])
        return self.m.rows[0]

    def test_defaults(self):
        r = vm.AccountRow(self.acc)
        self.assertEqual((r.path, r.path_note), ("", ""))

    def test_registered_texts(self):
        self.assertEqual(self.row(RegState.REGISTERED).state_text, "Registrada")  # sem WebSocket: igual a antes
        self.assertEqual(self.row(RegState.REGISTERED, path="ws").state_text, "Registrada · WebSocket")
        self.assertEqual(self.row(RegState.REGISTERED, path="sip").state_text, "Registrada · SIP")
        self.assertEqual(self.row(RegState.REGISTERED, path="sip", path_note="WebSocket indisponível: recusada").state_text,
                         "Registrada · SIP (WebSocket falhou)")

    def test_registering_text(self):
        self.assertEqual(self.row(RegState.REGISTERING, path="ws").state_text, "Registrando · WebSocket...")
        self.assertEqual(self.row(RegState.REGISTERING).state_text, f.reg_state_text(RegState.REGISTERING))
        self.assertEqual(self.row(RegState.REGISTERING, path="sip").state_text, f.reg_state_text(RegState.REGISTERING))

    def test_failed_text_keeps_reason(self):
        r = self.row(RegState.FAILED, reason="WebSocket: recusada; SIP: 403", path="sip")
        self.assertEqual(r.state_text, "Falhou: WebSocket: recusada; SIP: 403")

    def test_other_states_unaffected_by_path(self):
        for st in (RegState.UNREGISTERED, RegState.UNREGISTERING):
            self.assertEqual(self.row(st, path="ws").state_text, f.reg_state_text(st))

    def test_chip_label_cut_at_first_colon_keeps_path(self):
        # status_bar usa state_text.split(":")[0]: o caminho precisa estar antes de qualquer ":"
        for path, note in (("ws", ""), ("sip", ""), ("sip", "WebSocket indisponível: x")):
            short = self.row(RegState.REGISTERED, path=path, path_note=note).state_text.split(":")[0]
            self.assertIn(f.reg_path_text(path, bool(note)), short)
        self.assertEqual(self.row(RegState.REGISTERING, path="ws").state_text.split(":")[0], "Registrando · WebSocket...")

    def test_path_is_text_not_only_color(self):
        a = self.row(RegState.REGISTERED, path="ws").state_text
        b = self.row(RegState.REGISTERED, path="sip", path_note="n").state_text
        self.assertNotEqual(a, b)
        self.assertEqual(self.row(RegState.REGISTERED, path="ws").color_key, self.row(RegState.REGISTERED, path="sip").color_key)

    def test_chip_hint(self):
        self.assertEqual(self.row(RegState.REGISTERED).chip_hint, "Conta registrada")
        self.assertEqual(self.row(RegState.REGISTERED, path="ws").chip_hint, "Conta registrada via WebSocket")
        self.assertEqual(self.row(RegState.REGISTERED, path="sip").chip_hint, "Conta registrada via SIP")
        note = "WebSocket indisponível: conexão recusada"
        self.assertEqual(self.row(RegState.REGISTERED, path="sip", path_note=note).chip_hint, f"Conta registrada ({note})")
        self.assertEqual(self.row(RegState.REGISTERING, path="ws").chip_hint, "Registrando...")
        self.assertIn("registrar", self.row(RegState.FAILED, path="ws").chip_hint.lower())

    def test_disabled_account_ignores_path(self):
        self.acc.enabled = False
        r = self.row(RegState.REGISTERED, path="ws")
        self.assertEqual(r.state_text, "Desabilitada")
        self.assertIn("desabilitada", r.chip_hint.lower())

    def test_apply_event_updates_and_clears_path(self):
        self.row(RegState.UNREGISTERED)
        self.assertTrue(self.m.apply(RegistrationChanged("a", RegState.REGISTERED, 200, "OK", "sip", "WebSocket indisponível: x")))
        r = self.m.get("a")
        self.assertEqual((r.path, r.path_note), ("sip", "WebSocket indisponível: x"))
        self.assertTrue(self.m.apply(RegistrationChanged("a", RegState.UNREGISTERED)))
        self.assertEqual((self.m.get("a").path, self.m.get("a").path_note), ("", ""))

    def test_load_accepts_status_objects_without_path_attributes(self):
        from types import SimpleNamespace

        old = SimpleNamespace(account_id="a", state=RegState.REGISTERED, code=None, reason="", has_password=True,
                              is_default=False, active_calls=0)
        self.m.load([self.acc], [old])
        self.assertEqual(self.m.rows[0].path, "")


class DevFakeTest(unittest.TestCase):
    def make(self):
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=30.0, autoplay=False)
        api.start()
        self.addCleanup(api.stop)
        return api

    def reg(self, api, url):
        aid = api.set_account(Account(username="2001", domain="x.test", password="pw", ws_url=url))
        api.register(aid)
        wait_until(lambda: next(s for s in api.get_account_statuses() if s.account_id == aid).state is RegState.REGISTERED,
                   4.0, msg="registro simulado")
        return aid, next(s for s in api.get_account_statuses() if s.account_id == aid)

    def test_no_url_has_no_path(self):
        _, st = self.reg(self.make(), "")
        self.assertEqual((st.path, st.path_note), ("", ""))

    def test_url_registers_over_ws(self):
        _, st = self.reg(self.make(), "wss://pbx.example/ws")
        self.assertEqual((st.path, st.path_note), ("ws", ""))

    def test_url_with_falha_simulates_fallback(self):
        _, st = self.reg(self.make(), "wss://falha.example/ws")
        self.assertEqual(st.path, "sip")
        self.assertTrue(st.path_note.startswith("WebSocket indisponível"))

    def test_events_carry_path(self):
        api = self.make()
        self.reg(api, "wss://pbx.example/ws")
        evs = []
        while not api.events.empty():
            evs.append(api.events.get_nowait())
        regs = [e for e in evs if isinstance(e, RegistrationChanged)]
        self.assertTrue(regs)
        self.assertEqual(regs[-1].path, "ws")

    def test_fake_rejects_bad_url_like_real_service(self):
        from softphone.core.api import AccountError

        api = self.make()
        with self.assertRaises(AccountError):
            api.set_account(Account(username="2002", domain="x.test", password="pw", ws_url="http://nao"))


if __name__ == "__main__":
    unittest.main()
