"""E2E: chamadas de saída e entrada de UMA conta (spec v2, §11.2). Serviço real + FakeSipServer UDP + RTP real no loopback."""

from __future__ import annotations

import time
import unittest

from softphone.core.events import AudioFailure, CallStateChanged, DtmfReceived, HistoryChanged, IncomingCall
from softphone.domain.enums import CallState, Direction, EndReason
from tests.e2e_base import E2ECase
from tests.helpers import wait_until

S = CallState


class OutgoingTest(E2ECase):
    def setUp(self):
        super().setUp()
        self.srv, self.aid = self.one_account()

    def connect(self, number="100"):
        cid = self.svc.call(number, self.aid)
        self.wait_call_state(cid, S.CONNECTED)
        return cid, self.srv.wait_call(number)

    def test_e02_outgoing_answered_media_both_ways_and_local_hangup(self):
        cid, fc = self.connect()
        ev = self.last_state(cid)
        self.assertEqual((ev.direction, ev.remote_number, ev.account_id, ev.is_active), (Direction.OUT, "100", self.aid, True))
        self.assertIsNotNone(ev.connected_at)
        fc.wait_rtp(5)  # o cliente envia G.711 para a porta RTP anunciada no SDP
        self.assertTrue(all(len(p) == 160 for p in fc.rtp_received[:5]))
        self.svc.hangup(cid)
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.LOCAL_HANGUP)
        self.srv.wait_for("BYE")
        wait_until(lambda: self.svc.history.list())
        h = self.svc.history.list()[0]
        self.assertEqual((h.direction, h.remote_number, h.account_id), ("out", "100", self.aid))

    def test_state_sequence_dialing_ringing_connected(self):
        cid = self.svc.call("102", self.aid)
        self.wait_call_state(cid, S.CONNECTED)
        seq = self.states(cid)
        self.assertEqual(seq[0], S.DIALING)
        self.assertLess(seq.index(S.RINGING), seq.index(S.CONNECTED))

    def test_remote_bye(self):
        cid, fc = self.connect()
        fc.bye()
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.REMOTE_HANGUP)
        wait_until(lambda: self.svc.allocator.in_use == [])

    def test_busy_486(self):
        cid = self.svc.call("101", self.aid)
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual((end.end_reason, end.code), (EndReason.BUSY, 486))
        self.assertEqual(self.svc.list_calls(), [])

    def test_not_found_404(self):
        cid = self.svc.call("105", self.aid)
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual((end.end_reason, end.code), (EndReason.FAILED, 404))

    def test_cancel_while_ringing(self):
        cid = self.svc.call("103", self.aid)  # no_answer: toca até alguém agir
        self.wait_call_state(cid, S.RINGING)
        self.svc.hangup(cid)
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.CANCELLED)
        self.srv.wait_for("CANCEL")
        self.assertEqual(self.srv.wait_call("103").state, "cancelled")

    def test_remote_answers_after_ringing(self):
        cid = self.svc.call("103", self.aid)
        self.wait_call_state(cid, S.RINGING)
        self.srv.wait_call("103").answer()
        self.wait_call_state(cid, S.CONNECTED)

    def test_early_media_flag(self):
        cid = self.svc.call("104", self.aid)
        self.wait_event(lambda e: isinstance(e, CallStateChanged) and e.call_id == cid and e.early_media, msg="early_media")
        self.wait_call_state(cid, S.CONNECTED)

    def test_dtmf_rfc2833_reaches_server(self):
        cid, fc = self.connect()
        for d in "5#":
            self.svc.send_dtmf(cid, d)
        wait_until(lambda: fc.dtmf == ["5", "#"], 3, msg=f"dtmf={fc.dtmf}")

    def test_invalid_dtmf_ignored(self):
        cid, fc = self.connect()
        self.svc.send_dtmf(cid, "x")
        self.svc.send_dtmf(cid, "55")
        time.sleep(0.2)
        self.assertEqual(fc.dtmf, [])
        self.assertEqual(self.last_state(cid).state, S.CONNECTED)

    def test_dtmf_from_server_event(self):
        cid, fc = self.connect()
        from softphone.domain.rtp import build_dtmf

        for i in range(3):
            fc.rtp_send(build_dtmf(9, i == 2, 800), pt=101, seq=500 + i, ts=77777)
        ev = self.wait_event(lambda e: isinstance(e, DtmfReceived))
        self.assertEqual((ev.digit, ev.call_id, ev.account_id), ("9", cid, self.aid))

    def test_mute_sends_silence(self):
        cid, fc = self.connect()
        fc.wait_rtp(3)
        self.svc.set_mute(cid, True)
        self.wait_event(lambda e: isinstance(e, CallStateChanged) and e.call_id == cid and e.muted)
        time.sleep(0.15)
        mark = fc.rtp_count()
        wait_until(lambda: fc.rtp_count() >= mark + 5)
        self.assertTrue(all(p == bytes([0xFF]) * 160 for p in fc.rtp_received[mark:mark + 5]))
        self.svc.set_mute(cid, False)

    def test_hold_and_resume(self):
        cid, fc = self.connect()
        fc.wait_rtp(3)
        self.svc.set_hold(cid, True)
        self.wait_call_state(cid, S.HELD)
        self.srv.wait_for("INVITE", 2)
        self.assertEqual(fc.sdp_offers[-1]["direction"], "sendonly")
        time.sleep(0.2)
        mark = fc.rtp_count()
        time.sleep(0.25)
        self.assertEqual(fc.rtp_count(), mark, "RTP continuou durante a espera")
        self.assertEqual(self.active_ids(), [])
        self.svc.switch_to(cid)
        wait_until(lambda: self.last_state(cid).state is S.CONNECTED and self.last_state(cid).is_active)
        self.assertEqual(fc.sdp_offers[-1]["direction"], "sendrecv")
        wait_until(lambda: fc.rtp_count() > mark + 3)

    def test_hold_refused_by_server_keeps_call_with_failure(self):
        cid, fc = self.connect()
        self.srv.reject_next_reinvite(488)
        self.svc.set_hold(cid, True)
        self.wait_event(lambda e: isinstance(e, AudioFailure))
        self.assertEqual(self.last_state(cid).state, S.HELD)

    def test_glare_491_is_retried(self):
        cid, fc = self.connect()
        self.srv.respond_491_once()
        self.svc.set_hold(cid, True)
        self.wait_call_state(cid, S.HELD, timeout=5)
        wait_until(lambda: len(self.srv.requests("INVITE")) >= 3, 5, msg="nova tentativa após 491")  # inicial + 491 + retry
        self.assertEqual(self.last_state(cid).state, S.HELD)
        self.assertEqual(self.evs(AudioFailure), [])

    def test_remote_hold_then_resume(self):
        cid, fc = self.connect()
        fc.hold("sendonly")
        self.wait_event(lambda e: isinstance(e, CallStateChanged) and e.call_id == cid and e.remote_hold)
        self.assertEqual(self.last_state(cid).state, S.CONNECTED)
        fc.resume()
        wait_until(lambda: not self.last_state(cid).remote_hold)

    def test_invite_digest_challenge(self):
        self.srv.challenge_invites = 1
        cid = self.svc.call("100", self.aid)
        self.wait_call_state(cid, S.CONNECTED)
        invs = self.srv.requests("INVITE")
        self.assertEqual(len(invs), 2)
        self.assertIsNone(invs[0].get("Authorization"))
        self.assertTrue(invs[1].get("Authorization"))
        self.assertEqual(invs[1].cseq[0], invs[0].cseq[0] + 1)
        self.assertEqual(self.srv.digest_mismatch, [])

    def test_two_outgoing_in_sequence_new_call_ids_and_ports(self):
        a, fa = self.connect("100")
        self.svc.hangup(a)
        self.wait_call_state(a, S.ENDED)
        cid2 = self.svc.call("100", self.aid)
        self.wait_call_state(cid2, S.CONNECTED)
        self.assertNotEqual(a, cid2)
        self.assertEqual(len(self.srv.calls), 2)

    def test_history_entry_duration_and_event(self):
        cid, fc = self.connect()
        time.sleep(1.1)
        self.svc.hangup(cid)
        self.wait_call_state(cid, S.ENDED)
        wait_until(lambda: self.evs(HistoryChanged))
        h = self.svc.history.list()[0]
        self.assertGreaterEqual(h.duration_s, 1)
        self.assertEqual(h.end_reason, "LOCAL_HANGUP")

    def test_hangup_all(self):
        cid, fc = self.connect()
        self.svc.hangup_all()
        self.wait_call_state(cid, S.ENDED)

    def test_sdp_offer_content(self):
        cid, fc = self.connect()
        inv = self.srv.requests("INVITE")[0]
        from softphone.domain.sdp import parse_sdp

        sd = parse_sdp(inv.body)
        self.assertEqual(sd.audio().direction, "sendrecv")
        self.assertIn(0, sd.audio().formats)
        self.assertEqual(inv.get("Content-Type"), "application/sdp")

    def test_sip_uri_user_and_headers(self):
        cid, fc = self.connect("100")
        inv = self.srv.requests("INVITE")[0]
        self.assertTrue(inv.uri.startswith("sip:100@"))
        self.assertIn("1001", inv.get("From"))
        self.assertIn(f":{self.client_addr(self.srv)[1]}", inv.get("Contact"))
        self.assertEqual(inv.get("Max-Forwards"), "70")
        self.assertTrue(inv.get("User-Agent"))


class IncomingTest(E2ECase):
    def setUp(self):
        super().setUp()
        self.srv, self.aid = self.one_account()
        self.addr = self.client_addr(self.srv)

    def ring(self, from_user="2000"):
        fc = self.srv.send_invite_to(self.addr, from_user=from_user, display="Maria")
        inc = self.wait_incoming(len(self.evs(IncomingCall)) + 1)
        return fc, inc

    def test_incoming_event_fields_and_180(self):
        fc, inc = self.ring()
        self.assertEqual((inc.account_id, inc.remote_number, inc.remote_name, inc.waiting), (self.aid, "2000", "Maria", False))
        fc.wait_status(180)
        self.assertEqual(self.last_state(inc.call_id).state, S.INCOMING)
        self.assertEqual(self.last_state(inc.call_id).direction, Direction.IN)

    def test_answer_ack_media_and_remote_bye(self):
        fc, inc = self.ring()
        self.svc.answer(inc.call_id)
        self.wait_call_state(inc.call_id, S.CONNECTED)
        fc.wait_status(200)
        wait_until(lambda: fc.state == "confirmed")
        fc.wait_rtp(3)
        fc.bye()
        self.assertEqual(self.wait_call_state(inc.call_id, S.ENDED).end_reason, EndReason.REMOTE_HANGUP)
        h = self.svc.history.list()[0]
        self.assertEqual((h.direction, h.remote_number), ("in", "2000"))

    def test_answer_then_local_hangup_sends_bye(self):
        fc, inc = self.ring()
        self.svc.answer(inc.call_id)
        self.wait_call_state(inc.call_id, S.CONNECTED)
        self.svc.hangup(inc.call_id)
        self.wait_call_state(inc.call_id, S.ENDED)
        wait_until(lambda: fc.state == "ended")

    def test_reject_default_486(self):
        fc, inc = self.ring()
        self.svc.reject(inc.call_id)
        fc.wait_status(486)
        end = self.wait_call_state(inc.call_id, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.REJECTED_LOCAL)

    def test_reject_603_explicit_and_from_settings(self):
        fc, inc = self.ring()
        self.svc.reject(inc.call_id, 603)
        fc.wait_status(603)
        s = self.svc.get_app_settings()
        s.reject_code = 603
        self.svc.set_app_settings(s)
        fc2, inc2 = self.ring()
        self.svc.reject(inc2.call_id)
        fc2.wait_status(603)

    def test_caller_cancels_is_missed(self):
        fc, inc = self.ring()
        fc.cancel()
        end = self.wait_call_state(inc.call_id, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.MISSED)
        wait_until(lambda: self.svc.history.list())
        h = self.svc.history.list()[0]
        self.assertEqual((h.direction, h.account_id), ("missed", self.aid))

    def test_invite_without_sdp_offer_late_offer(self):
        fc = self.srv.send_invite_to(self.addr, with_sdp=False)
        inc = self.wait_incoming()
        self.svc.answer(inc.call_id)
        self.wait_call_state(inc.call_id, S.CONNECTED, timeout=3)

    def test_unanswered_incoming_still_rings_until_cancel(self):
        fc, inc = self.ring()
        time.sleep(0.3)
        self.assertEqual(self.last_state(inc.call_id).state, S.INCOMING)

    def test_incoming_to_unknown_user_does_not_crash(self):
        fc = self.srv.send_invite_to(self.addr, to_user="9999")
        self.wait_incoming()


if __name__ == "__main__":
    unittest.main()
