"""CallManager: política de várias chamadas, regras R1 a R14 da spec v2 (§3.2, §11.3).

Bancada síncrona (``core_rig``): FakeTransport + FakeClock + mídia falsa + ``Peer`` roteirizado.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest

from softphone.audio.loopback_backend import LoopbackBackend
from softphone.audio.tones import waiting_beep
from softphone.core.events import AudioFailure, CallStateChanged, DtmfReceived, HistoryChanged, IncomingCall, LogLine
from softphone.domain.enums import CallState, Direction, EndReason, RegState
from softphone.domain.sdp import parse_sdp
from tests.core_rig import CoreRig, FakeMedia

S = CallState


class MgrCase(unittest.TestCase):
    rig_kw: dict = {}

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="softphone-qa-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.backend = LoopbackBackend()
        kw = dict(self.rig_kw)
        kw.setdefault("backend", self.backend)
        self.rig = CoreRig(self._tmp, **kw)
        self.addCleanup(self.rig.shutdown)
        self.m = self.rig.manager

    def st(self, cid):
        s = self.m.sessions.get(cid)
        return s.state if s else S.ENDED

    def two_calls(self):
        """A conectada (acc-a) e B conectada (acc-b); A fica em HELD, B ativa."""
        a, pa = self.rig.connected_call("100", 0)
        b = self.rig.call("200", 1)
        pb = self.rig.peer_of(b)
        pb.ringing()
        pb.answer()
        pa.reply_to(self.rig.sent(0, "INVITE")[-1], 200, "recvonly")
        return a, pa, b, pb

    def assert_invariants(self):
        active = self.rig.active_ids()
        self.assertLessEqual(len(active), 1, f"I1: ativas={active}")
        for cid in active:
            self.assertIn(self.m.sessions[cid].state, (S.DIALING, S.RINGING, S.ANSWERING, S.CONNECTED))
        for s in self.m.sessions.values():
            if s.state is S.INCOMING:
                self.assertNotIn(s.call_id, active)
        self.assertLessEqual(len(self.m._live()), self.m.max_calls)
        ports = [s.rtp_port for s in self.m.sessions.values() if s.sock is not None]
        self.assertEqual(len(ports), len(set(ports)), "I4: portas RTP repetidas")


class ResolveAccountTest(MgrCase):
    def test_explicit_account(self):
        rt, why = self.m.resolve_account("acc-b")
        self.assertEqual(rt.id, "acc-b")
        self.assertEqual(why, "conta escolhida")

    def test_explicit_disabled_or_unknown_is_unavailable(self):
        self.rig.runtimes[1].account.enabled = False
        self.assertIsNone(self.m.resolve_account("acc-b")[0])
        self.assertIsNone(self.m.resolve_account("acc-zzz")[0])

    def test_default_account_if_enabled(self):
        self.rig.settings.default_account_id = "acc-b"
        self.assertEqual(self.m.resolve_account(None)[0].id, "acc-b")

    def test_default_disabled_falls_to_first_registered(self):
        self.rig.settings.default_account_id = "acc-b"
        self.rig.runtimes[1].account.enabled = False
        self.assertEqual(self.m.resolve_account(None)[0].id, "acc-a")

    def test_first_registered_in_list_order(self):
        self.rig.runtimes[0].reg_state = RegState.FAILED
        rt, why = self.m.resolve_account(None)
        self.assertEqual((rt.id, why), ("acc-b", "primeira conta registrada"))

    def test_first_enabled_when_none_registered(self):
        for r in self.rig.runtimes:
            r.reg_state = RegState.UNREGISTERED
        rt, why = self.m.resolve_account(None)
        self.assertEqual((rt.id, why), ("acc-a", "primeira conta habilitada"))

    def test_none_enabled(self):
        for r in self.rig.runtimes:
            r.account.enabled = False
        rt, why = self.m.resolve_account(None)
        self.assertIsNone(rt)
        self.assertEqual(why, "Nenhuma conta habilitada")


class R1CallTest(MgrCase):
    def test_no_enabled_account_returns_failed_event(self):
        for r in self.rig.runtimes:
            r.account.enabled = False
        cid = self.rig.call("100")
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason, ev.reason, ev.direction), (S.ENDED, EndReason.FAILED, "Nenhuma conta habilitada", Direction.OUT))
        self.assertEqual(self.m.sessions, {})

    def test_empty_number_fails(self):
        cid = self.rig.call("   ", 0)
        self.assertEqual(self.rig.last_state(cid).reason, "Informe o número")

    def test_call_uses_default_account(self):
        self.rig.settings.default_account_id = "acc-b"
        self.rig.call("100")
        self.assertEqual(self.rig.sent(0, "INVITE"), [])
        self.assertEqual(len(self.rig.sent(1, "INVITE")), 1)

    def test_call_uses_chosen_account_socket_and_contact(self):
        self.rig.call("100", 1)
        inv = self.rig.sent(1, "INVITE")[0]
        self.assertIn("acc-b".replace("acc-b", "1002"), inv.get("From"))
        self.assertIn(":5062;transport=udp", inv.get("Contact"))
        self.assertEqual(self.rig.transports["acc-b"].sent[-1][1], ("10.0.0.2", 5060))
        self.assertEqual(self.rig.sent(0, "INVITE"), [])

    def test_unregistered_account_can_call_with_log_line(self):
        self.rig.runtimes[0].reg_state = RegState.FAILED
        cid = self.rig.call("100", 0)
        self.assertEqual(len(self.rig.sent(0, "INVITE")), 1)
        self.assertTrue(any("não está registrada" in t for t in self.rig.log_lines()))
        self.assertEqual(self.st(cid), S.DIALING)

    def test_second_call_while_dialing_fails(self):
        a = self.rig.call("100", 0)
        b = self.rig.call("200", 1)
        ev = self.rig.last_state(b)
        self.assertEqual((ev.state, ev.reason), (S.ENDED, "Aguarde a chamada em andamento"))
        self.assertEqual(self.st(a), S.DIALING)
        self.assertEqual(self.rig.sent(1, "INVITE"), [])

    def test_second_call_while_ringing_or_answering_fails(self):
        a = self.rig.call("100", 0)
        self.rig.peer_of(a).ringing()
        b = self.rig.call("200", 1)
        self.assertEqual(self.rig.last_state(b).reason, "Aguarde a chamada em andamento")
        cid, p = self.rig.incoming(1)
        self.m.reject(cid)

    def test_second_call_puts_connected_on_hold_before_new_invite(self):
        a, pa = self.rig.connected_call("100", 0)
        b = self.rig.call("200", 0)  # mesma conta
        summary = self.rig.sent_summary(0)
        self.assertEqual(summary[-2:], ["INVITE:sendonly", "INVITE:sendrecv"])  # espera ANTES do novo INVITE
        self.assertEqual(self.st(a), S.HELD)
        self.assertEqual(self.st(b), S.DIALING)
        self.assertEqual(self.rig.active_ids(), [b])
        ev = self.rig.last_state(a)
        self.assertEqual((ev.state, ev.on_hold, ev.is_active), (S.HELD, True, False))
        self.assertTrue(self.rig.last_state(b).is_active)
        self.assert_invariants()

    def test_second_call_other_account(self):
        a, pa = self.rig.connected_call("100", 0)
        b = self.rig.call("200", 1)
        self.assertEqual(self.rig.sent_summary(0)[-1], "INVITE:sendonly")
        self.assertEqual(self.rig.sent_summary(1)[-1], "INVITE:sendrecv")
        self.assertEqual(self.m.sessions[b].account_id, "acc-b")

    def test_distinct_rtp_ports_per_call(self):
        a, pa, b, pb = self.two_calls()
        sa, sb = self.m.sessions[a], self.m.sessions[b]
        self.assertNotEqual(sa.rtp_port, sb.rtp_port)
        self.assertEqual(sorted(self.rig.allocator.in_use), sorted([sa.rtp_port, sb.rtp_port]))
        pa_sdp = [parse_sdp(m.body).audio().port for m in self.rig.sent(0, "INVITE")]
        self.assertEqual(set(pa_sdp), {sa.rtp_port})  # a mesma porta durante a espera

    def test_limit_blocks_outgoing(self):
        self.rig.settings.max_calls = 2
        a, pa, b, pb = self.two_calls()
        c = self.rig.call("300", 0)
        ev = self.rig.last_state(c)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.FAILED))
        self.assertIn("Limite de 2", ev.reason)
        self.assertEqual(len(self.m.sessions), 2)

    def test_limit_counts_all_accounts_and_incoming(self):
        self.rig.settings.max_calls = 2
        cid, p = self.rig.incoming(0)
        a, pa = self.rig.connected_call("100", 1)
        c = self.rig.call("300", 1)
        self.assertIn("Limite", self.rig.last_state(c).reason)

    def test_limit_freed_after_end(self):
        self.rig.settings.max_calls = 1
        a, pa = self.rig.connected_call("100", 0)
        b = self.rig.call("200", 0)
        self.assertIn("Limite de 1", self.rig.last_state(b).reason)
        self.m.hangup(a)
        pa.reply_to(self.rig.sent(0, "BYE")[-1], 200)
        c = self.rig.call("300", 0)
        self.assertEqual(self.st(c), S.DIALING)


class MaxCallsOneTest(MgrCase):
    rig_kw = {"max_calls": 1}

    def test_no_waiting_no_hold_second_out_fails_second_in_486(self):
        a, pa = self.rig.connected_call("100", 0)
        n = len(self.rig.sent(0, "INVITE"))
        b = self.rig.call("200", 1)
        self.assertEqual(self.rig.last_state(b).state, S.ENDED)
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)  # a ativa NÃO foi posta em espera
        self.assertEqual(self.st(a), S.CONNECTED)
        self.rig.clear_events()
        cid, p = self.rig.incoming(1)
        self.assertEqual(cid, "")
        self.assertEqual(self.rig.sent(1)[-1].status, 486)
        self.assertNotIn(180, [m.status for m in self.rig.sent(1) if m.is_response])
        self.assertEqual(self.rig.incoming_events(), [])
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.end_reason, h.code, h.account_id), ("missed", "BUSY", 486, "acc-b"))
        self.assertTrue(self.rig.of_type(HistoryChanged))

    def test_single_incoming_allowed_when_idle(self):
        cid, p = self.rig.incoming(0)
        self.assertEqual(self.st(cid), S.INCOMING)
        cid2, _ = self.rig.incoming(1)
        self.assertEqual(cid2, "")
        self.assertEqual(self.rig.sent(1)[-1].status, 486)


class R2IncomingTest(MgrCase):
    def test_over_limit_486_missed_busy_with_names(self):
        self.rig.settings.max_calls = 2
        self.two_calls()
        cid, p = self.rig.incoming(0, from_user="3000", display="Zé")
        self.assertEqual(cid, "")
        self.assertEqual(self.rig.sent(0)[-1].status, 486)
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.remote_number, h.remote_name, h.end_reason), ("missed", "3000", "Zé", "BUSY"))

    def test_waiting_never_486_and_event_waiting_true(self):
        a, pa = self.rig.connected_call("100", 0)
        cid, p = self.rig.incoming(1, from_user="3000")
        codes = [m.status for m in self.rig.sent(1) if m.is_response]
        self.assertEqual(codes, [100, 180])
        ev = self.rig.incoming_events()[-1]
        self.assertTrue(ev.waiting)
        self.assertEqual((ev.account_id, ev.remote_number), ("acc-b", "3000"))
        self.assertEqual(self.st(a), S.CONNECTED)  # nada muda na ativa
        self.assertEqual(self.st(cid), S.INCOMING)
        self.assertEqual(self.rig.active_ids(), [a])
        self.assert_invariants()

    def test_not_waiting_when_only_held_calls(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.set_hold(a, True)
        cid, p = self.rig.incoming(0)
        self.assertFalse(self.rig.incoming_events()[-1].waiting)
        self.assertEqual(self.backend.ringtone_kind, "ring")  # toque normal do backend

    def test_not_waiting_when_active_is_dialing_is_waiting(self):
        a = self.rig.call("100", 0)  # DIALING é ativa
        cid, p = self.rig.incoming(1)
        self.assertTrue(self.rig.incoming_events()[-1].waiting)

    def test_beep_injected_every_4s_while_waiting(self):
        a, pa = self.rig.connected_call("100", 0)
        media = self.m.sessions[a].media
        cid, p = self.rig.incoming(1)
        self.assertEqual(len(media.tones), 1)
        self.assertEqual(media.tones[0], waiting_beep())
        self.rig.tick(3.9)
        self.assertEqual(len(media.tones), 1)
        self.rig.tick(0.2)
        self.assertEqual(len(media.tones), 2)
        self.rig.tick(4.0)
        self.assertEqual(len(media.tones), 3)

    def test_beep_stops_when_waiting_call_ends(self):
        a, pa = self.rig.connected_call("100", 0)
        media = self.m.sessions[a].media
        cid, p = self.rig.incoming(1)
        self.m.reject(cid)
        n = len(media.tones)
        self.rig.tick(20)
        self.assertEqual(len(media.tones), n)
        self.assertIsNone(self.m._beep_timer)

    def test_no_beep_without_waiting_call(self):
        a, pa = self.rig.connected_call("100", 0)
        self.rig.tick(30)
        self.assertEqual(self.m.sessions[a].media.tones, [])

    def test_ring_backend_tone_for_incoming_without_active(self):
        cid, p = self.rig.incoming(0)
        self.assertEqual(self.backend.ringtone_kind, "ring")
        self.m.reject(cid)
        self.assertIsNone(self.backend.ringtone_kind)

    def test_no_backend_ring_when_waiting(self):
        a, pa = self.rig.connected_call("100", 0)
        cid, p = self.rig.incoming(1)
        self.assertIsNone(self.backend.ringtone_kind)  # só o bipe injetado

    def test_ring_continues_until_last_incoming_ends(self):
        c1, p1 = self.rig.incoming(0)
        c2, p2 = self.rig.incoming(1)
        self.m.reject(c1)
        self.assertEqual(self.backend.ringtone_kind, "ring")
        self.m.reject(c2)
        self.assertIsNone(self.backend.ringtone_kind)

    def test_ring_stops_when_answered(self):
        cid, p = self.rig.incoming(0)
        self.m.answer(cid)
        self.assertIsNone(self.backend.ringtone_kind)


class R3AnswerTest(MgrCase):
    def test_answer_holds_connected_then_200(self):
        a, pa = self.rig.connected_call("100", 0)
        cid, p = self.rig.incoming(1)
        self.rig.clear_events()
        self.m.answer(cid)
        self.assertEqual(self.rig.sent_summary(0)[-1], "INVITE:sendonly")
        self.assertEqual(self.st(a), S.HELD)
        self.assertEqual(self.st(cid), S.ANSWERING)
        self.assertEqual(self.rig.active_ids(), [cid])
        self.assertEqual(self.rig.sent(1)[-1].status, 200)
        # ordem de eventos: a chamada afetada e a nova
        by = {e.call_id: e for e in self.rig.state_events()}
        self.assertFalse(by[a].is_active)
        self.assertTrue(by[cid].is_active)
        self.assert_invariants()

    def test_answer_cancels_outgoing_dialing(self):
        a = self.rig.call("100", 0)
        self.rig.peer_of(a).ringing()
        cid, p = self.rig.incoming(1)
        self.m.answer(cid)
        self.assertEqual(len(self.rig.sent(0, "CANCEL")), 1)
        self.assertEqual(self.st(a), S.CANCELLING)
        self.assertEqual(self.st(cid), S.ANSWERING)
        self.assertEqual(self.rig.active_ids(), [cid])

    def test_answer_cancel_pending_when_no_provisional_yet(self):
        a = self.rig.call("100", 0)
        cid, p = self.rig.incoming(1)
        self.m.answer(cid)
        self.assertEqual(self.rig.sent(0, "CANCEL"), [])
        self.assertTrue(self.m.sessions[a].cancel_pending)

    def test_answer_unknown_or_not_incoming_ignored(self):
        a, pa = self.rig.connected_call("100", 0)
        n = len(self.rig.sent(0))
        self.m.answer("nope")
        self.m.answer(a)
        self.assertEqual(len(self.rig.sent(0)), n)

    def test_answer_and_hangup_current_variant(self):
        a, pa = self.rig.connected_call("100", 0)
        cid, p = self.rig.incoming(1)
        self.m.hangup(a)
        self.m.answer(cid)
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)
        self.assertNotIn("INVITE:sendonly", self.rig.sent_summary(0))
        self.assertEqual(self.rig.sent(1)[-1].status, 200)

    def test_answer_waiting_without_active_after_it_ended(self):
        a, pa = self.rig.connected_call("100", 0)
        cid, p = self.rig.incoming(1)
        pa.bye()
        self.assertEqual(self.rig.active_ids(), [])
        self.m.answer(cid)
        self.assertEqual(self.rig.sent(1)[-1].status, 200)


class R4RejectTest(MgrCase):
    def test_reject_waiting_gives_486_and_history(self):
        a, pa = self.rig.connected_call("100", 0)
        cid, p = self.rig.incoming(1)
        self.m.reject(cid)
        self.assertEqual(self.rig.sent(1)[-1].status, 486)
        self.assertEqual(self.st(a), S.CONNECTED)
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.end_reason, h.account_id), ("in", "REJECTED_LOCAL", "acc-b"))

    def test_reject_code_from_settings(self):
        self.rig.settings.reject_code = 603
        cid, p = self.rig.incoming(0)
        self.m.reject(cid)
        self.assertEqual(self.rig.sent(0)[-1].status, 603)

    def test_explicit_code_wins(self):
        self.rig.settings.reject_code = 603
        cid, p = self.rig.incoming(0)
        self.m.reject(cid, 486)
        self.assertEqual(self.rig.sent(0)[-1].status, 486)

    def test_reject_on_non_incoming_acts_as_hangup(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.reject(a)
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)


class R5HangupTest(MgrCase):
    def test_bye_on_connected_held_answering(self):
        a, pa, b, pb = self.two_calls()
        self.m.hangup(a)
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)  # HELD -> BYE
        self.m.hangup(b)
        self.assertEqual(len(self.rig.sent(1, "BYE")), 1)

    def test_no_auto_resume_after_active_ends(self):
        a, pa, b, pb = self.two_calls()
        n = len(self.rig.sent(0, "INVITE"))
        self.m.hangup(b)
        pb.reply_to(self.rig.sent(1, "BYE")[-1], 200)
        self.assertEqual(self.st(a), S.HELD)
        self.assertEqual(self.rig.active_ids(), [])
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)  # nenhuma re-INVITE de retomada
        self.assertEqual(self.m.sessions[a].media.mode, "detached")
        self.assertEqual(self.m.current, None)

    def test_no_auto_resume_after_remote_bye(self):
        a, pa, b, pb = self.two_calls()
        pb.bye()
        self.assertEqual(self.st(a), S.HELD)
        self.assertEqual(self.rig.active_ids(), [])

    def test_resume_after_manual_hangup_of_active(self):
        a, pa, b, pb = self.two_calls()
        self.m.hangup(b)
        pb.reply_to(self.rig.sent(1, "BYE")[-1], 200)
        self.m.switch_to(a)
        self.assertEqual(self.rig.sent_summary(0)[-1], "INVITE:sendrecv")
        self.assertEqual(self.rig.active_ids(), [a])

    def test_hangup_all(self):
        a, pa, b, pb = self.two_calls()
        cid, p = self.rig.incoming(0)
        self.m.hangup_all()
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)
        self.assertEqual(len(self.rig.sent(1, "BYE")), 1)
        self.assertEqual(self.rig.sent(0)[-1].status, 486)

    def test_hangup_unknown_is_noop(self):
        self.m.hangup("nope")
        self.m.reject("nope")
        self.m.set_mute("nope", True)

    def test_history_has_account_and_label_and_duration(self):
        a, pa = self.rig.connected_call("100", 1)
        self.m.sessions[a].connected_at -= 75
        pa.bye()
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.account_id, h.account_label, h.remote_number), ("out", "acc-b", "Conta B", "100"))
        self.assertGreaterEqual(h.duration_s, 75)
        self.assertLessEqual(h.duration_s, 80)
        self.assertTrue(self.rig.of_type(HistoryChanged))

    def test_failed_outgoing_recorded_as_out(self):
        cid = self.rig.call("100", 0)
        self.rig.peer_of(cid).reject(486)
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.end_reason, h.code, h.duration_s), ("out", "BUSY", 486, 0))


class R6R7HoldTest(MgrCase):
    def test_set_hold_only_on_connected(self):
        a = self.rig.call("100", 0)
        n = len(self.rig.sent(0, "INVITE"))
        self.m.set_hold(a, True)
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
        self.assertEqual(self.st(a), S.DIALING)
        cid, p = self.rig.incoming(1)
        self.m.set_hold(cid, True)
        self.assertEqual(self.st(cid), S.INCOMING)

    def test_hold_detaches_audio_and_clears_active(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.set_hold(a, True)
        self.assertEqual(self.m.sessions[a].media.mode, "detached")
        self.assertEqual(self.rig.active_ids(), [])
        ev = self.rig.last_state(a)
        self.assertEqual((ev.on_hold, ev.is_active), (True, False))

    def test_hold_idempotent(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.set_hold(a, True)
        n = len(self.rig.sent(0, "INVITE"))
        self.rig.clear_events()
        self.m.set_hold(a, True)
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
        self.assertEqual(self.rig.audio_failures(), [])

    def test_hold_refused_stays_held_with_failure(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.set_hold(a, True)
        pa.reply_to(self.rig.sent(0, "INVITE")[-1], 488)
        self.assertEqual(self.st(a), S.HELD)
        self.assertEqual(self.m.sessions[a].media.mode, "detached")
        self.assertIn("Servidor recusou a espera", self.rig.audio_failures())

    def test_set_hold_false_is_switch_to(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.set_hold(a, True)
        pa.reply_to(self.rig.sent(0, "INVITE")[-1], 200, "recvonly")
        self.m.set_hold(a, False)
        self.assertEqual(self.rig.sent_summary(0)[-1], "INVITE:sendrecv")
        self.assertEqual(self.rig.active_ids(), [a])

    def test_switch_order_and_state(self):
        a, pa, b, pb = self.two_calls()
        self.rig.clear_events()
        mark = len(self.rig.wire)
        self.m.switch_to(a)
        # B (ativa) recebe sendonly; A recebe sendrecv — nesta ordem
        self.assertEqual(self.rig.sent_summary(1)[-1], "INVITE:sendonly")
        self.assertEqual(self.rig.sent_summary(0)[-1], "INVITE:sendrecv")
        seq = [(aid, parse_sdp(msg.body).audio().direction) for aid, msg in self.rig.wire[mark:] if msg.is_request and msg.method == "INVITE"]
        self.assertEqual(seq, [("acc-b", "sendonly"), ("acc-a", "sendrecv")])
        self.assertEqual((self.st(a), self.st(b)), (S.CONNECTED, S.HELD))
        self.assertEqual(self.rig.active_ids(), [a])
        self.assertEqual(self.m.current, a)
        # eventos para cada chamada afetada, com is_active autoritativo
        by = {e.call_id: e for e in self.rig.state_events()}
        self.assertTrue(by[a].is_active)
        self.assertFalse(by[b].is_active)
        self.assertEqual(by[b].state, S.HELD)
        self.assert_invariants()

    def test_switch_never_has_two_active_in_any_event(self):
        a, pa, b, pb = self.two_calls()
        self.rig.clear_events()
        self.m.switch_to(a)
        active = {}
        for e in self.rig.state_events():
            active[e.call_id] = e.is_active
            self.assertLessEqual(sum(1 for v in active.values() if v), 1, "dois is_active no fluxo de eventos")

    def test_switch_keeps_port_and_versions(self):
        a, pa, b, pb = self.two_calls()
        port = self.m.sessions[a].rtp_port
        self.m.switch_to(a)
        sd = parse_sdp(self.rig.sent(0, "INVITE")[-1].body)
        self.assertEqual(sd.audio().port, port)
        versions = [parse_sdp(m.body).sess_version for m in self.rig.sent(0, "INVITE")]
        self.assertEqual(versions, sorted(versions))
        self.assertEqual(len(set(versions)), len(versions))

    def test_switch_to_non_held_ignored_with_log(self):
        a, pa = self.rig.connected_call("100", 0)
        n = len(self.rig.sent(0, "INVITE"))
        self.m.switch_to(a)
        self.m.switch_to("nope")
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
        self.assertTrue(any("retomada ignorada" in e for e in self.rig.tracer.events))

    def test_set_hold_false_with_dialing_active_is_ignored_with_failure(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.set_hold(a, True)
        pa.reply_to(self.rig.sent(0, "INVITE")[-1], 200, "recvonly")
        b = self.rig.call("200", 1)  # DIALING ativa
        n = len(self.rig.sent(0, "INVITE"))
        self.m.set_hold(a, False)
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
        self.assertEqual(self.st(a), S.HELD)
        self.assertEqual(self.st(b), S.DIALING)
        self.assertIn("Termine ou cancele a chamada atual", self.rig.audio_failures())

    def test_switch_with_ringing_active_ignored(self):
        a, pa, b, pb = self.two_calls()
        self.m.hangup(b)
        pb.reply_to(self.rig.sent(1, "BYE")[-1], 200)
        c = self.rig.call("300", 1)
        self.rig.peer_of(c).ringing()
        self.m.switch_to(a)
        self.assertEqual(self.st(a), S.HELD)
        self.assertIn("Termine ou cancele a chamada atual", self.rig.audio_failures())

    def test_hold_then_new_call_then_switch_back_and_forth(self):
        a, pa, b, pb = self.two_calls()
        for _ in range(3):
            self.m.switch_to(a)
            self.assert_invariants()
            self.m.switch_to(b)
            self.assert_invariants()
        self.assertEqual(self.rig.active_ids(), [b])
        self.assertEqual(len(self.rig.allocator.in_use), 2)


class R8R9R10Test(MgrCase):
    def test_mute_per_call_persists_through_hold(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.set_mute(a, True)
        self.m.set_hold(a, True)
        self.assertTrue(self.m.sessions[a].muted)
        self.assertTrue(self.rig.last_state(a).muted)
        b = self.rig.call("200", 1)
        self.assertFalse(self.rig.last_state(b).muted)  # nova chamada começa sem mudo
        self.assertTrue(self.rig.last_state(a).muted)

    def test_dtmf_only_on_active_connected(self):
        a, pa, b, pb = self.two_calls()
        self.m.send_dtmf(a, "1")   # em espera
        self.assertEqual(self.m.sessions[a].media.dtmf_sent, [])
        self.m.send_dtmf(b, "2")
        self.assertEqual(self.m.sessions[b].media.dtmf_sent, ["2"])
        self.assertTrue(any("DTMF" in e for e in self.rig.tracer.events))

    def test_dtmf_ignored_while_dialing(self):
        a = self.rig.call("100", 0)
        self.m.send_dtmf(a, "1")
        self.assertTrue(any("DTMF" in e and "ignorado" in e for e in self.rig.tracer.events))

    def test_remote_hold_flag_and_media_mode(self):
        a, pa = self.rig.connected_call("100", 0)
        pa.reinvite("sendonly")
        ev = self.rig.last_state(a)
        self.assertEqual((ev.state, ev.remote_hold, ev.is_active), (S.CONNECTED, True, True))
        self.assertEqual(self.m.sessions[a].media.mode, "recvonly")
        pa.reinvite("sendrecv")
        self.assertFalse(self.rig.last_state(a).remote_hold)
        self.assertEqual(self.m.sessions[a].media.mode, "attached")


class R11R12Test(MgrCase):
    def test_ringback_during_ringing_without_early_media(self):
        a = self.rig.call("100", 0)
        self.assertIsNone(self.backend.ringtone_kind)
        self.rig.peer_of(a).ringing()
        self.assertEqual(self.backend.ringtone_kind, "ringback")
        self.rig.peer_of(a).answer()
        self.assertIsNone(self.backend.ringtone_kind)

    def test_no_ringback_with_early_media(self):
        a = self.rig.call("104", 0)
        self.rig.peer_of(a).ringing(early_media=True)
        self.assertIsNone(self.backend.ringtone_kind)
        self.assertTrue(self.rig.last_state(a).early_media)

    def test_ringback_stops_on_hangup(self):
        a = self.rig.call("100", 0)
        self.rig.peer_of(a).ringing()
        self.m.hangup(a)
        self.assertIsNone(self.backend.ringtone_kind)

    def test_ringtone_disabled_by_settings(self):
        self.rig.settings.audio.ringtone = False
        cid, p = self.rig.incoming(0)
        self.assertEqual(self.backend.ringtone_history, [])

    def test_backend_failure_in_ringtone_becomes_audio_failure(self):
        class Boom(LoopbackBackend):
            def start_ringtone(self, output_id=None, kind="ring"):
                raise RuntimeError("sem placa")

        self.rig.backend = Boom()
        cid, p = self.rig.incoming(0)
        self.assertTrue(any("toque" in m.lower() for m in self.rig.audio_failures()))
        self.assertEqual(self.st(cid), S.INCOMING)

    def test_remote_cancel_stops_ring(self):
        cid, p = self.rig.incoming(0)
        p.cancel()
        self.assertIsNone(self.backend.ringtone_kind)

    def test_ring_mode_changes_to_ringback_not_both(self):
        cid, p = self.rig.incoming(1)
        self.assertEqual(self.backend.ringtone_history[-1], "ring")
        self.m.answer(cid)
        self.assertIsNone(self.backend.ringtone_kind)


class R13R14Test(MgrCase):
    def test_end_releases_port_and_keeps_account_socket(self):
        a, pa = self.rig.connected_call("100", 0)
        self.assertEqual(len(self.rig.allocator.in_use), 1)
        pa.bye()
        self.assertEqual(self.rig.allocator.in_use, [])
        self.assertTrue(self.rig.runtimes[0].is_open)
        self.assertFalse(self.rig.transports["acc-a"].stopped)
        self.assertTrue(FakeMedia.instances[-1].stopped)
        self.assertEqual(self.m.list_calls(), [])

    def test_list_calls_snapshot_and_active_calls_for(self):
        a, pa, b, pb = self.two_calls()
        calls = {c.call_id: c for c in self.m.list_calls()}
        self.assertEqual(set(calls), {a, b})
        self.assertEqual((calls[a].state, calls[b].state), (S.HELD, S.CONNECTED))
        self.assertEqual((self.m.active_calls_for("acc-a"), self.m.active_calls_for("acc-b")), (1, 1))
        self.assertEqual(self.m.active_calls_for("acc-zzz"), 0)

    def test_ended_event_carries_final_info(self):
        a, pa = self.rig.connected_call("100", 0)
        pa.bye()
        ev = self.rig.last_state(a)
        self.assertEqual((ev.state, ev.end_reason, ev.is_active), (S.ENDED, EndReason.REMOTE_HANGUP, False))

    def test_terminate_all_480_for_incoming_bye_cancel_for_rest(self):
        a, pa, b, pb = self.two_calls()
        cid, p = self.rig.incoming(0)
        self.m.terminate_all()
        self.assertEqual(self.rig.sent(0)[-1].status, 480)
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)
        self.assertEqual(len(self.rig.sent(1, "BYE")), 1)

    def test_terminate_all_cancels_dialing(self):
        a = self.rig.call("100", 0)
        self.rig.peer_of(a).ringing()
        self.m.terminate_all()
        self.assertEqual(len(self.rig.sent(0, "CANCEL")), 1)

    def test_terminate_all_idempotent_and_idle(self):
        self.assertTrue(self.m.idle)
        self.m.terminate_all()
        a, pa = self.rig.connected_call("100", 0)
        self.m.terminate_all()
        self.m.terminate_all()
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)
        self.assertFalse(self.m.idle)
        pa.reply_to(self.rig.sent(0, "BYE")[0], 200)
        self.assertTrue(self.m.idle)

    def test_shutdown_releases_everything(self):
        a, pa, b, pb = self.two_calls()
        cid, p = self.rig.incoming(0)
        self.m.shutdown()
        self.assertEqual(self.rig.allocator.in_use, [])
        self.assertTrue(all(m.stopped for m in FakeMedia.instances if m.started))
        self.assertIsNone(self.backend.ringtone_kind)
        self.assertIsNone(self.m._beep_timer)

    def test_incoming_dtmf_event_flows_through_runtime(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.sessions[a].media.on_dtmf("7")
        evs = self.rig.of_type(DtmfReceived)
        self.assertEqual((evs[-1].digit, evs[-1].call_id, evs[-1].account_id), ("7", a, "acc-a"))

    def test_audio_failure_from_media_is_an_event_with_call_id(self):
        a, pa = self.rig.connected_call("100", 0)
        self.m.sessions[a].media.on_failure("falha qualquer")
        ev = self.rig.of_type(AudioFailure)[-1]
        self.assertEqual((ev.message, ev.call_id), ("falha qualquer", a))
        self.assertEqual(self.st(a), S.CONNECTED)  # nunca derruba a chamada


class RuntimeDispatchTest(MgrCase):
    def test_invite_to_account_b_goes_to_b_only(self):
        cid, p = self.rig.incoming(1)
        self.assertEqual(self.m.sessions[cid].account_id, "acc-b")
        self.assertEqual([m for m in self.rig.sent(0) if m.is_response and m.status == 180], [])

    def test_two_calls_same_remote_user_two_accounts_do_not_mix(self):
        c1, p1 = self.rig.incoming(0, from_user="2000")
        c2, p2 = self.rig.incoming(1, from_user="2000")
        self.m.answer(c1)
        p1.ack()
        p2.cancel()
        self.assertEqual(self.st(c1), S.CONNECTED)
        self.assertEqual(self.st(c2), S.ENDED)

    def test_options_out_of_dialog(self):
        from softphone.domain.sip_message import SipMessage, new_branch

        m = SipMessage(method="OPTIONS", uri="sip:1001@x")
        m.add("Via", f"SIP/2.0/UDP 10.0.0.1:5060;branch={new_branch()}")
        m.add("From", "<sip:s@x>;tag=1")
        m.add("To", "<sip:1001@x>")
        m.add("Call-ID", "opt1")
        m.add("CSeq", "1 OPTIONS")
        self.rig.inject("acc-a", m)
        self.assertEqual(self.rig.sent(0)[-1].status, 200)

    def test_unknown_method_405(self):
        from softphone.domain.sip_message import SipMessage, new_branch

        m = SipMessage(method="SUBSCRIBE", uri="sip:1001@x")
        m.add("Via", f"SIP/2.0/UDP 10.0.0.1:5060;branch={new_branch()}")
        m.add("From", "<sip:s@x>;tag=1")
        m.add("To", "<sip:1001@x>")
        m.add("Call-ID", "sub1")
        m.add("CSeq", "1 SUBSCRIBE")
        self.rig.inject("acc-a", m)
        self.assertEqual(self.rig.sent(0)[-1].status, 405)


if __name__ == "__main__":
    unittest.main()
