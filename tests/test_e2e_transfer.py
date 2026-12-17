"""E2E da transferência cega (REFER, RFC 3515): serviço real + FakeSipServer UDP no loopback.

Timers rápidos (t1=0.02): o timeout do REFER e o silêncio pós-202 levam ~1,3 s (64*T1).
"""

from __future__ import annotations

import time
import unittest

from softphone.core.events import CallStateChanged, TransferFailed
from softphone.domain.enums import CallState, EndReason
from tests.e2e_base import E2ECase
from tests.helpers import wait_until

S = CallState


class TransferE2ETest(E2ECase):
    def setUp(self):
        super().setUp()
        self.srv, self.aid = self.one_account()

    # ------------------------------------------------------------------ utilidades
    def connect(self, number="100"):
        cid = self.svc.call(number, self.aid)
        self.wait_call_state(cid, S.CONNECTED)
        return cid, self.srv.wait_call(number)

    def wait_xfer(self, cid, state, timeout=3.0):
        return self.wait_event(lambda e: isinstance(e, CallStateChanged) and e.call_id == cid
                               and e.transfer_state == state, timeout, msg=f"transfer_state {state}")

    def wait_failed(self, cid=None, timeout=3.0) -> TransferFailed:
        return self.wait_event(lambda e: isinstance(e, TransferFailed) and (cid is None or e.call_id == cid),
                               timeout, msg="TransferFailed")

    def assert_call_alive(self, cid, fc):
        """A chamada original segue CONNECTED, sem transferência pendente e sem BYE."""
        last = self.last_state(cid)
        self.assertEqual(last.state, S.CONNECTED)
        self.assertEqual(last.transfer_state, "")
        self.assertEqual(fc.byes_received, 0)
        self.assertEqual(self.srv.requests("BYE"), [])
        self.assertIn(cid, self.active_ids())

    def no_new(self, method, before, wait=0.15):
        time.sleep(wait)
        self.assertEqual(len(self.srv.requests(method)), before)

    # ------------------------------------------------------------------ 1. sucesso
    def test_01_success_ends_with_transferred_and_bye(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        ref = self.srv.wait_for("REFER")
        self.assertEqual(ref.get("Refer-To"), "<sip:200@pbx.test>")
        self.assertEqual(ref.get("Referred-By"), "<sip:1001@pbx.test>")
        self.assertIn("1001", ref.get("Contact") or "")
        self.assertEqual(ref.call_id, fc.sip_call_id)
        self.assertEqual(ref.cseq[1], "REFER")
        req = self.wait_xfer(cid, "REQUESTED")
        self.assertEqual(req.transfer_target, "sip:200@pbx.test")
        acc = self.wait_xfer(cid, "ACCEPTED")
        self.assertEqual(acc.state, S.CONNECTED)
        fc.notify_refer("SIP/2.0 100 Trying")
        fc.wait_status(200, method="NOTIFY")
        fc.notify_refer("SIP/2.0 180 Ringing")
        self.wait_event(lambda e: isinstance(e, CallStateChanged) and e.call_id == cid
                        and e.transfer_detail == "180 Ringing", msg="detalhe 180 Ringing")
        self.assertEqual(self.srv.requests("BYE"), [])  # ainda não concluiu
        fc.notify_refer("SIP/2.0 200 OK", state="terminated;reason=noresource")
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.TRANSFERRED)
        self.srv.wait_for("BYE")
        self.assertEqual(self.evs(TransferFailed), [])
        wait_until(lambda: self.svc.allocator.in_use == [])
        self.assertEqual(self.active_ids(), [])

    def test_01b_success_then_clean_shutdown(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        fc.notify_refer("SIP/2.0 200 OK")
        self.wait_call_state(cid, S.ENDED)
        self.assert_clean_shutdown()

    def test_01c_full_uri_target_is_used_verbatim(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "sip:bob@example.com")
        self.assertEqual(self.srv.wait_for("REFER").get("Refer-To"), "<sip:bob@example.com>")

    # ------------------------------------------------------------------ 2. 401 digest
    def test_02_refer_401_digest_retry(self):
        self.srv.refer_challenge = 1
        cid, fc = self.connect()
        ok_before = self.srv.digest_ok
        self.svc.transfer(cid, "200")
        self.srv.wait_for("REFER", 2)
        second = self.srv.refers[1]
        self.assertIn("Digest", second.get("Authorization") or "")
        self.assertIn('username="1001"', second.get("Authorization"))
        self.assertGreater(second.cseq[0], self.srv.refers[0].cseq[0])
        self.assertEqual(second.get("Refer-To"), "<sip:200@pbx.test>")  # mesmo pedido, só com credencial
        self.wait_xfer(cid, "ACCEPTED")
        self.assertEqual(self.srv.digest_ok, ok_before + 1)
        self.assertEqual(self.srv.digest_mismatch, [])
        self.assertEqual(self.evs(TransferFailed), [])
        fc.notify_refer("SIP/2.0 200 OK")
        self.assertEqual(self.wait_call_state(cid, S.ENDED).end_reason, EndReason.TRANSFERRED)

    # ------------------------------------------------------------------ 3. 405 / 403 / 603
    def _refused(self, code):
        self.srv.refer_response = code
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        tf = self.wait_failed(cid)
        self.assertEqual(tf.code, code)
        self.assertIn(str(code), tf.reason)
        self.assertEqual(tf.target, "sip:200@pbx.test")
        self.assertEqual(tf.account_id, self.aid)
        wait_until(lambda: self.last_state(cid).transfer_state == "", msg="transferência limpa")
        self.assert_call_alive(cid, fc)
        return cid, fc

    def test_03a_refer_405(self):
        self._refused(405)

    def test_03b_refer_403(self):
        self._refused(403)

    def test_03c_refer_603(self):
        self._refused(603)

    def test_03d_after_refusal_new_transfer_allowed(self):
        cid, fc = self._refused(405)
        self.srv.refer_response = 202
        self.svc.transfer(cid, "300")
        self.srv.wait_for("REFER", 2)
        self.wait_xfer(cid, "ACCEPTED")

    # ------------------------------------------------------------------ 4. sem resposta
    def test_04_refer_without_response_times_out(self):
        self.srv.refer_response = 0
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "REQUESTED")
        tf = self.wait_failed(cid, timeout=4.0)
        self.assertIsNone(tf.code)
        self.assertTrue(tf.reason)
        wait_until(lambda: self.last_state(cid).transfer_state == "")
        self.assert_call_alive(cid, fc)
        self.assertGreaterEqual(len(self.srv.requests("REFER")), 2)  # retransmissões

    # ------------------------------------------------------------------ 5. NOTIFY de falha
    def test_05a_notify_failure_code(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        fc.notify_refer("SIP/2.0 486 Busy Here", state="terminated;reason=noresource")
        tf = self.wait_failed(cid)
        self.assertEqual(tf.code, 486)
        self.assertIn("Busy", tf.reason)
        wait_until(lambda: self.last_state(cid).transfer_state == "")
        self.assert_call_alive(cid, fc)
        self.assertEqual(len(self.evs(TransferFailed)), 1)  # um terminated posterior não duplica
        fc.wait_status(200, method="NOTIFY")

    def test_05b_notify_terminated_without_result(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        fc.notify_refer(None, state="terminated;reason=timeout")
        tf = self.wait_failed(cid)
        self.assertIsNone(tf.code)
        self.assert_call_alive(cid, fc)

    def test_05c_notify_before_refer_2xx_counts_as_accepted(self):
        self.srv.refer_response = 0  # o 2xx nunca chega, só o NOTIFY
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.srv.wait_for("REFER")
        fc.notify_refer("SIP/2.0 100 Trying")
        self.wait_xfer(cid, "ACCEPTED")
        fc.notify_refer("SIP/2.0 200 OK")
        self.assertEqual(self.wait_call_state(cid, S.ENDED).end_reason, EndReason.TRANSFERRED)

    # ------------------------------------------------------------------ 6. 202 sem NOTIFY
    def test_06_202_without_notify_keeps_call(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        tf = self.wait_failed(cid, timeout=4.0)  # silêncio 64*T1
        self.assertIsNone(tf.code)
        self.assertIn("confirma", tf.reason.lower())
        wait_until(lambda: self.last_state(cid).transfer_state == "")
        self.assert_call_alive(cid, fc)

    def test_06b_progress_notify_rearms_silence_timer(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        for _ in range(4):  # ~0,8 s no total, cada intervalo < 1,28 s; o total passa de 1,28 s se não rearmasse
            time.sleep(0.4)
            fc.notify_refer("SIP/2.0 180 Ringing")
        time.sleep(0.4)
        self.assertEqual(self.evs(TransferFailed), [])
        self.assertEqual(self.last_state(cid).transfer_state, "ACCEPTED")

    # ------------------------------------------------------------------ 7. BYE remoto
    def test_07_remote_bye_after_accepted_is_transferred(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        fc.bye()
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.TRANSFERRED)
        wait_until(lambda: self.svc.allocator.in_use == [])

    def test_07b_remote_bye_without_transfer_is_remote_hangup(self):
        cid, fc = self.connect()
        fc.bye()
        self.assertEqual(self.wait_call_state(cid, S.ENDED).end_reason, EndReason.REMOTE_HANGUP)

    # ------------------------------------------------------------------ 8. hangup durante
    def test_08_hangup_during_transfer(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        self.svc.hangup(cid)
        end = self.wait_call_state(cid, S.ENDED)
        self.assertEqual(end.end_reason, EndReason.LOCAL_HANGUP)
        self.assertEqual(end.transfer_state, "")
        self.srv.wait_for("BYE")
        # NOTIFY tardio é respondido pelo transporte/diálogo sem reviver nada
        before = len(self.evs())
        fc.notify_refer("SIP/2.0 200 OK")
        time.sleep(0.2)
        self.assertEqual(self.evs(TransferFailed), [])
        self.assertEqual(self.active_ids(), [])
        self.assertEqual([e for e in self.evs()[before:] if isinstance(e, CallStateChanged)
                          and e.state is not S.ENDED], [])
        wait_until(lambda: self.svc.allocator.in_use == [])

    def test_08b_hangup_while_refer_unanswered(self):
        self.srv.refer_response = 0
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "REQUESTED")
        self.svc.hangup(cid)
        self.assertEqual(self.wait_call_state(cid, S.ENDED).end_reason, EndReason.LOCAL_HANGUP)
        for _ in range(8):  # ~1,6 s: passa do timer F (64*T1 = 1,28 s); nada de TransferFailed tardio
            time.sleep(0.2)
        self.assertEqual(self.evs(TransferFailed), [])

    # ------------------------------------------------------------------ 9. destino inválido
    def test_09_invalid_target_fails_without_refer(self):
        cid, fc = self.connect()
        for bad in ("", "   ", "200\r\nBye: x", "<sip:a@b>", "x" * 300):
            n = len(self.evs(TransferFailed))
            self.svc.transfer(cid, bad)
            wait_until(lambda: len(self.evs(TransferFailed)) > n, msg=f"TransferFailed para {bad[:10]!r}")
            tf = self.evs(TransferFailed)[-1]
            self.assertEqual(tf.call_id, cid)
            self.assertTrue(tf.reason)
        self.no_new("REFER", 0)
        self.assert_call_alive(cid, fc)

    def test_09a_inner_spaces_are_dial_formatting_like_outgoing(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "11 2222")  # mesmo tratamento do discador: espaços de formatação somem
        self.assertEqual(self.srv.wait_for("REFER").get("Refer-To"), "<sip:112222@pbx.test>")

    def test_09b_unknown_call(self):
        self.svc.transfer("nao-existe", "200")
        tf = self.wait_failed("nao-existe")
        self.assertTrue(tf.reason)
        self.assertEqual(self.srv.requests("REFER"), [])

    def test_09c_not_connected_call(self):
        cid = self.svc.call("103", self.aid)  # no_answer: fica tocando
        self.wait_call_state(cid, S.RINGING)
        self.svc.transfer(cid, "200")
        self.wait_failed(cid)
        self.assertEqual(self.srv.requests("REFER"), [])
        self.srv.wait_call("103").answer()
        self.wait_call_state(cid, S.CONNECTED)

    def test_09d_second_transfer_while_pending_is_rejected(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        self.svc.transfer(cid, "300")
        tf = self.wait_failed(cid)
        self.assertIn("andamento", tf.reason)
        self.assertEqual(len(self.srv.requests("REFER")), 1)
        self.assertEqual(self.last_state(cid).transfer_state, "ACCEPTED")  # a primeira segue valendo

    # ------------------------------------------------------------------ 10. hold bloqueado
    def test_10_hold_blocked_during_transfer(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        invites = len(self.srv.requests("INVITE"))
        self.svc.set_hold(cid, True)
        self.no_new("INVITE", invites, wait=0.3)  # nenhum re-INVITE
        self.assertEqual(self.last_state(cid).state, S.CONNECTED)
        self.assertFalse(self.last_state(cid).on_hold)

    def test_10b_hold_allowed_again_after_failure(self):
        self.srv.refer_response = 603
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_failed(cid)
        wait_until(lambda: self.last_state(cid).transfer_state == "")
        self.svc.set_hold(cid, True)
        self.wait_call_state(cid, S.HELD)

    # ------------------------------------------------------------------ 11. HELD
    def test_11_transfer_from_held(self):
        cid, fc = self.connect()
        self.svc.set_hold(cid, True)
        self.wait_call_state(cid, S.HELD)
        self.svc.transfer(cid, "200")
        ref = self.srv.wait_for("REFER")
        self.assertEqual(ref.get("Refer-To"), "<sip:200@pbx.test>")
        acc = self.wait_xfer(cid, "ACCEPTED")
        self.assertEqual(acc.state, S.HELD)
        invites = len(self.srv.requests("INVITE"))
        self.svc.switch_to(cid)  # retomar também fica bloqueado durante a transferência
        self.no_new("INVITE", invites, wait=0.3)
        self.assertEqual(self.last_state(cid).state, S.HELD)
        fc.notify_refer("SIP/2.0 200 OK")
        self.assertEqual(self.wait_call_state(cid, S.ENDED).end_reason, EndReason.TRANSFERRED)
        self.srv.wait_for("BYE")

    # ------------------------------------------------------------------ 12. NOTIFY de outro evento
    def test_12_notify_other_event_is_ignored_but_answered(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        fc.notify_refer("SIP/2.0 200 OK", event="talk")  # frag de sucesso, mas Event diferente
        fc.wait_status(200, method="NOTIFY")
        time.sleep(0.15)
        self.assertEqual(self.last_state(cid).state, S.CONNECTED)
        self.assertEqual(self.last_state(cid).transfer_state, "ACCEPTED")
        self.assertEqual(self.srv.requests("BYE"), [])
        self.assertEqual(self.evs(TransferFailed), [])

    def test_12b_refer_notify_without_pending_transfer_is_ok(self):
        cid, fc = self.connect()
        fc.notify_refer("SIP/2.0 200 OK")
        fc.wait_status(200, method="NOTIFY")
        time.sleep(0.1)
        self.assert_call_alive(cid, fc)
        self.assertEqual(self.evs(TransferFailed), [])

    def test_12c_notify_garbage_body_does_not_break(self):
        cid, fc = self.connect()
        self.svc.transfer(cid, "200")
        self.wait_xfer(cid, "ACCEPTED")
        fc._send_in_dialog("NOTIFY", b"isto nao e sipfrag\r\n", extra=(("Event", "refer"),
                                                                      ("Subscription-State", "active")),
                           content_type="message/sipfrag")
        fc.wait_status(200, method="NOTIFY")
        self.assertEqual(self.last_state(cid).state, S.CONNECTED)
        self.assertEqual(self.last_state(cid).transfer_state, "ACCEPTED")
        self.assertEqual(self.srv.requests("BYE"), [])

    # ------------------------------------------------------------------ 13. REFER recebido continua 405
    def test_13_incoming_refer_is_still_405(self):
        cid, fc = self.connect()
        r = fc._send_in_dialog("REFER", extra=(("Refer-To", "<sip:x@y>"),))
        fc.wait_status(405, method="REFER")
        self.assert_call_alive(cid, fc)


if __name__ == "__main__":
    unittest.main()
