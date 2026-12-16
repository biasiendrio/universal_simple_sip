"""CallSession: diálogo, FSM, SDP, CANCEL/ACK/BYE, re-INVITE, glare (spec v2, §4.5, §8, §11.3).

Bancada síncrona (``core_rig``): FakeTransport + FakeClock + mídia falsa. Sem rede, sem threads.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from unittest import mock

from softphone.core.events import AudioFailure, HistoryChanged
from softphone.core.rtp_ports import PortExhausted
from softphone.domain.digest import parse_auth_params
from softphone.domain.enums import CallState, Direction, EndReason
from softphone.domain.sdp import parse_sdp
from softphone.domain.sip_message import SipMessage, parse_message
from softphone.domain.sip_uri import parse_name_addr
from tests.core_rig import CoreRig, FakeMedia
from tests.helpers import independent_digest

S = CallState


class RigCase(unittest.TestCase):
    rig_kw: dict = {}

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="softphone-qa-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.rig = CoreRig(self._tmp, **self.rig_kw)
        self.addCleanup(self.rig.shutdown)

    def sess(self, cid):
        return self.rig.manager.sessions[cid]

    def sdp_of(self, msg):
        sd = parse_sdp(msg.body)
        return sd, sd.audio()


class OutgoingInviteTest(RigCase):
    def test_invite_shape_and_sdp(self):
        cid = self.rig.call("(11) 4000-1234", 0)
        inv = self.rig.sent(0, "INVITE")[0]
        s = self.sess(cid)
        self.assertEqual(inv.uri, "sip:1140001234@pbx1.test")
        self.assertIn("<sip:1001@pbx1.test>;tag=", inv.get("From"))
        self.assertEqual(inv.get("To"), "<sip:1140001234@pbx1.test>")
        self.assertEqual(inv.get("Contact"), "<sip:1001@10.0.9.1:5061;transport=udp>")
        self.assertIn(";rport;branch=z9hG4bK", inv.get("Via"))
        self.assertEqual(inv.cseq, (1, "INVITE"))
        self.assertEqual(inv.get("Content-Type"), "application/sdp")
        self.assertEqual(inv.get("Allow"), "INVITE, ACK, CANCEL, BYE, OPTIONS")
        sd, a = self.sdp_of(inv)
        self.assertEqual(a.formats, [0, 8, 101])
        self.assertEqual(a.port, s.rtp_port)
        self.assertEqual(a.direction, "sendrecv")
        self.assertEqual(sd.connection, "10.0.9.1")
        self.assertEqual(s.state, S.DIALING)
        self.assertEqual(self.rig.transports["acc-a"].sent[-1][1], ("10.0.0.1", 5060))

    def test_sip_address_with_at_sign(self):
        self.rig.call("bob@other.example", 0)
        self.assertEqual(self.rig.sent(0, "INVITE")[0].uri, "sip:bob@other.example")

    def test_100_does_not_change_state_180_goes_ringing(self):
        cid = self.rig.call("100", 0)
        p = self.rig.peer_of(cid)
        p.trying()
        self.assertEqual(self.sess(cid).state, S.DIALING)
        p.ringing()
        self.assertEqual(self.sess(cid).state, S.RINGING)
        p.ringing()  # 180 repetido
        self.assertEqual(self.sess(cid).state, S.RINGING)

    def test_200_connects_acks_with_route_set_and_target(self):
        cid = self.rig.call("100", 0)
        p = self.rig.peer_of(cid)
        p.ringing()
        p.respond(200, body=p.sdp(), extra=[("Record-Route", "<sip:rr1.example;lr>"), ("Record-Route", "<sip:rr2.example;lr>"),
                                            ("Contact", "<sip:peer@10.0.0.77:5099>")])
        s = self.sess(cid)
        self.assertEqual(s.state, S.CONNECTED)
        self.assertIsNotNone(s.connected_at)
        ack = self.rig.sent(0, "ACK")[-1]
        self.assertEqual(ack.uri, "sip:peer@10.0.0.77:5099")
        self.assertEqual(ack.get_all("Route"), ["<sip:rr2.example;lr>", "<sip:rr1.example;lr>"])
        self.assertEqual(ack.cseq, (1, "ACK"))
        self.assertIn("tag=" + p.tag, ack.get("To"))
        self.assertNotEqual(ack.branch, self.rig.sent(0, "INVITE")[0].branch)  # ACK de 2xx tem branch novo
        # RTP aponta para o SDP do par
        self.assertEqual(s.media.remote, ("10.0.0.1", p.rtp_port))

    def test_retransmitted_200_is_reacked(self):
        cid, p = self.rig.connected_call()
        n = len(self.rig.sent(0, "ACK"))
        self.rig.inject("acc-a", p.last_response, ("10.0.0.1", 5060))
        self.assertEqual(len(self.rig.sent(0, "ACK")), n + 1)
        self.assertEqual(self.sess(cid).state, S.CONNECTED)

    def test_failure_responses(self):
        cases = [(486, EndReason.BUSY), (600, EndReason.BUSY), (603, EndReason.REJECTED_REMOTE), (404, EndReason.FAILED),
                 (503, EndReason.FAILED), (302, EndReason.FAILED)]
        for code, reason in cases:
            with self.subTest(code=code):
                cid = self.rig.call("100", 0)
                self.rig.peer_of(cid).reject(code)
                ev = self.rig.last_state(cid)
                self.assertEqual((ev.state, ev.end_reason, ev.code), (S.ENDED, reason, code))
                self.assertIn(str(code), ev.reason)
                self.assertNotIn(cid, self.rig.manager.sessions)
                self.assertEqual(self.rig.sent(0, "ACK")[-1].cseq[1], "ACK")  # ACK da transação

    def test_302_not_followed(self):
        cid = self.rig.call("100", 0)
        n = len(self.rig.sent(0, "INVITE"))
        self.rig.peer_of(cid).respond(302, extra=[("Contact", "<sip:other@elsewhere>")])
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
        self.assertIn("redirecionamento", self.rig.last_state(cid).reason)

    def test_invite_timeout_32s(self):
        cid = self.rig.call("100", 0)
        for _ in range(124):
            self.rig.tick(0.25)
        self.assertEqual(self.sess(cid).state, S.DIALING)
        for _ in range(8):
            self.rig.tick(0.25)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.TIMEOUT))
        retx = [m for m in self.rig.sent(0, "INVITE") if m.call_id == ev.sip_call_id]
        self.assertGreaterEqual(len(retx), 5)

    def test_auth_challenge_on_invite_then_success(self):
        cid = self.rig.call("100", 0)
        p = self.rig.peer_of(cid)
        p.respond(401, extra=[("WWW-Authenticate", 'Digest realm="pbx", nonce="NN1", algorithm=MD5, qop="auth"')])
        invs = self.rig.sent(0, "INVITE")
        self.assertEqual(len(invs), 2)
        self.assertEqual(invs[1].cseq[0], 2)
        self.assertEqual(invs[1].call_id, invs[0].call_id)
        a = parse_auth_params(invs[1].get("Authorization"))
        self.assertEqual(a["response"], independent_digest("1001", "pbx", "pw", "INVITE", invs[1].uri, "NN1", a["nc"], a["cnonce"], "auth"))
        self.assertEqual(self.sess(cid).state, S.DIALING)
        p2 = self.rig.peer_of(cid)
        p2.ringing()
        p2.answer()
        self.assertEqual(self.sess(cid).state, S.CONNECTED)

    def test_auth_second_401_fails(self):
        cid = self.rig.call("100", 0)
        ch = [("Proxy-Authenticate", 'Digest realm="pbx", nonce="NN", algorithm=MD5, qop="auth"')]
        self.rig.peer_of(cid).respond(407, extra=ch)
        self.rig.peer_of(cid).respond(407, extra=ch)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.FAILED))
        self.assertEqual(len(self.rig.sent(0, "INVITE")), 2)

    def test_early_media_recvonly_then_attached(self):
        cid = self.rig.call("104", 0)
        p = self.rig.peer_of(cid)
        p.ringing(early_media=True)
        s = self.sess(cid)
        self.assertTrue(s.early_media)
        self.assertEqual(s.state, S.RINGING)
        self.assertEqual(s.media.mode, "recvonly")
        self.assertTrue(self.rig.last_state(cid).early_media)
        p.answer()
        self.assertEqual(s.media.mode, "attached")
        self.assertEqual(self.rig.sent(0, "ACK")[-1].cseq[1], "ACK")

    def test_200_without_any_sdp_ends_with_bye(self):
        cid = self.rig.call("100", 0)
        self.rig.peer_of(cid).respond(200)
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)
        self.assertEqual(self.sess(cid).state, S.TERMINATING)

    def test_unsupported_codec_in_200_ends(self):
        cid = self.rig.call("100", 0)
        p = self.rig.peer_of(cid)
        p.respond(200, body=b"v=0\r\no=- 1 1 IN IP4 10.0.0.1\r\ns=-\r\nc=IN IP4 10.0.0.1\r\nt=0 0\r\nm=audio 4000 RTP/AVP 18\r\n")
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)

    def test_rtp_port_exhausted_fails_call(self):
        with mock.patch.object(self.rig.allocator, "acquire", side_effect=PortExhausted("sem portas")):
            cid = self.rig.call("100", 0)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.FAILED))
        self.assertIn("portas", ev.reason)
        self.assertEqual(self.rig.sent(0, "INVITE"), [])

    def test_dns_failure_fails_call(self):
        self.rig.rt(0).endpoint.server_addr = None
        self.rig.transports["acc-a"].fail_resolve = True
        cid = self.rig.call("100", 0)
        self.assertIn("resolver", self.rig.last_state(cid).reason)

    def test_sdp_ports_released_on_end(self):
        cid, p = self.rig.connected_call()
        self.assertEqual(len(self.rig.allocator.in_use), 1)
        self.rig.manager.hangup(cid)
        p.reply_to(self.rig.sent(0, "BYE")[-1], 200)
        self.assertEqual(self.rig.allocator.in_use, [])
        self.assertTrue(FakeMedia.instances[-1].stopped)


class CancelTest(RigCase):
    def test_cancel_only_after_first_provisional(self):
        cid = self.rig.call("100", 0)
        self.rig.manager.hangup(cid)
        s = self.sess(cid)
        self.assertEqual(s.state, S.CANCELLING)
        self.assertTrue(s.cancel_pending)
        self.assertEqual(self.rig.sent(0, "CANCEL"), [])  # RFC 3261 §9.1
        p = self.rig.peer_of(cid)
        p.ringing()
        cancels = self.rig.sent(0, "CANCEL")
        self.assertEqual(len(cancels), 1)
        self.assertFalse(s.cancel_pending)
        inv = self.rig.sent(0, "INVITE")[0]
        c = cancels[0]
        self.assertEqual((c.branch, c.cseq, c.uri, c.call_id), (inv.branch, (1, "CANCEL"), inv.uri, inv.call_id))
        # 200 ao CANCEL + 487 ao INVITE
        p.reply_to(c, 200)
        p.reject(487)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.CANCELLED))
        self.assertEqual(self.rig.sent(0, "BYE"), [])
        self.assertEqual(self.rig.sent(0, "ACK")[-1].cseq, (1, "ACK"))

    def test_100_trying_counts_as_provisional(self):
        cid = self.rig.call("100", 0)
        self.rig.manager.hangup(cid)
        self.rig.peer_of(cid).trying()
        self.assertEqual(len(self.rig.sent(0, "CANCEL")), 1)

    def test_cancel_after_provisional_is_immediate(self):
        cid = self.rig.call("100", 0)
        self.rig.peer_of(cid).ringing()
        self.rig.manager.hangup(cid)
        self.assertEqual(len(self.rig.sent(0, "CANCEL")), 1)
        self.assertEqual(self.sess(cid).state, S.CANCELLING)

    def test_2xx_race_after_cancel_acks_and_byes(self):
        cid = self.rig.call("100", 0)
        p = self.rig.peer_of(cid)
        p.ringing()
        self.rig.manager.hangup(cid)
        p.answer()  # 200 cruzou com o CANCEL
        s = self.sess(cid)
        self.assertEqual(s.state, S.TERMINATING)
        self.assertEqual(self.rig.sent(0, "ACK")[-1].cseq[1], "ACK")
        bye = self.rig.sent(0, "BYE")
        self.assertEqual(len(bye), 1)
        p.reply_to(bye[0], 200)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.CANCELLED))
        self.assertEqual(self.rig.allocator.in_use, [])

    def test_cancel_without_487_gives_up(self):
        cid = self.rig.call("100", 0)
        self.rig.peer_of(cid).ringing()
        self.rig.manager.hangup(cid)
        self.rig.tick(33)
        self.assertEqual(self.rig.last_state(cid).end_reason, EndReason.CANCELLED)
        self.assertEqual(self.rig.manager.sessions, {})

    def test_cancel_481_ends(self):
        cid = self.rig.call("100", 0)
        p = self.rig.peer_of(cid)
        p.ringing()
        self.rig.manager.hangup(cid)
        p.reply_to(self.rig.sent(0, "CANCEL")[0], 481)
        self.assertEqual(self.rig.last_state(cid).state, S.ENDED)

    def test_hangup_twice_is_harmless(self):
        cid = self.rig.call("100", 0)
        self.rig.peer_of(cid).ringing()
        self.rig.manager.hangup(cid)
        self.rig.manager.hangup(cid)
        self.assertEqual(len(self.rig.sent(0, "CANCEL")), 1)


class IncomingTest(RigCase):
    def test_100_and_180_with_tag_and_incoming_event(self):
        cid, p = self.rig.incoming(0, from_user="2000", display="Maria")
        sent = self.rig.sent(0)[-2:]
        self.assertEqual([m.status for m in sent], [100, 180])
        self.assertNotIn("tag=", sent[0].get("To"))
        self.assertIn("tag=", sent[1].get("To"))
        self.assertEqual(sent[1].get("Contact"), "<sip:1001@10.0.9.1:5061;transport=udp>")
        ev = self.rig.incoming_events()[0]
        self.assertEqual((ev.account_id, ev.remote_number, ev.remote_name, ev.waiting, ev.account_label),
                         ("acc-a", "2000", "Maria", False, "Conta A"))
        self.assertEqual(ev.call_id, cid)
        self.assertEqual(self.sess(cid).state, S.INCOMING)
        self.assertEqual(self.sess(cid).direction, Direction.IN)

    def test_answer_sends_200_with_sdp_and_retransmits_until_ack(self):
        cid, p = self.rig.incoming(0)
        self.rig.manager.answer(cid)
        s = self.sess(cid)
        self.assertEqual(s.state, S.ANSWERING)
        ok = [m for m in self.rig.sent(0) if m.is_response and m.status == 200][0]
        _, a = self.sdp_of(ok)
        self.assertEqual(a.port, s.rtp_port)
        self.assertEqual(a.formats, [0, 101])  # só o codec escolhido + telephone-event
        self.assertEqual(ok.cseq, (1, "INVITE"))
        n = len([m for m in self.rig.sent(0) if m.is_response and m.status == 200])
        self.rig.tick(0.5)
        self.rig.tick(1.0)
        self.assertEqual(len([m for m in self.rig.sent(0) if m.is_response and m.status == 200]), n + 2)
        p.ack()
        self.assertEqual(s.state, S.CONNECTED)
        self.assertIsNotNone(s.connected_at)
        m2 = len([m for m in self.rig.sent(0) if m.is_response and m.status == 200])
        self.rig.tick(20)
        self.assertEqual(len([m for m in self.rig.sent(0) if m.is_response and m.status == 200]), m2)
        self.assertEqual(s.media.mode, "attached")

    def test_no_ack_times_out_with_bye(self):
        cid, p = self.rig.incoming(0)
        self.rig.manager.answer(cid)
        self.rig.tick(33)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.TIMEOUT))
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)
        self.assertEqual(self.rig.allocator.in_use, [])

    def test_remote_cancel_is_missed(self):
        cid, p = self.rig.incoming(0)
        c = p.cancel()
        sent = [m for m in self.rig.sent(0) if m.is_response]
        self.assertEqual([(m.status, m.cseq[1]) for m in sent[-2:]], [(200, "CANCEL"), (487, "INVITE")])
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason, ev.code), (S.ENDED, EndReason.MISSED, 487))
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.account_id, h.account_label, h.end_reason, h.duration_s), ("missed", "acc-a", "Conta A", "MISSED", 0))
        self.assertTrue(self.rig.of_type(HistoryChanged))

    def test_reject_default_and_603(self):
        cid, p = self.rig.incoming(0)
        self.rig.manager.reject(cid)
        self.assertEqual(self.rig.sent(0)[-1].status, 486)
        self.assertIn("tag=", self.rig.sent(0)[-1].get("To"))
        cid2, _ = self.rig.incoming(0)
        self.rig.manager.reject(cid2, 603)
        self.assertEqual(self.rig.sent(0)[-1].status, 603)
        h = self.rig.history_entries()
        self.assertEqual([(x.direction, x.end_reason, x.duration_s) for x in h], [("in", "REJECTED_LOCAL", 0)] * 2)

    def test_hangup_on_incoming_equals_reject(self):
        cid, _ = self.rig.incoming(0)
        self.rig.manager.hangup(cid)
        self.assertEqual(self.rig.sent(0)[-1].status, 486)
        self.assertEqual(self.rig.last_state(cid).end_reason, EndReason.REJECTED_LOCAL)

    def test_remote_bye_when_connected(self):
        cid, p = self.rig.incoming(0)
        self.rig.manager.answer(cid)
        p.ack()
        self.rig.clear_events()
        bye = p.bye()
        self.assertEqual(self.rig.sent(0)[-1].status, 200)
        self.assertEqual(self.rig.sent(0)[-1].cseq[1], "BYE")
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.REMOTE_HANGUP))
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.end_reason), ("in", "REMOTE_HANGUP"))
        self.assertEqual(self.rig.allocator.in_use, [])

    def test_no_compatible_codec_is_488(self):
        rig = self.rig
        from softphone.domain.sip_message import new_branch

        m = SipMessage(method="INVITE", uri="sip:1001@10.0.9.1:5061")
        m.add("Via", f"SIP/2.0/UDP 10.0.0.1:5060;branch={new_branch()}")
        m.add("From", "<sip:2000@x>;tag=a")
        m.add("To", "<sip:1001@x>")
        m.add("Call-ID", "nocodec@peer")
        m.add("CSeq", "1 INVITE")
        m.add("Contact", "<sip:2000@10.0.0.1:5060>")
        m.add("Content-Type", "application/sdp")
        m.body = b"v=0\r\no=- 1 1 IN IP4 10.0.0.1\r\ns=-\r\nc=IN IP4 10.0.0.1\r\nt=0 0\r\nm=audio 4000 RTP/AVP 18\r\n"
        rig.inject("acc-a", m)
        self.assertEqual(rig.sent(0)[-1].status, 488)
        self.assertEqual(rig.manager.sessions, {})
        self.assertEqual(rig.allocator.in_use, [])
        self.assertEqual(rig.history_entries()[0].direction, "missed")

    def test_invite_without_sdp_gets_offer_in_200_and_answer_in_ack(self):
        cid, p = self.rig.incoming(0, with_sdp=False)
        self.rig.manager.answer(cid)
        ok = [m for m in self.rig.sent(0) if m.is_response and m.status == 200][0]
        _, a = self.sdp_of(ok)
        self.assertEqual(a.formats, [0, 8, 101])  # oferta completa
        ack = p.ack()
        ack = ack  # sem SDP no ACK: continua conectada, sem mídia negociada
        self.assertEqual(self.sess(cid).state, S.CONNECTED)

    def test_invite_without_sdp_answer_in_ack_sets_media(self):
        cid, p = self.rig.incoming(0, with_sdp=False)
        self.rig.manager.answer(cid)
        p.learn_dialog()
        m = SipMessage(method="ACK", uri="sip:1001@10.0.9.1:5061")
        m.add("Via", "SIP/2.0/UDP 10.0.0.1:5060;branch=z9hG4bKackx")
        m.add("From", p.local_hdr)
        m.add("To", p.remote_hdr)
        m.add("Call-ID", p.sip_call_id)
        m.add("CSeq", "1 ACK")
        m.add("Content-Type", "application/sdp")
        m.body = p.sdp("sendrecv")
        self.rig.inject("acc-a", m)
        self.assertEqual(self.sess(cid).media.remote, ("10.0.0.1", p.rtp_port))

    def test_retransmitted_invite_does_not_create_second_call(self):
        cid, p = self.rig.incoming(0)
        self.rig.inject("acc-a", p.inv)
        self.assertEqual(len(self.rig.manager.sessions), 1)
        self.assertEqual(len(self.rig.incoming_events()), 1)

    def test_incoming_names_when_from_has_no_display(self):
        cid, _ = self.rig.incoming(0, display="")
        self.assertEqual(self.sess(cid).remote_number, "2000")

    def test_late_cancel_after_answer_has_no_effect(self):
        cid, p = self.rig.incoming(0)
        self.rig.manager.answer(cid)
        p.ack()
        p.cancel()
        self.assertEqual(self.sess(cid).state, S.CONNECTED)


class ReinviteLocalTest(RigCase):
    def setUp(self):
        super().setUp()
        self.cid, self.p = self.rig.connected_call()
        self.s = self.sess(self.cid)
        self.port = self.s.rtp_port

    def hold(self):
        self.rig.manager.set_hold(self.cid, True)
        return self.rig.sent(0, "INVITE")[-1]

    def test_hold_sends_sendonly_same_port_version_plus_one(self):
        first = self.rig.sent(0, "INVITE")[0]
        sd0, _ = self.sdp_of(first)
        re = self.hold()
        sd, a = self.sdp_of(re)
        self.assertEqual((a.direction, a.port), ("sendonly", self.port))
        self.assertEqual(sd.sess_id, sd0.sess_id)
        self.assertEqual(sd.sess_version, sd0.sess_version + 1)
        self.assertIn("tag=" + self.p.tag, re.get("To"))
        self.assertEqual(re.call_id, first.call_id)
        self.assertEqual(re.cseq[0], 2)
        self.assertEqual(re.uri, "sip:peer@10.0.0.1:5060")
        self.assertEqual(self.s.state, S.HELD)
        self.assertEqual(self.s.media.mode, "detached")

    def test_resume_sends_sendrecv_with_next_version(self):
        self.hold()
        self.p.reply_to(self.rig.sent(0, "INVITE")[-1], 200, "recvonly")
        self.assertEqual(self.rig.sent(0, "ACK")[-1].cseq, (2, "ACK"))
        self.rig.manager.switch_to(self.cid)
        re = self.rig.sent(0, "INVITE")[-1]
        sd, a = self.sdp_of(re)
        self.assertEqual((a.direction, a.port, sd.sess_version), ("sendrecv", self.port, 3))
        self.p.reply_to(re, 200, "sendrecv")
        self.assertEqual((self.s.state, self.s.media.mode), (S.CONNECTED, "attached"))

    def test_hold_in_held_is_idempotent_no_extra_invite(self):
        self.hold()
        n = len(self.rig.sent(0, "INVITE"))
        self.rig.manager.set_hold(self.cid, True)
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
        self.assertEqual(self.s.state, S.HELD)

    def test_session_level_idempotence(self):
        self.assertTrue(self.s.set_hold(True))
        n = len(self.rig.sent(0, "INVITE"))
        self.assertTrue(self.s.set_hold(True))
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
        self.assertTrue(self.s.set_hold(False))   # volta (nova re-INVITE só depois da 1ª)
        self.assertTrue(self.s.set_hold(False))   # CONNECTED: idempotente

    def test_unhold_when_connected_is_noop(self):
        n = len(self.rig.sent(0, "INVITE"))
        self.assertTrue(self.s.set_hold(False))
        self.assertEqual(len(self.rig.sent(0, "INVITE")), n)

    def test_hold_rejected_stays_held_with_audio_failure(self):
        re = self.hold()
        self.p.reply_to(re, 488)
        self.assertEqual(self.s.state, S.HELD)
        self.assertEqual(self.s.media.mode, "detached")
        self.assertIn("Servidor recusou a espera", self.rig.audio_failures())

    def test_hold_timeout_stays_held(self):
        self.hold()
        self.rig.tick(33)
        self.assertEqual(self.s.state, S.HELD)
        self.assertTrue(any("re-INVITE" in m for m in self.rig.audio_failures()))

    def test_resume_rejected_message(self):
        self.hold()
        self.p.reply_to(self.rig.sent(0, "INVITE")[-1], 200, "recvonly")
        self.rig.manager.switch_to(self.cid)
        self.p.reply_to(self.rig.sent(0, "INVITE")[-1], 500)
        self.assertIn("Servidor recusou a retomada", self.rig.audio_failures())

    def test_glare_491_retries_after_random_delay(self):
        with mock.patch("softphone.core.call_session.random.uniform", return_value=1.0):
            re = self.hold()
            self.p.reply_to(re, 491)
            n = len(self.rig.sent(0, "INVITE"))
            self.rig.tick(0.9)
            self.assertEqual(len(self.rig.sent(0, "INVITE")), n)
            self.rig.tick(0.2)
            invs = self.rig.sent(0, "INVITE")
            self.assertEqual(len(invs), n + 1)
            self.assertEqual(self.sdp_of(invs[-1])[1].direction, "sendonly")
            self.assertEqual(invs[-1].cseq[0], invs[-2].cseq[0] + 1)
            self.p.reply_to(invs[-1], 200, "recvonly")
        self.assertEqual(self.s.state, S.HELD)
        self.assertEqual(self.rig.audio_failures(), [])

    def test_glare_delay_range_is_half_to_two_seconds(self):
        seen = []
        real = __import__("random").uniform
        with mock.patch("softphone.core.call_session.random.uniform", side_effect=lambda a, b: (seen.append((a, b)), real(a, b))[1]):
            self.p.reply_to(self.hold(), 491)
        self.assertEqual(seen, [(0.5, 2.0)])

    def test_pending_reinvite_queue_last_wins(self):
        re1 = self.hold()                              # sendonly pendente
        self.rig.manager.switch_to(self.cid)           # retomar enquanto pendente: entra na fila
        self.assertEqual(len(self.rig.sent(0, "INVITE")), 2)
        self.p.reply_to(re1, 200, "recvonly")
        invs = self.rig.sent(0, "INVITE")
        self.assertEqual(len(invs), 3)
        self.assertEqual(self.sdp_of(invs[-1])[1].direction, "sendrecv")
        self.p.reply_to(invs[-1], 200, "sendrecv")
        self.assertEqual(self.s.state, S.CONNECTED)

    def test_reinvite_401_is_retried_with_auth(self):
        re = self.hold()
        self.p.reply_to(re, 401, extra=[("WWW-Authenticate", 'Digest realm="pbx", nonce="RR1", algorithm=MD5, qop="auth"')])
        invs = self.rig.sent(0, "INVITE")
        self.assertEqual(len(invs), 3)
        self.assertIsNotNone(invs[-1].get("Authorization"))
        self.assertEqual(self.sdp_of(invs[-1])[1].direction, "sendonly")
        self.assertEqual(invs[-1].cseq[0], invs[-2].cseq[0] + 1)
        self.p.reply_to(invs[-1], 200, "recvonly")
        self.assertEqual(self.rig.audio_failures(), [])


class ReinviteRemoteTest(RigCase):
    def setUp(self):
        super().setUp()
        self.cid, self.p = self.rig.connected_call()
        self.s = self.sess(self.cid)

    def last_ok(self):
        return [m for m in self.rig.sent(0) if m.is_response and m.status == 200][-1]

    def test_remote_sendonly_answered_recvonly(self):
        self.p.reinvite("sendonly")
        ok = self.last_ok()
        self.assertEqual(ok.cseq[1], "INVITE")
        self.assertEqual(self.sdp_of(ok)[1].direction, "recvonly")
        self.assertTrue(self.s.remote_hold)
        self.assertEqual(self.s.state, S.CONNECTED)
        self.assertTrue(self.rig.last_state(self.cid).remote_hold)
        self.assertEqual(self.s.media.mode, "recvonly")
        # o mesmo SDP mantém porta e id; versão cresce
        self.assertEqual(self.sdp_of(ok)[1].port, self.s.rtp_port)

    def test_remote_inactive_answered_inactive(self):
        self.p.reinvite("inactive")
        self.assertEqual(self.sdp_of(self.last_ok())[1].direction, "inactive")
        self.assertTrue(self.s.remote_hold)

    def test_remote_resume_clears_flag(self):
        self.p.reinvite("sendonly")
        self.p.reinvite("sendrecv")
        self.assertFalse(self.s.remote_hold)
        self.assertEqual(self.sdp_of(self.last_ok())[1].direction, "sendrecv")
        self.assertEqual(self.s.media.mode, "attached")

    def test_remote_hold_while_locally_held(self):
        self.rig.manager.set_hold(self.cid, True)
        self.p.reply_to(self.rig.sent(0, "INVITE")[-1], 200, "recvonly")
        self.p.reinvite("sendrecv")
        self.assertEqual(self.sdp_of(self.last_ok())[1].direction, "sendonly")  # seguimos em espera local

    def test_sdp_version_increments_per_answer(self):
        self.p.reinvite("sendonly")
        v1 = parse_sdp(self.last_ok().body).sess_version
        self.p.reinvite("sendrecv")
        v2 = parse_sdp(self.last_ok().body).sess_version
        self.assertEqual(v2, v1 + 1)

    def test_reinvite_while_ours_pending_gets_491(self):
        self.rig.manager.set_hold(self.cid, True)
        self.p.reinvite("sendonly")
        self.assertEqual(self.rig.sent(0)[-1].status, 491)

    def test_old_cseq_gets_500(self):
        self.p.reinvite("sendonly")
        self.p.cseq = 50
        self.p.reinvite("sendrecv")
        self.assertEqual(self.rig.sent(0)[-1].status, 500)

    def test_reinvite_without_compatible_codec_gets_488(self):
        self.p.request("INVITE", b"v=0\r\no=- 1 2 IN IP4 10.0.0.1\r\ns=-\r\nc=IN IP4 10.0.0.1\r\nt=0 0\r\nm=audio 4000 RTP/AVP 18\r\n")
        self.assertEqual(self.rig.sent(0)[-1].status, 488)
        self.assertFalse(self.s.remote_hold)

    def test_reinvite_without_sdp_gets_offer_in_200(self):
        self.p.request("INVITE")
        self.assertEqual(self.sdp_of(self.last_ok())[1].direction, "sendrecv")

    def test_200_to_reinvite_retransmitted_until_ack(self):
        self.p.reinvite("sendonly")
        n = len([m for m in self.rig.sent(0) if m.is_response and m.status == 200 and m.cseq[1] == "INVITE"])
        self.rig.tick(0.5)
        self.assertEqual(len([m for m in self.rig.sent(0) if m.is_response and m.status == 200 and m.cseq[1] == "INVITE"]), n + 1)

    def test_reinvite_in_wrong_state_rejected(self):
        cid, p = self.rig.incoming(0)  # INCOMING
        p.remote_hdr = p.remote_hdr + ";tag=" + self.rig.rt(0).dialogs[p.sip_call_id].local_tag
        p.request("INVITE", p.sdp())
        self.assertEqual(self.rig.sent(0)[-1].status, 491)


class DialogMiscTest(RigCase):
    def test_remote_bye_in_held(self):
        cid, p = self.rig.connected_call()
        self.rig.manager.set_hold(cid, True)
        p.bye()
        self.assertEqual(self.rig.last_state(cid).end_reason, EndReason.REMOTE_HANGUP)

    def test_local_bye_then_200(self):
        cid, p = self.rig.connected_call()
        self.rig.manager.hangup(cid)
        bye = self.rig.sent(0, "BYE")[0]
        self.assertEqual(bye.uri, "sip:peer@10.0.0.1:5060")
        self.assertEqual(bye.cseq[0], 2)
        self.assertEqual(self.sess(cid).state, S.TERMINATING)
        p.reply_to(bye, 200)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.state, ev.end_reason), (S.ENDED, EndReason.LOCAL_HANGUP))
        h = self.rig.history_entries()[0]
        self.assertEqual((h.direction, h.end_reason, h.account_id), ("out", "LOCAL_HANGUP", "acc-a"))

    def test_bye_without_answer_times_out_as_local_hangup(self):
        cid, p = self.rig.connected_call()
        self.rig.manager.hangup(cid)
        self.rig.tick(34)
        self.assertEqual(self.rig.last_state(cid).end_reason, EndReason.LOCAL_HANGUP)

    def test_crossed_bye(self):
        cid, p = self.rig.connected_call()
        self.rig.manager.hangup(cid)
        p.bye()
        self.assertEqual(self.rig.sent(0)[-1].status, 200)
        self.assertEqual(self.rig.last_state(cid).state, S.ENDED)

    def test_bye_401_resent_with_auth(self):
        cid, p = self.rig.connected_call()
        self.rig.manager.hangup(cid)
        p.reply_to(self.rig.sent(0, "BYE")[0], 401, extra=[("WWW-Authenticate", 'Digest realm="r", nonce="n", qop="auth"')])
        byes = self.rig.sent(0, "BYE")
        self.assertEqual(len(byes), 2)
        self.assertIsNotNone(byes[1].get("Authorization"))

    def test_hangup_in_answering_sends_bye(self):
        cid, p = self.rig.incoming(0)
        self.rig.manager.answer(cid)
        self.rig.manager.hangup(cid)
        self.assertEqual(len(self.rig.sent(0, "BYE")), 1)
        self.assertEqual(self.sess(cid).state, S.TERMINATING)
        n = len([m for m in self.rig.sent(0) if m.is_response and m.status == 200])
        self.rig.tick(5)
        self.assertEqual(len([m for m in self.rig.sent(0) if m.is_response and m.status == 200]), n)  # 200 não retransmite mais

    def test_options_in_dialog_and_unknown_methods(self):
        cid, p = self.rig.connected_call()
        p.request("OPTIONS")
        self.assertEqual(self.rig.sent(0)[-1].status, 200)
        p.request("INFO")
        self.assertEqual(self.rig.sent(0)[-1].status, 200)
        p.request("UPDATE")
        self.assertEqual(self.rig.sent(0)[-1].status, 405)
        self.assertEqual(self.sess(cid).state, S.CONNECTED)

    def test_unknown_dialog_gets_481(self):
        cid, p = self.rig.connected_call()
        p.sip_call_id = "inexistente@x"
        p.request("BYE")
        self.assertEqual(self.rig.sent(0)[-1].status, 481)
        self.assertEqual(self.sess(cid).state, S.CONNECTED)

    def test_wrong_to_tag_gets_481(self):
        cid, p = self.rig.connected_call()
        p.remote_hdr = p.remote_hdr.split(";tag=")[0] + ";tag=bogus"
        p.request("BYE")
        self.assertEqual(self.rig.sent(0)[-1].status, 481)
        self.assertEqual(self.sess(cid).state, S.CONNECTED)

    def test_options_out_of_dialog_gets_200(self):
        cid, p = self.rig.connected_call()
        p.sip_call_id = "outro@x"
        p.local_hdr = "<sip:p@x>;tag=1"
        p.remote_hdr = "<sip:1001@x>"
        p.request("OPTIONS")
        self.assertEqual(self.rig.sent(0)[-1].status, 200)

    def test_cancel_unknown_gets_481(self):
        cid, p = self.rig.incoming(0)
        p.sip_call_id = "naoexiste@x"
        p.inv.set("Call-ID", "naoexiste@x")
        p.cancel()
        self.assertEqual(self.rig.sent(0)[-1].status, 481)

    def test_dtmf_forwarded_to_media(self):
        cid, p = self.rig.connected_call()
        self.assertTrue(self.sess(cid).send_dtmf("5"))
        self.assertEqual(self.sess(cid).media.dtmf_sent, ["5"])

    def test_dtmf_without_telephone_event_warns_once(self):
        cid = self.rig.call("100", 0)
        p = self.rig.peer_of(cid)
        p.ringing()
        p.answer(dtmf=None)
        self.assertFalse(self.sess(cid).dtmf_supported)
        self.assertFalse(self.sess(cid).send_dtmf("1"))
        self.assertFalse(self.sess(cid).send_dtmf("2"))
        self.assertEqual(len([m for m in self.rig.audio_failures() if "telephone-event" in m]), 1)

    def test_dtmf_not_connected_returns_false(self):
        cid = self.rig.call("100", 0)
        self.assertFalse(self.sess(cid).send_dtmf("1"))

    def test_events_carry_account_and_sip_call_id(self):
        cid, p = self.rig.connected_call(account=1)
        ev = self.rig.last_state(cid)
        self.assertEqual((ev.account_id, ev.account_label, ev.sip_call_id), ("acc-b", "Conta B", p.sip_call_id))
        self.assertEqual(ev.remote_number, "100")
        self.assertEqual(ev.direction, Direction.OUT)

    def test_mute_flag_in_events(self):
        cid, p = self.rig.connected_call()
        self.rig.manager.set_mute(cid, True)
        self.assertTrue(self.rig.last_state(cid).muted)
        self.assertTrue(self.sess(cid).media.muted)

    def test_media_receives_levels_getter_from_env(self):
        """O ``MediaStream`` da chamada lê os níveis globais pelo ``CallEnv.get_levels`` (volume e mudo globais)."""
        from softphone.core.events import AudioLevels
        from tests.core_rig import FakeMedia

        seen = []

        def factory(*a, **kw):
            seen.append(kw.get("levels"))
            return FakeMedia(*a, **kw)

        current = [AudioLevels(output_volume=40, input_muted=True)]
        self.rig.env.media_factory = factory
        self.rig.env.get_levels = lambda: current[0]
        cid, _p = self.rig.connected_call()
        self.assertEqual(len(seen), 1)
        self.assertIsNotNone(seen[0])
        self.assertEqual(seen[0](), AudioLevels(output_volume=40, input_muted=True))
        current[0] = AudioLevels()
        self.assertEqual(seen[0](), AudioLevels(), "o getter reflete mudanças a meio da chamada")
        self.assertFalse(self.sess(cid).muted, "mudo global não liga o Mudo por chamada")

    def test_env_default_levels_are_unity_and_unmuted(self):
        from softphone.core.events import AudioLevels

        self.assertEqual(self.rig.env.get_levels(), AudioLevels(100, 100, False, False))

    def test_dialog_removed_from_runtime_on_end(self):
        cid, p = self.rig.connected_call()
        self.assertEqual(self.rig.rt(0).active_calls, 1)
        p.bye()
        self.assertEqual(self.rig.rt(0).active_calls, 0)
        self.assertEqual(self.rig.rt(0).dialogs, {})


if __name__ == "__main__":
    unittest.main()
