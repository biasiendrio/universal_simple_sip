"""Registro único (``AppSettings.single_registration``): só a conta ativa registra; clicar numa conta troca."""

from __future__ import annotations

import dataclasses
import json
import time
import unittest

from softphone.config.models import AppSettings, validate_app_settings
from softphone.config.store import ConfigError, ConfigStore, settings_from_dict, settings_to_dict
from softphone.core.events import LogLine, RegistrationChanged
from softphone.domain.enums import CallState, RegState
from tests.e2e_base import E2ECase
from tests.helpers import TmpHomeCase, make_account, wait_until

S = CallState


def is_unregister(msg) -> bool:
    return msg.get("Expires") == "0" or "expires=0" in (msg.get("Contact") or "")


class SingleRegistrationSettingsTest(TmpHomeCase):
    def test_default_is_true(self):
        self.assertTrue(AppSettings().single_registration)
        self.assertEqual(validate_app_settings(AppSettings()), [])

    def test_missing_in_file_means_true(self):
        data = settings_to_dict(AppSettings())
        del data["single_registration"]
        self.assertTrue(settings_from_dict(data).single_registration)

    def test_round_trip_false_and_true(self):
        store = ConfigStore(self.home)
        for value in (False, True):
            store.save(AppSettings(single_registration=value))
            self.assertEqual(json.loads(store.path.read_text(encoding="utf-8"))["single_registration"], value)
            self.assertEqual(store.load().single_registration, value)

    def test_invalid_type_in_file_is_rejected(self):
        data = settings_to_dict(AppSettings())
        for bad in ("sim", 1, 0, []):
            data["single_registration"] = bad
            with self.assertRaises(ConfigError, msg=repr(bad)):
                settings_from_dict(data)

    def test_validate_rejects_non_bool(self):
        self.assertTrue(validate_app_settings(AppSettings(single_registration="sim")))  # type: ignore[arg-type]
        self.assertTrue(validate_app_settings(AppSettings(single_registration=1)))  # type: ignore[arg-type]


class SingleRegistrationE2E(E2ECase):
    single_registration = True

    def setup_two(self, *, default: str | None = None, enabled_b: bool = True, home=None):
        """Duas contas com o serviço ainda parado; ``default`` é "a" ou "b". Devolve (a, b, ida, idb)."""
        a, b = self.server(), self.server(users={"1002": "pw2"})
        svc = self.build(home=home)
        self.svc = svc
        self._start_collector(svc.events)
        ida = svc.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=a.addr[1], password="pw"))
        idb = svc.set_account(make_account("1002", "pbx.test", server="127.0.0.1", port=b.addr[1], password="pw2",
                                           enabled=enabled_b))
        if default:
            svc.set_default_account({"a": ida, "b": idb}[default])
        svc.start()
        return a, b, ida, idb

    def state_of(self, account_id: str) -> RegState:
        return next(s.state for s in self.svc.get_account_statuses() if s.account_id == account_id)

    def reg_events(self, account_id: str) -> list[RegistrationChanged]:
        return [e for e in self.evs(RegistrationChanged) if e.account_id == account_id]

    # ---------------------------------------------------------------- início
    def test_start_registers_only_first_enabled_when_no_default(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        time.sleep(0.4)
        self.assertEqual(b.requests("REGISTER"), [], "a conta inativa não deve enviar REGISTER")
        self.assertEqual(self.state_of(idb), RegState.UNREGISTERED)
        self.assertEqual(self.reg_events(idb), [])
        self.assertTrue(self.svc._runtimes[idb].is_open, "o socket abre para permitir ligar manualmente")

    def test_start_registers_default_account(self):
        a, b, ida, idb = self.setup_two(default="b")
        self.wait_reg(idb, RegState.REGISTERED)
        time.sleep(0.4)
        self.assertEqual(a.requests("REGISTER"), [])
        self.assertEqual(self.state_of(ida), RegState.UNREGISTERED)

    def test_disabled_default_falls_back_to_first_enabled(self):
        a, b, ida, idb = self.setup_two(default="b", enabled_b=False)
        self.wait_reg(ida, RegState.REGISTERED)
        time.sleep(0.3)
        self.assertEqual(b.requests("REGISTER"), [])

    def test_multi_mode_registers_all(self):
        self.single_registration = False
        a, b, ida, idb = self.setup_two()
        self.svc.set_app_settings(dataclasses.replace(self.svc.get_app_settings(), single_registration=False))
        self.wait_reg(ida, RegState.REGISTERED)
        self.wait_reg(idb, RegState.REGISTERED)

    # ---------------------------------------------------------------- trocar de conta
    def test_register_b_unregisters_a_and_persists_default(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.register(idb)
        self.wait_reg(idb, RegState.REGISTERED)
        self.wait_reg(ida, RegState.UNREGISTERED)
        self.assertTrue(any(is_unregister(m) for m in a.requests("REGISTER")), "REGISTER expires=0 na conta anterior")
        wait_until(lambda: "1001" not in a.registrations)
        self.assertEqual(self.svc.get_default_account_id(), idb)
        self.assertEqual({s.account_id: s.is_default for s in self.svc.get_account_statuses()}, {ida: False, idb: True})
        wait_until(lambda: ConfigStore(self.home).load().default_account_id == idb, msg="default gravado")

    def test_default_survives_restart_and_only_it_registers(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.register(idb)
        self.wait_reg(idb, RegState.REGISTERED)
        wait_until(lambda: ConfigStore(self.home).load().default_account_id == idb)
        self.svc.stop()
        n_a = len(a.requests("REGISTER"))
        svc2 = self.build()
        self.svc = svc2
        svc2.start()
        wait_until(lambda: svc2.get_account_statuses()[1].state is RegState.REGISTERED)
        time.sleep(0.3)
        self.assertEqual(len(a.requests("REGISTER")), n_a, "a conta anterior não registra de novo")

    def test_register_same_active_account_does_not_unregister_it(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.register(ida)
        time.sleep(0.4)
        self.assertEqual(self.state_of(ida), RegState.REGISTERED)
        self.assertFalse(any(is_unregister(m) for m in a.requests("REGISTER")))
        self.assertEqual(b.requests("REGISTER"), [])

    def test_register_disabled_or_unknown_account_is_noop(self):
        a, b, ida, idb = self.setup_two(enabled_b=False)
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.register(idb)
        self.svc.register("acc-inexistente")
        time.sleep(0.4)
        self.assertEqual(self.state_of(ida), RegState.REGISTERED)
        self.assertEqual(b.requests("REGISTER"), [])
        self.assertEqual(self.svc.get_default_account_id(), None)

    def test_register_none_registers_only_active_account(self):
        a, b, ida, idb = self.setup_two(default="b")
        self.wait_reg(idb, RegState.REGISTERED)
        self.svc.unregister()
        self.wait_reg(idb, RegState.UNREGISTERED)
        self.svc.register(None)
        wait_until(lambda: self.state_of(idb) is RegState.REGISTERED)
        time.sleep(0.3)
        self.assertEqual(a.requests("REGISTER"), [])
        self.assertEqual(self.svc.get_default_account_id(), idb)

    def test_unregister_works_as_before(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.unregister(ida)
        self.wait_reg(ida, RegState.UNREGISTERED)
        self.assertTrue(any(is_unregister(m) for m in a.requests("REGISTER")))
        self.assertEqual(self.state_of(idb), RegState.UNREGISTERED)

    # ---------------------------------------------------------------- chamadas
    def test_active_call_survives_account_switch(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        cid = self.svc.call("100", ida)
        self.wait_call_state(cid, S.CONNECTED)
        fc = a.wait_call("100")
        fc.wait_rtp(3)
        self.svc.register(idb)
        self.wait_reg(idb, RegState.REGISTERED)
        self.wait_reg(ida, RegState.UNREGISTERED)
        time.sleep(0.3)
        self.assertEqual(self.last_state(cid).state, S.CONNECTED)
        self.assertEqual(a.requests("BYE"), [], "desregistrar não derruba o diálogo")
        self.assertTrue(self.svc._runtimes[ida].is_open, "o transporte da conta com chamada continua aberto")
        n = fc.rtp_count()
        wait_until(lambda: fc.rtp_count() > n + 3, msg="a mídia continua fluindo")
        self.svc.hangup(cid)
        self.wait_call_state(cid, S.ENDED)
        fc.wait_state("ended")
        self.assertTrue(a.requests("BYE"))

    def test_incoming_on_unregistered_account_socket_does_not_break_registered_one(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.register(idb)
        self.wait_reg(idb, RegState.REGISTERED)
        self.wait_reg(ida, RegState.UNREGISTERED)
        addr = self.client_addr(b, "1002")
        b.send_invite_to(addr, from_user="2000", to_user="1002")
        inc = self.wait_incoming()
        self.assertEqual(inc.account_id, idb)

    def test_automatic_call_uses_active_account(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.register(idb)
        self.wait_reg(idb, RegState.REGISTERED)
        cid = self.svc.call("100")
        self.wait_call_state(cid, S.CONNECTED)
        self.assertEqual(self.last_state(cid).account_id, idb)
        self.assertEqual(a.requests("INVITE"), [])
        self.assertTrue(b.requests("INVITE"))

    def test_manual_call_on_inactive_account_is_allowed_with_log_warning(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        cid = self.svc.call("100", idb)
        self.wait_call_state(cid, S.CONNECTED)
        self.assertEqual(self.last_state(cid).account_id, idb)
        self.assertTrue(any("não está registrada" in e.text for e in self.evs(LogLine)))
        self.assertEqual(b.requests("REGISTER"), [], "ligar não registra a conta")

    # ---------------------------------------------------------------- edição e configurações
    def test_editing_inactive_account_does_not_register_it(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        c = self.server(users={"1002": "pw2"})
        acc = self.svc.get_account(idb)
        acc.port = c.addr[1]  # campo de rede: reabre o socket
        self.svc.set_account(acc)
        time.sleep(0.5)
        self.assertEqual(c.requests("REGISTER"), [])
        self.assertEqual(self.state_of(idb), RegState.UNREGISTERED)

    def test_new_account_added_while_other_is_active_stays_unregistered(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        c = self.server(users={"1003": "pw3"})
        idc = self.svc.set_account(make_account("1003", "pbx.test", server="127.0.0.1", port=c.addr[1], password="pw3"))
        time.sleep(0.4)
        self.assertEqual(c.requests("REGISTER"), [])
        self.assertEqual(self.state_of(idc), RegState.UNREGISTERED)

    def test_turning_single_registration_on_unregisters_the_others(self):
        self.single_registration = False
        a, b, ida, idb = self.setup_two()
        self.svc.set_app_settings(dataclasses.replace(self.svc.get_app_settings(), single_registration=False))
        self.wait_reg(ida, RegState.REGISTERED)
        self.wait_reg(idb, RegState.REGISTERED)
        self.svc.set_app_settings(dataclasses.replace(self.svc.get_app_settings(), single_registration=True))
        self.wait_reg(idb, RegState.UNREGISTERED)
        self.wait_reg(ida, RegState.REGISTERED)  # o core re-registra a A via _register_single
        wait_until(lambda: ConfigStore(self.home).load().single_registration is True)

    def test_setting_false_is_persisted_and_multi_register_comes_back(self):
        a, b, ida, idb = self.setup_two()
        self.wait_reg(ida, RegState.REGISTERED)
        self.svc.set_app_settings(dataclasses.replace(self.svc.get_app_settings(), single_registration=False))
        wait_until(lambda: ConfigStore(self.home).load().single_registration is False)
        self.svc.register()  # None: todas as habilitadas
        self.wait_reg(idb, RegState.REGISTERED)
        self.assertEqual(self.state_of(ida), RegState.REGISTERED)


if __name__ == "__main__":
    unittest.main()
