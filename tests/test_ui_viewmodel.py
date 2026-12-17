"""CallsViewModel / button_states / AccountsViewModel (puros, sem Tk) (spec v2, §11.3)."""

from __future__ import annotations

import unittest

from softphone.config.models import Account
from softphone.core.api import AccountStatus
from softphone.core.events import CallStateChanged, IncomingCall, RegistrationChanged
from softphone.domain.enums import CallState, Direction, RegState
from softphone.ui import viewmodel as vm

S = CallState


def ev(cid, state, *, active=False, number="100", name="", acc="acc-a", label="Conta A", direction=Direction.OUT, **kw):
    return CallStateChanged(account_id=acc, call_id=cid, state=state, direction=direction, remote_number=number,
                            remote_name=name, is_active=active, account_label=label, **kw)


def inc(cid, number="3000", name="", acc="acc-b", waiting=False, label="Conta B"):
    return IncomingCall(account_id=acc, call_id=cid, remote_uri="sip:x@y", remote_name=name, remote_number=number,
                        waiting=waiting, account_label=label)


def acts(item):
    return [(b.action, b.enabled) for b in vm.button_states(item)]


class ButtonStatesTest(unittest.TestCase):
    def item(self, state, **kw):
        return vm.CallItem(call_id="c", state=state, **kw)

    def test_incoming_plain(self):
        bs = vm.button_states(self.item(S.INCOMING))
        self.assertEqual([b.action for b in bs], [vm.ANSWER, vm.REJECT])
        self.assertTrue(bs[0].emphasized)

    def test_incoming_waiting_has_three_actions(self):
        bs = vm.button_states(self.item(S.INCOMING, waiting=True))
        self.assertEqual([b.action for b in bs], [vm.ANSWER_HOLD, vm.ANSWER_END, vm.REJECT])
        self.assertTrue(all(b.enabled for b in bs))

    def test_connected_active_vs_not(self):
        self.assertEqual(acts(self.item(S.CONNECTED, is_active=True)), [(vm.MUTE, True), (vm.HOLD, True), (vm.TRANSFER, True), (vm.HANGUP, True)])
        self.assertEqual(acts(self.item(S.CONNECTED, is_active=False)), [(vm.MUTE, False), (vm.HOLD, False), (vm.TRANSFER, False), (vm.HANGUP, True)])

    def test_mute_label_toggles(self):
        self.assertEqual(vm.button_states(self.item(S.CONNECTED, is_active=True, muted=False))[0].label, "Mudo")
        self.assertEqual(vm.button_states(self.item(S.CONNECTED, is_active=True, muted=True))[0].label, "Ativar som")

    def test_held(self):
        self.assertEqual(acts(self.item(S.HELD)), [(vm.RESUME, True), (vm.TRANSFER, True), (vm.HANGUP, True)])
        b = vm.button_states(self.item(S.HELD, attention=True))[0]
        self.assertTrue(b.emphasized)
        b = vm.button_states(self.item(S.HELD, resume_blocked=True))[0]
        self.assertFalse(b.enabled)
        self.assertEqual(b.hint, "Termine ou cancele a chamada atual")

    def test_pending_states_only_hangup(self):
        for s in (S.DIALING, S.RINGING, S.ANSWERING):
            self.assertEqual(acts(self.item(s)), [(vm.HANGUP, True)], s)

    def test_terminating_cancelling_disabled(self):
        for s in (S.TERMINATING, S.CANCELLING):
            self.assertEqual(acts(self.item(s)), [(vm.HANGUP, False)], s)

    def test_ended_and_idle_no_buttons(self):
        for s in (S.ENDED, S.IDLE):
            self.assertEqual(vm.button_states(self.item(s)), [])

    def test_every_state_returns_list_of_specs(self):
        for s in S:
            self.assertIsInstance(vm.button_states(self.item(s)), list)


class CallsViewModelTest(unittest.TestCase):
    def setUp(self):
        self.m = vm.CallsViewModel()

    def test_apply_creates_and_updates(self):
        self.assertTrue(self.m.apply(ev("a", S.DIALING, active=True)))
        self.assertEqual(len(self.m), 1)
        self.m.apply(ev("a", S.CONNECTED, active=True, connected_at=123.0, muted=True))
        it = self.m.get("a")
        self.assertEqual((it.state, it.connected_at, it.muted), (S.CONNECTED, 123.0, True))
        self.assertEqual(len(self.m), 1)

    def test_ended_removes(self):
        self.m.apply(ev("a", S.CONNECTED, active=True))
        self.assertTrue(self.m.apply(ev("a", S.ENDED)))
        self.assertEqual(len(self.m), 0)
        self.assertFalse(self.m.apply(ev("zzz", S.ENDED)))  # sem linha: nada muda

    def test_ignores_unknown_events(self):
        self.assertFalse(self.m.apply(object()))
        self.assertFalse(self.m.apply(RegistrationChanged("acc", RegState.REGISTERED)))

    def test_is_active_is_authoritative_not_deduced(self):
        self.m.apply(ev("a", S.CONNECTED, active=True))
        self.m.apply(ev("b", S.CONNECTED, active=False))
        self.assertEqual(self.m.active.call_id, "a")
        self.m.apply(ev("a", S.HELD, active=False, on_hold=True))
        self.m.apply(ev("b", S.CONNECTED, active=True))
        self.assertEqual(self.m.active.call_id, "b")

    def test_ordering_active_incoming_held_others_by_arrival(self):
        self.m.apply(ev("h1", S.HELD))
        self.m.apply(ev("d", S.DIALING))
        self.m.apply(inc("i1"))
        self.m.apply(ev("act", S.CONNECTED, active=True))
        self.m.apply(ev("h2", S.HELD))
        order = [r.call_id for r in self.m.rows]
        self.assertEqual(order, ["act", "i1", "h1", "h2", "d"])

    def test_waiting_is_derived_from_having_an_active_call(self):
        self.m.apply(ev("a", S.CONNECTED, active=True))
        self.m.apply(inc("w", waiting=False))  # o flag do evento não manda: a ativa manda
        self.assertTrue(self.m.get("w").waiting)
        self.assertEqual([r.call_id for r in self.m.waiting_calls], ["w"])
        self.m.apply(ev("a", S.ENDED))
        self.assertFalse(self.m.get("w").waiting)  # a ativa acabou: vira toque normal
        self.assertEqual(self.m.waiting_calls, [])

    def test_incoming_not_waiting_without_active(self):
        self.m.apply(inc("w", waiting=True))
        self.assertFalse(self.m.get("w").waiting)

    def test_attention_on_held_without_active(self):
        self.m.apply(ev("a", S.HELD))
        self.assertTrue(self.m.get("a").attention)
        self.m.apply(ev("b", S.CONNECTED, active=True))
        self.assertFalse(self.m.get("a").attention)
        self.m.apply(ev("b", S.ENDED))
        self.assertTrue(self.m.get("a").attention)

    def test_resume_blocked_when_active_is_pending(self):
        self.m.apply(ev("a", S.HELD))
        for s in (S.DIALING, S.RINGING, S.ANSWERING):
            self.m.apply(ev("b", s, active=True))
            self.assertTrue(self.m.get("a").resume_blocked, s)
        self.m.apply(ev("b", S.CONNECTED, active=True))
        self.assertFalse(self.m.get("a").resume_blocked)

    def test_active_connected_only_when_connected(self):
        self.m.apply(ev("a", S.DIALING, active=True))
        self.assertIsNone(self.m.active_connected)
        self.m.apply(ev("a", S.CONNECTED, active=True))
        self.assertEqual(self.m.active_connected.call_id, "a")

    def test_load_snapshot_replaces_previous(self):
        self.m.apply(ev("old", S.CONNECTED, active=True))
        self.m.load([ev("x", S.HELD), ev("y", S.CONNECTED, active=True)])
        self.assertEqual({r.call_id for r in self.m.rows}, {"x", "y"})

    def test_banner(self):
        self.assertEqual(self.m.banner(), "")
        self.m.apply(ev("a", S.CONNECTED, active=True))
        self.m.apply(inc("w1", name="Ana", number="3000"))
        self.assertEqual(self.m.banner(), "Chamada em espera de Ana (3000) na conta Conta B")
        self.m.apply(inc("w2", number="4000"))
        self.assertTrue(self.m.banner().endswith("(+1)"))

    def test_item_texts(self):
        self.m.apply(ev("a", S.CONNECTED, active=True, name="Ana", number="1002", remote_hold=True))
        it = self.m.get("a")
        self.assertEqual(it.title, "Ana (1002)")
        self.assertIn("outro lado em espera", it.state_text)

    def test_incoming_then_state_event_keeps_direction(self):
        self.m.apply(inc("i"))
        self.assertEqual(self.m.get("i").direction, Direction.IN)
        self.m.apply(ev("i", S.INCOMING, direction=Direction.IN, number="3000", acc="acc-b"))
        self.assertEqual(len(self.m), 1)
        self.assertEqual(self.m.get("i").state, S.INCOMING)

    def test_event_sequence_never_two_active_rows(self):
        seq = [ev("a", S.CONNECTED, active=True), ev("a", S.HELD), ev("b", S.DIALING, active=True), ev("b", S.CONNECTED, active=True),
               ev("b", S.HELD), ev("a", S.CONNECTED, active=True), ev("a", S.ENDED)]
        for e in seq:
            self.m.apply(e)
            self.assertLessEqual(len([r for r in self.m.rows if r.is_active]), 1)


class HasCallsTest(unittest.TestCase):
    def setUp(self):
        self.m = vm.CallsViewModel()

    def test_empty_has_no_calls(self):
        self.assertFalse(self.m.has_calls)

    def test_one_call(self):
        self.m.apply(ev("a", S.DIALING, active=True))
        self.assertTrue(self.m.has_calls)

    def test_many_calls_and_incoming_count(self):
        self.m.apply(ev("a", S.CONNECTED, active=True))
        self.m.apply(ev("b", S.HELD))
        self.m.apply(inc("c"))
        self.assertTrue(self.m.has_calls)
        self.assertEqual(len(self.m), 3)

    def test_incoming_alone_shows_panel(self):
        self.m.apply(inc("c"))
        self.assertTrue(self.m.has_calls)

    def test_after_all_end_is_false_again(self):
        self.m.apply(ev("a", S.CONNECTED, active=True))
        self.m.apply(ev("b", S.HELD))
        self.m.apply(ev("a", S.ENDED))
        self.assertTrue(self.m.has_calls)  # ainda resta a "b"
        self.m.apply(ev("b", S.ENDED))
        self.assertFalse(self.m.has_calls)

    def test_ended_event_for_unknown_call_keeps_false(self):
        self.m.apply(ev("zzz", S.ENDED))
        self.assertFalse(self.m.has_calls)

    def test_load_snapshot_and_reload_empty(self):
        self.m.load([ev("a", S.CONNECTED, active=True)])
        self.assertTrue(self.m.has_calls)
        self.m.load([])
        self.assertFalse(self.m.has_calls)


class DialpadModelTest(unittest.TestCase):
    M = vm.DialpadModel

    def test_keys_layout_3x4(self):
        self.assertEqual(self.M.KEYS, ("1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"))
        self.assertEqual(len(set(self.M.KEYS)), 12)

    def test_clamp_to_20(self):
        self.assertEqual(self.M.MAX_LEN, 20)
        self.assertEqual(self.M.clamp("1" * 25), "1" * 20)
        self.assertEqual(self.M.clamp("1" * 20), "1" * 20)
        self.assertEqual(self.M.clamp(""), "")

    def test_can_call_only_requires_non_empty(self):
        self.assertFalse(self.M.can_call(""))
        self.assertFalse(self.M.can_call("   "))
        self.assertTrue(self.M.can_call("0"))
        # campo aceita qualquer texto (decisão 7): URI, letras, símbolos
        self.assertTrue(self.M.can_call("sip:ana@pbx.local"))
        self.assertTrue(self.M.can_call("+55 (11) 9999-0000"))
        self.assertTrue(self.M.can_call("abc"))

    def test_press_appends_and_clamps(self):
        self.assertEqual(self.M.press("", "1"), "1")
        self.assertEqual(self.M.press("12", "#"), "12#")
        self.assertEqual(self.M.press("1" * 20, "5"), "1" * 20)
        self.assertEqual(self.M.press("1" * 19, "5"), "1" * 19 + "5")

    def test_press_does_not_filter_text(self):
        self.assertEqual(self.M.press("ab", "*"), "ab*")

    def test_backspace(self):
        self.assertEqual(self.M.backspace("123"), "12")
        self.assertEqual(self.M.backspace("1"), "")
        self.assertEqual(self.M.backspace(""), "")  # vazio não falha


class TabsTest(unittest.TestCase):
    def test_tabs_order_and_labels(self):
        self.assertEqual(vm.TABS, (("dial", "Discador"), ("history", "Histórico"), ("contacts", "Contatos")))

    def test_tab_for_index(self):
        self.assertEqual([vm.tab_for_index(i) for i in range(3)], ["dial", "history", "contacts"])

    def test_tab_for_index_out_of_range(self):
        self.assertIsNone(vm.tab_for_index(-1))
        self.assertIsNone(vm.tab_for_index(3))
        self.assertIsNone(vm.tab_for_index(99))


class AccountsViewModelTest(unittest.TestCase):
    def setUp(self):
        self.a = Account(id="acc-a", username="1001", domain="pbx.x", label="Casa")
        self.b = Account(id="acc-b", username="1002", domain="pbx.y", enabled=False)
        self.m = vm.AccountsViewModel()

    def status(self, aid, state, **kw):
        base = dict(code=None, reason="", has_password=True, is_default=False, active_calls=0)
        base.update(kw)
        return AccountStatus(aid, state, **base)

    def test_load_by_id_keeps_account_order(self):
        self.m.load([self.a, self.b], [self.status("acc-b", RegState.FAILED, code=403, reason="Forbidden"),
                                      self.status("acc-a", RegState.REGISTERED, is_default=True, active_calls=2)])
        self.assertEqual([r.account_id for r in self.m.rows], ["acc-a", "acc-b"])
        a, b = self.m.rows
        self.assertEqual((a.state, a.is_default, a.active_calls), (RegState.REGISTERED, True, 2))
        self.assertEqual((b.state, b.code), (RegState.FAILED, 403))

    def test_missing_status_defaults(self):
        self.m.load([self.a], [])
        self.assertEqual((self.m.rows[0].state, self.m.rows[0].has_password), (RegState.UNREGISTERED, False))

    def test_apply_registration(self):
        self.m.load([self.a], [])
        self.assertTrue(self.m.apply(RegistrationChanged("acc-a", RegState.REGISTERED, 200, "OK")))
        self.assertEqual(self.m.get("acc-a").state, RegState.REGISTERED)
        self.assertFalse(self.m.apply(RegistrationChanged("acc-zzz", RegState.REGISTERED)))
        self.assertFalse(self.m.apply(object()))

    def test_row_texts_and_colors(self):
        self.m.load([self.a, self.b], [self.status("acc-a", RegState.FAILED, reason="Forbidden"), self.status("acc-b", RegState.REGISTERED)])
        a, b = self.m.rows
        self.assertEqual((a.label, a.endpoint), ("Casa", "1001@pbx.x"))
        self.assertEqual(a.state_text, "Falhou: Forbidden")
        self.assertEqual(a.color_key, "red")
        self.assertEqual(b.state_text, "Desabilitada")
        self.assertEqual(b.color_key, "gray")  # desabilitada não pinta de verde mesmo registrada
        self.assertEqual(b.label, "1002@pbx.y")

    def test_enabled_rows(self):
        self.m.load([self.a, self.b], [])
        self.assertEqual([r.account_id for r in self.m.enabled_rows()], ["acc-a"])

    def test_can_register_only_when_enabled_and_not_registered(self):
        expected = {
            RegState.UNREGISTERED: True, RegState.FAILED: True, RegState.UNREGISTERING: True,
            RegState.REGISTERED: False, RegState.REGISTERING: False,
        }
        for state, can in expected.items():
            self.m.load([self.a], [self.status("acc-a", state)])
            self.assertEqual(self.m.rows[0].can_register, can, state)
        self.m.load([self.b], [self.status("acc-b", RegState.UNREGISTERED)])  # desabilitada
        self.assertFalse(self.m.rows[0].can_register)

    def test_chip_hint_tells_what_the_click_does(self):
        self.m.load([self.a, self.b], [self.status("acc-a", RegState.UNREGISTERED)])
        a, b = self.m.rows
        self.assertIn("registrar", a.chip_hint.lower())
        self.assertIn("desabilitada", b.chip_hint.lower())
        self.m.apply(RegistrationChanged("acc-a", RegState.REGISTERED))
        self.assertEqual(a.chip_hint, "Conta registrada")
        self.assertEqual(a.state_text, "Registrada")  # o estado da conta ativa também aparece em texto


if __name__ == "__main__":
    unittest.main()
