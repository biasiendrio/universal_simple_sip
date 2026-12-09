"""E2E: duas contas, várias chamadas, espera, troca, call waiting e limite (spec v2, §11.2)."""

from __future__ import annotations

import time
import unittest

from softphone.config.models import AppSettings
from softphone.core.events import AudioFailure, CallStateChanged, IncomingCall
from softphone.domain.enums import CallState, EndReason
from tests.e2e_base import E2ECase
from tests.helpers import wait_until

S = CallState


class TwoCallsTest(E2ECase):
    def setUp(self):
        super().setUp()
        self.a, self.b, self.ida, self.idb = self.two_accounts()

    def connect(self, number, acc, srv):
        cid = self.svc.call(number, acc)
        self.wait_call_state(cid, S.CONNECTED)
        return cid, srv.wait_call(number)

    def two(self):
        c1, f1 = self.connect("100", self.ida, self.a)
        c2, f2 = self.connect("100", self.idb, self.b)
        return c1, f1, c2, f2

    def test_e03_second_call_puts_first_on_hold_only_one_active(self):
        c1, f1 = self.connect("100", self.ida, self.a)
        f1.wait_rtp(3)
        cid2 = self.svc.call("100", self.idb)
        self.wait_call_state(cid2, S.CONNECTED)
        self.wait_call_state(c1, S.HELD)
        self.assertEqual(f1.sdp_offers[-1]["direction"], "sendonly")
        self.assertEqual(self.active_ids(), [cid2])
        self.assertEqual({c.call_id: c.state for c in self.svc.list_calls()}, {c1: S.HELD, cid2: S.CONNECTED})
        self.assertEqual(len(self.a.requests("INVITE")), 2)  # INVITE inicial + re-INVITE de espera
        self.assertEqual(len(self.b.requests("INVITE")), 1)

    def test_only_active_call_receives_media(self):
        c1, f1, c2, f2 = self.two()
        f2.wait_rtp(2)
        time.sleep(0.1)  # deixa pacotes em trânsito do instante da espera chegarem
        m1, m2 = f1.rtp_count(), f2.rtp_count()
        time.sleep(0.3)
        self.assertEqual(f1.rtp_count(), m1, "chamada em espera continua enviando RTP")
        self.assertGreater(f2.rtp_count(), m2)

    def test_switch_back_and_forth(self):
        c1, f1, c2, f2 = self.two()
        self.svc.switch_to(c1)
        wait_until(lambda: self.last_state(c1).state is S.CONNECTED and self.last_state(c1).is_active)
        wait_until(lambda: self.last_state(c2).state is S.HELD)
        self.assertEqual(self.active_ids(), [c1])
        m1 = f1.rtp_count()
        wait_until(lambda: f1.rtp_count() > m1 + 3)
        self.svc.switch_to(c2)
        wait_until(lambda: self.last_state(c2).state is S.CONNECTED and self.last_state(c2).is_active)
        self.assertEqual(self.active_ids(), [c2])
        # invariante em TODO o fluxo de eventos
        active: dict[str, bool] = {}
        for e in self.evs(CallStateChanged):
            active[e.call_id] = e.is_active and e.state is not S.ENDED
            self.assertLessEqual(sum(active.values()), 1)

    def test_no_auto_resume_after_active_call_ends(self):
        c1, f1, c2, f2 = self.two()
        n = len(self.a.requests("INVITE"))
        self.svc.hangup(c2)
        self.wait_call_state(c2, S.ENDED)
        time.sleep(0.3)
        self.assertEqual(self.last_state(c1).state, S.HELD)
        self.assertEqual(self.active_ids(), [])
        self.assertEqual(len(self.a.requests("INVITE")), n)
        self.svc.switch_to(c1)  # retomada manual funciona
        wait_until(lambda: self.last_state(c1).state is S.CONNECTED)

    def test_remote_bye_on_held_call(self):
        c1, f1, c2, f2 = self.two()
        f1.bye()
        self.assertEqual(self.wait_call_state(c1, S.ENDED).end_reason, EndReason.REMOTE_HANGUP)
        self.assertEqual(self.last_state(c2).state, S.CONNECTED)
        self.assertEqual(self.active_ids(), [c2])

    def test_ports_distinct_and_released(self):
        c1, f1, c2, f2 = self.two()
        self.assertEqual(len(self.svc.allocator.in_use), 2)
        self.assertNotEqual(f1.remote_rtp_port, f2.remote_rtp_port)
        self.svc.hangup_all()
        self.wait_call_state(c1, S.ENDED)
        self.wait_call_state(c2, S.ENDED)
        wait_until(lambda: self.svc.allocator.in_use == [])

    def test_status_active_calls_per_account(self):
        c1, f1, c2, f2 = self.two()
        st = {s.account_id: s.active_calls for s in self.svc.get_account_statuses()}
        self.assertEqual(st, {self.ida: 1, self.idb: 1})

    def test_hold_refused_keeps_new_call_flow(self):
        c1, f1 = self.connect("100", self.ida, self.a)
        self.a.reject_next_reinvite(488)
        cid2 = self.svc.call("100", self.idb)
        self.wait_call_state(cid2, S.CONNECTED)
        self.assertEqual(self.last_state(c1).state, S.HELD)
        self.wait_event(lambda e: isinstance(e, AudioFailure))

    def test_incoming_on_other_account_is_call_waiting(self):
        c1, f1 = self.connect("100", self.ida, self.a)
        fc = self.b.send_invite_to(self.client_addr(self.b, "1002"), from_user="3000", to_user="1002")
        inc = self.wait_incoming()
        self.assertTrue(inc.waiting)
        self.assertEqual((inc.account_id, inc.remote_number), (self.idb, "3000"))
        codes = [r.status for r in self.b.sent if r.is_response and r.call_id == fc.sip_call_id]
        self.assertNotIn(486, codes)
        fc.wait_status(180)
        self.assertEqual(self.last_state(c1).state, S.CONNECTED)  # nada muda até o usuário agir
        self.svc.answer(inc.call_id)
        self.wait_call_state(inc.call_id, S.CONNECTED)
        self.wait_call_state(c1, S.HELD)
        self.assertEqual(self.active_ids(), [inc.call_id])

    def test_waiting_call_rejected_keeps_active_untouched(self):
        c1, f1 = self.connect("100", self.ida, self.a)
        fc = self.b.send_invite_to(self.client_addr(self.b, "1002"), from_user="3000", to_user="1002")
        inc = self.wait_incoming()
        self.svc.reject(inc.call_id)
        fc.wait_status(486)
        self.assertEqual(self.last_state(c1).state, S.CONNECTED)
        n = f1.rtp_count()
        wait_until(lambda: f1.rtp_count() > n + 2)

    def test_incoming_same_account_during_call_is_waiting(self):
        c1, f1 = self.connect("100", self.ida, self.a)
        fc = self.a.send_invite_to(self.client_addr(self.a), from_user="3000")
        inc = self.wait_incoming()
        self.assertTrue(inc.waiting)

    def test_answer_waiting_then_hangup_current_resume_old(self):
        c1, f1 = self.connect("100", self.ida, self.a)
        fc = self.b.send_invite_to(self.client_addr(self.b, "1002"), from_user="3000", to_user="1002")
        inc = self.wait_incoming()
        self.svc.answer(inc.call_id)
        self.wait_call_state(inc.call_id, S.CONNECTED)
        self.svc.hangup(inc.call_id)
        self.wait_call_state(inc.call_id, S.ENDED)
        self.svc.switch_to(c1)
        wait_until(lambda: self.last_state(c1).state is S.CONNECTED)
        n = f1.rtp_count()
        wait_until(lambda: f1.rtp_count() > n + 3)

    def test_call_default_account_and_explicit_account(self):
        self.svc.set_default_account(self.idb)
        cid = self.svc.call("100")
        self.wait_call_state(cid, S.CONNECTED)
        self.assertEqual(self.last_state(cid).account_id, self.idb)
        self.assertEqual(len(self.b.calls), 1)
        self.assertEqual(len(self.a.calls), 0)


class LimitTest(E2ECase):
    def test_e04_limit_two_blocks_third_outgoing_and_incoming_gets_486(self):
        a, b, ida, idb = self.two_accounts()
        s = self.svc.get_app_settings()
        s.max_calls = 2
        self.svc.set_app_settings(s)
        c1 = self.svc.call("100", ida)
        self.wait_call_state(c1, S.CONNECTED)
        c2 = self.svc.call("100", idb)
        self.wait_call_state(c2, S.CONNECTED)
        c3 = self.svc.call("100", ida)
        end = self.wait_call_state(c3, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.FAILED)
        self.assertIn("Limite", end.reason)
        self.assertEqual(len(a.calls), 1)  # o 3º INVITE nem foi enviado
        fc = a.send_invite_to(self.client_addr(a), from_user="3000")
        fc.wait_status(486)
        self.assertEqual(self.evs(IncomingCall), [])
        wait_until(lambda: [h for h in self.svc.history.list() if h.direction == "missed"])
        h = [h for h in self.svc.history.list() if h.direction == "missed"][0]
        self.assertEqual((h.end_reason, h.code, h.account_id), ("BUSY", 486, ida))

    def test_max_calls_1_no_hold_no_waiting(self):
        a, b, ida, idb = self.two_accounts()
        s = self.svc.get_app_settings()
        s.max_calls = 1
        self.svc.set_app_settings(s)
        c1 = self.svc.call("100", ida)
        self.wait_call_state(c1, S.CONNECTED)
        n = len(a.requests("INVITE"))
        c2 = self.svc.call("100", idb)
        self.assertIn("Limite", self.wait_call_state(c2, S.ENDED).reason)
        fc = b.send_invite_to(self.client_addr(b, "1002"), from_user="3000", to_user="1002")
        fc.wait_status(486)
        self.assertEqual(len(a.requests("INVITE")), n)  # a ativa nunca entrou em espera
        self.assertEqual(self.last_state(c1).state, S.CONNECTED)
        self.assertEqual(self.evs(IncomingCall), [])

    def test_limit_freed_after_hangup(self):
        srv, aid = self.one_account()
        s = self.svc.get_app_settings()
        s.max_calls = 1
        self.svc.set_app_settings(s)
        c1 = self.svc.call("100", aid)
        self.wait_call_state(c1, S.CONNECTED)
        self.svc.hangup(c1)
        self.wait_call_state(c1, S.ENDED)
        c2 = self.svc.call("100", aid)
        self.wait_call_state(c2, S.CONNECTED)

    def test_invalid_max_calls_rejected(self):
        srv, aid = self.one_account()
        from softphone.core.api import AccountError

        for n in (0, 9):
            with self.assertRaises(AccountError):
                self.svc.set_app_settings(AppSettings(max_calls=n))
        self.assertEqual(self.svc.get_app_settings().max_calls, 4)


class GlareTest(E2ECase):
    def test_e05_glare_491_on_hold_during_switch(self):
        a, b, ida, idb = self.two_accounts()
        c1 = self.svc.call("100", ida)
        self.wait_call_state(c1, S.CONNECTED)
        a.respond_491_once()
        c2 = self.svc.call("100", idb)  # coloca c1 em espera: o servidor A responde 491 primeiro
        self.wait_call_state(c2, S.CONNECTED, timeout=5)
        wait_until(lambda: len(a.requests("INVITE")) >= 3, 5)
        self.assertEqual(self.last_state(c1).state, S.HELD)


if __name__ == "__main__":
    unittest.main()
