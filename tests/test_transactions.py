"""Camada de transações SIP (RFC 3261 §17) com FakeClock e FakeTransport (spec v2, §11.3)."""

from __future__ import annotations

import unittest

from softphone.core.scheduler import Scheduler, SipTimers
from softphone.core.transactions import SipEndpoint, TransactionLayer, build_request, build_response
from softphone.core.transport import FakeTransport, ResolveError, TransportError
from softphone.domain.sip_message import SipMessage, parse_message
from tests.helpers import FakeClock, make_account

SERVER = ("10.0.0.1", 5060)
T = SipTimers(t1=0.5, t2=4.0, t4=5.0)


class Events:
    def __init__(self):
        self.tracer_msgs: list[tuple] = []
        self.tracer_events: list[str] = []

    def message(self, direction, account_id, local, remote, raw):
        self.tracer_msgs.append((direction, account_id, remote, raw))

    def event(self, text, account_id="", call_id=""):
        self.tracer_events.append(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.sched = Scheduler(self.clock)
        self.tr = FakeTransport(local_ip="10.0.0.9", port=5070)
        self.tr.start(lambda d, a: None)
        self.trace = Events()
        self.layer = TransactionLayer(self.tr, self.sched, T, tracer=self.trace, account_id="acc-1")
        self.resps: list[SipMessage] = []
        self.timeouts = 0

    def tick(self, dt: float) -> None:
        self.clock.advance(dt)
        self.sched.run_due()

    def request(self, method="REGISTER", branch="z9hG4bKabc", cseq=1) -> SipMessage:
        return build_request(method, "sip:pbx.test", via=f"SIP/2.0/UDP 10.0.0.9:5070;branch={branch}", from_="<sip:a@pbx>;tag=t1",
                             to="<sip:a@pbx>", call_id="call-1", cseq=cseq, contact="sip:a@10.0.0.9:5070")

    def start(self, req: SipMessage):
        return self.layer.send_request(req, SERVER, self.resps.append, lambda: setattr(self, "timeouts", self.timeouts + 1))

    def deliver(self, msg: SipMessage | bytes | str, addr=SERVER) -> None:
        self.layer.on_datagram(msg.serialize() if isinstance(msg, SipMessage) else msg, addr)

    def sent_methods(self) -> list[str]:
        return [parse_message(d).method or str(parse_message(d).status) for d, _ in self.tr.sent]


class ClientNonInviteTest(Base):
    def test_retransmit_schedule_and_timeout(self):
        self.start(self.request())
        self.assertEqual(len(self.tr.sent), 1)
        times = []
        for _ in range(200):
            before = len(self.tr.sent)
            self.tick(0.25)
            if len(self.tr.sent) > before:
                times.append(round(self.clock() - 1000.0, 2))
            if self.timeouts:
                break
        # 0.5, 1.5 (+1), 3.5 (+2), 7.5 (+4), 11.5 (+4: T2) ...
        self.assertEqual(times[:5], [0.5, 1.5, 3.5, 7.5, 11.5])
        self.assertEqual(self.timeouts, 1)
        self.assertGreaterEqual(round(self.clock() - 1000.0, 2), 32.0)  # Timer F = 64*T1
        self.assertLess(self.clock() - 1000.0, 33.0)
        self.assertEqual(self.layer.client, {})
        self.assertTrue(any("retransmit #1 REGISTER" in e for e in self.trace.tracer_events))
        self.assertTrue(any("timeout REGISTER" in e for e in self.trace.tracer_events))

    def test_retransmissions_are_identical_bytes(self):
        self.start(self.request())
        self.tick(0.5)
        self.assertEqual(self.tr.sent[0][0], self.tr.sent[1][0])

    def test_final_response_stops_retransmission(self):
        req = self.request()
        self.start(req)
        self.deliver(build_response(req, 200))
        self.assertEqual([r.status for r in self.resps], [200])
        n = len(self.tr.sent)
        self.tick(40)
        self.assertEqual(len(self.tr.sent), n)
        self.assertEqual(self.timeouts, 0)
        self.assertEqual(self.layer.client, {})  # Timer K (T4) já venceu

    def test_transaction_lingers_until_timer_k(self):
        req = self.request()
        self.start(req)
        self.deliver(build_response(req, 200))
        self.assertEqual(len(self.layer.client), 1)
        self.tick(4.9)
        self.assertEqual(len(self.layer.client), 1)
        self.tick(0.2)
        self.assertEqual(self.layer.client, {})

    def test_provisional_then_final(self):
        req = self.request()
        self.start(req)
        self.deliver(build_response(req, 100))
        self.deliver(build_response(req, 401))
        self.assertEqual([r.status for r in self.resps], [100, 401])

    def test_duplicate_final_not_delivered_twice(self):
        req = self.request()
        self.start(req)
        r = build_response(req, 200)
        self.deliver(r)
        self.deliver(r)
        self.assertEqual(len(self.resps), 1)

    def test_other_method_with_same_branch_not_matched(self):
        req = self.request()
        self.start(req)
        other = build_response(req, 200)
        other.set("CSeq", "1 BYE")
        strays = []
        self.layer.on_stray_response = lambda r, a: strays.append(r)
        self.deliver(other)
        self.assertEqual(len(strays), 1)
        self.assertEqual(self.resps, [])

    def test_cancel_aborts_without_callbacks(self):
        req = self.request()
        tx = self.start(req)
        tx.cancel()
        self.tick(100)
        self.assertEqual((self.timeouts, len(self.tr.sent)), (0, 1))

    def test_send_failure_reported(self):
        errs = []
        self.layer.on_send_error = errs.append
        self.tr.fail_send = True
        self.start(self.request())
        self.assertEqual(len(errs), 1)
        self.assertIsInstance(errs[0], TransportError)
        self.assertTrue(any("falha de envio" in e for e in self.trace.tracer_events))


class ClientInviteTest(Base):
    def invite(self):
        return self.request("INVITE", "z9hG4bKinv", 7)

    def test_retransmit_doubles_without_cap(self):
        self.start(self.invite())
        times = []
        for _ in range(400):
            before = len(self.tr.sent)
            self.tick(0.5)
            if len(self.tr.sent) > before:
                times.append(self.clock() - 1000.0)
            if self.timeouts:
                break
        self.assertEqual(times[:5], [0.5, 1.5, 3.5, 7.5, 15.5])
        self.assertEqual(self.timeouts, 1)

    def test_provisional_stops_retransmit_and_timer_b(self):
        req = self.invite()
        self.start(req)
        self.deliver(build_response(req, 180))
        n = len(self.tr.sent)
        self.tick(100)
        self.assertEqual(len(self.tr.sent), n)
        self.assertEqual(self.timeouts, 0)

    def test_failure_final_sends_ack_and_reacks_retransmitted_final(self):
        req = self.invite()
        self.start(req)
        r = build_response(req, 486, to_tag="tt")
        self.deliver(r)
        acks = [parse_message(d) for d, _ in self.tr.sent if parse_message(d).method == "ACK"]
        self.assertEqual(len(acks), 1)
        a = acks[0]
        self.assertEqual(a.cseq, (7, "ACK"))
        self.assertEqual(a.branch, "z9hG4bKinv")  # mesmo branch do INVITE (não-2xx)
        self.assertIn("tag=tt", a.get("To"))
        self.deliver(r)  # final retransmitida
        self.assertEqual(self.sent_methods().count("ACK"), 2)
        self.assertEqual(len(self.resps), 1)
        self.tick(33)  # Timer D
        self.assertEqual(self.layer.client, {})

    def test_2xx_no_auto_ack_and_transaction_ends(self):
        req = self.invite()
        self.start(req)
        self.deliver(build_response(req, 200, to_tag="tt"))
        self.assertNotIn("ACK", self.sent_methods())
        self.assertEqual(self.layer.client, {})
        self.assertEqual(self.resps[0].status, 200)

    def test_ack_goes_to_original_address(self):
        req = self.invite()
        self.start(req)
        self.deliver(build_response(req, 603, to_tag="x"), addr=("9.9.9.9", 1))
        self.assertEqual(self.tr.sent[-1][1], SERVER)


class ServerTransactionTest(Base):
    def inbound(self, method="INVITE", branch="z9hG4bKsrv"):
        m = SipMessage(method=method, uri="sip:a@10.0.0.9")
        m.add("Via", f"SIP/2.0/UDP 10.0.0.1:5060;branch={branch}")
        m.add("From", "<sip:b@x>;tag=ft")
        m.add("To", "<sip:a@x>")
        m.add("Call-ID", "in-1")
        m.add("CSeq", f"1 {method}")
        return m

    def capture(self):
        self.got = []
        self.layer.on_request = lambda r, a, st: self.got.append((r, st))

    def test_new_request_creates_transaction_and_dispatches(self):
        self.capture()
        req = self.inbound()
        self.deliver(req)
        self.assertEqual(len(self.got), 1)
        self.assertIsNotNone(self.got[0][1])
        self.assertEqual(len(self.layer.server), 1)

    def test_retransmitted_request_resends_last_response(self):
        self.capture()
        req = self.inbound("OPTIONS", "z9hG4bKopt")
        self.deliver(req)
        st = self.got[0][1]
        st.respond(build_response(req, 200))
        self.tr.take_sent()
        self.deliver(req)
        self.assertEqual(len(self.got), 1)  # não é despachada de novo
        self.assertEqual(len(self.tr.sent), 1)
        self.assertEqual(parse_message(self.tr.sent[0][0]).status, 200)

    def test_retransmitted_invite_before_response_is_swallowed(self):
        self.capture()
        req = self.inbound()
        self.deliver(req)
        self.tr.take_sent()
        self.deliver(req)
        self.assertEqual(len(self.got), 1)
        self.assertEqual(self.tr.sent, [])

    def test_invite_failure_final_retransmitted_until_ack(self):
        self.capture()
        req = self.inbound()
        self.deliver(req)
        st = self.got[0][1]
        st.respond(build_response(req, 486, to_tag="t"))
        self.assertEqual(len(self.tr.sent), 1)
        self.tick(0.5)
        self.tick(1.0)
        self.assertEqual(len(self.tr.sent), 3)  # T1 depois 2*T1
        ack = SipMessage(method="ACK", uri="sip:a@10.0.0.9", headers=list(req.headers))
        ack.set("CSeq", "1 ACK")
        self.deliver(ack)
        self.assertEqual(st.state, "confirmed")
        n = len(self.tr.sent)
        self.tick(10)
        self.assertEqual(len(self.tr.sent), n)
        self.assertEqual(self.layer.server, {})  # Timer I

    def test_invite_final_without_ack_times_out(self):
        self.capture()
        req = self.inbound()
        self.deliver(req)
        self.got[0][1].respond(build_response(req, 486, to_tag="t"))
        self.tick(64 * 0.5 + 0.1)
        self.assertEqual(self.layer.server, {})

    def test_2xx_is_not_retransmitted_by_transaction(self):
        self.capture()
        req = self.inbound()
        self.deliver(req)
        self.got[0][1].respond(build_response(req, 200, to_tag="t"))
        n = len(self.tr.sent)
        self.tick(10)
        self.assertEqual(len(self.tr.sent), n)  # a sessão cuida do 200
        self.assertEqual(self.got[0][1].state, "accepted")

    def test_ack_without_transaction_goes_to_on_request_with_none(self):
        self.capture()
        ack = self.inbound("ACK", "z9hG4bKdiff")
        self.deliver(ack)
        self.assertEqual(self.got[0][0].method, "ACK")
        self.assertIsNone(self.got[0][1])

    def test_non_invite_cleanup_timer_j(self):
        self.capture()
        req = self.inbound("BYE", "z9hG4bKbye")
        self.deliver(req)
        self.got[0][1].respond(build_response(req, 200))
        self.tick(33)
        self.assertEqual(self.layer.server, {})

    def test_provisional_does_not_complete(self):
        self.capture()
        req = self.inbound()
        self.deliver(req)
        st = self.got[0][1]
        st.respond(build_response(req, 180, to_tag="t"))
        self.assertEqual(st.state, "proceeding")
        self.tick(100)
        self.assertEqual(len(self.tr.sent), 1)

    def test_same_branch_different_method_are_distinct(self):
        self.capture()
        self.deliver(self.inbound("OPTIONS", "z9hG4bKsame"))
        self.deliver(self.inbound("BYE", "z9hG4bKsame"))
        self.assertEqual(len(self.got), 2)


class LayerMiscTest(Base):
    def test_garbage_is_discarded_silently(self):
        self.layer.on_request = lambda *a: self.fail("não deveria despachar")
        for junk in (b"", b"\r\n\r\n", b"\x00\x01garbage", b"HELLO WORLD\r\n\r\n"):
            self.deliver(junk)
        self.assertTrue(any("descartado" in e for e in self.trace.tracer_events))

    def test_tracer_sees_send_and_recv_with_account(self):
        req = self.request()
        self.start(req)
        self.deliver(build_response(req, 200))
        dirs = [m[0] for m in self.trace.tracer_msgs]
        self.assertEqual(dirs, ["SEND", "RECV"])
        self.assertEqual({m[1] for m in self.trace.tracer_msgs}, {"acc-1"})

    def test_tracer_failure_never_breaks_sending(self):
        class Boom:
            def message(self, *a):
                raise RuntimeError("x")

            def event(self, *a, **k):
                pass

        layer = TransactionLayer(self.tr, self.sched, T, tracer=Boom())
        with self.assertLogs("softphone.transactions", "ERROR"):
            self.assertTrue(layer.send_raw(b"x", SERVER))

    def test_close_terminates_all(self):
        self.start(self.request())
        self.layer.close()
        self.assertEqual(self.layer.client, {})
        self.tick(100)
        self.assertEqual(self.timeouts, 0)


class BuildersTest(unittest.TestCase):
    def test_build_request(self):
        m = build_request("INVITE", "sip:b@x", via="SIP/2.0/UDP h;branch=b", from_="<sip:a@x>;tag=1", to="<sip:b@x>",
                          call_id="c", cseq=5, contact="sip:a@h:5060", routes=["<sip:r1>", "<sip:r2>"], user_agent="UA",
                          extra=[("Allow", "INVITE")], body=b"v=0\r\n")
        self.assertEqual(m.get("CSeq"), "5 INVITE")
        self.assertEqual(m.get("Contact"), "<sip:a@h:5060>")
        self.assertEqual(m.get_all("Route"), ["<sip:r1>", "<sip:r2>"])
        self.assertEqual(m.get("Content-Type"), "application/sdp")
        self.assertEqual(m.get("Max-Forwards"), "70")
        again = parse_message(m.serialize())
        self.assertEqual(again.body, b"v=0\r\n")

    def test_build_request_without_body_has_no_content_type(self):
        m = build_request("BYE", "sip:b", via="v", from_="f", to="t", call_id="c", cseq=1)
        self.assertIsNone(m.get("Content-Type"))

    def test_build_response_copies_dialog_headers_and_adds_tag(self):
        req = build_request("INVITE", "sip:b@x", via="SIP/2.0/UDP h;branch=b", from_="<sip:a@x>;tag=1", to="<sip:b@x>", call_id="c", cseq=5)
        req.add("Via", "SIP/2.0/UDP proxy;branch=p")
        req.add("Record-Route", "<sip:rr;lr>")
        r = build_response(req, 180, to_tag="tt", contact="sip:b@h", record_route=True, user_agent="UA")
        self.assertEqual(r.get_all("Via"), req.get_all("Via"))
        self.assertEqual(r.get("To"), "<sip:b@x>;tag=tt")
        self.assertEqual(r.get("CSeq"), "5 INVITE")
        self.assertEqual(r.get("Record-Route"), "<sip:rr;lr>")
        self.assertEqual(r.get("Server"), "UA")
        self.assertEqual(r.reason, "Ringing")

    def test_to_tag_not_duplicated(self):
        req = build_request("BYE", "sip:b", via="v", from_="f", to="<sip:b>;tag=existing", call_id="c", cseq=1)
        self.assertEqual(build_response(req, 200, to_tag="new").get("To"), "<sip:b>;tag=existing")

    def test_record_route_only_on_request(self):
        req = build_request("INVITE", "sip:b", via="v", from_="f", to="t", call_id="c", cseq=1)
        req.add("Record-Route", "<sip:rr>")
        self.assertIsNone(build_response(req, 200).get("Record-Route"))


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.tr = FakeTransport(local_ip="192.168.1.10", port=41234, hosts={"pbx.example": "203.0.113.5"})

    def test_identity(self):
        a = make_account("1001", "pbx.example", server="")
        a.id = "acc-x"
        ep = SipEndpoint(self.tr, a)
        self.assertEqual(ep.aor, "sip:1001@pbx.example")
        self.assertEqual(ep.registrar_uri, "sip:pbx.example")
        self.assertEqual(ep.contact_uri, "sip:1001@192.168.1.10:41234;transport=udp")
        self.assertEqual(ep.auth_user, "1001")
        self.assertEqual(ep.server_host, "pbx.example")

    def test_auth_user_and_server_override(self):
        a = make_account("1001", "dom", server="gw.example", auth_user="authid", port=5070)
        ep = SipEndpoint(self.tr, a)
        self.assertEqual(ep.auth_user, "authid")
        self.assertEqual(ep.server_host, "gw.example")
        self.assertEqual(ep.domain, "dom")
        self.assertEqual(ep.resolve(), ("127.0.0.1", 5070))
        self.assertEqual(ep.server_addr, ("127.0.0.1", 5070))

    def test_resolve_and_via(self):
        ep = SipEndpoint(self.tr, make_account("1", "pbx.example", server="pbx.example"))
        self.assertEqual(ep.resolve(), ("203.0.113.5", 5060))
        v = ep.via("z9hG4bKfixed")
        self.assertEqual(v, "SIP/2.0/UDP 192.168.1.10:41234;rport;branch=z9hG4bKfixed")
        self.assertTrue(ep.via().split("branch=")[1].startswith("z9hG4bK"))

    def test_resolve_failure(self):
        self.tr.fail_resolve = True
        ep = SipEndpoint(self.tr, make_account("1", "x", server="x"))
        with self.assertRaises(ResolveError):
            ep.resolve()
        self.assertIsNone(ep.server_addr)

    def test_resolve_uri_host_falls_back_to_server(self):
        ep = SipEndpoint(self.tr, make_account("1", "pbx.example", server="pbx.example"))
        ep.resolve()
        self.tr.fail_resolve = True
        self.assertEqual(ep.resolve_uri_host("other", 5080), ("203.0.113.5", 5060))


class SchedulerTest(unittest.TestCase):
    def test_order_cancel_and_timeout(self):
        c = FakeClock()
        s = Scheduler(c)
        ran = []
        s.call_later(2, lambda: ran.append("b"))
        t = s.call_later(1, lambda: ran.append("a"))
        s.call_later(3, lambda: ran.append("c"))
        self.assertEqual(s.timeout(), 1)
        t.cancel()
        self.assertEqual(s.timeout(), 2)
        c.advance(2.5)
        self.assertEqual(s.run_due(), 1)
        self.assertEqual(ran, ["b"])
        self.assertEqual(s.pending(), 1)
        c.advance(10)
        s.run_due()
        self.assertEqual(ran, ["b", "c"])
        self.assertIsNone(s.timeout())
        self.assertEqual(s.timeout(default=5), 5)

    def test_failing_timer_does_not_stop_others(self):
        c = FakeClock()
        s = Scheduler(c)
        ran = []
        s.call_later(0, lambda: 1 / 0)
        s.call_later(0, lambda: ran.append(1))
        with self.assertLogs("softphone.scheduler", "ERROR"):
            s.run_due()
        self.assertEqual(ran, [1])

    def test_timer_scheduled_by_timer_runs_same_pass_if_due(self):
        c = FakeClock()
        s = Scheduler(c)
        ran = []
        s.call_later(1, lambda: (ran.append("a"), s.call_later(0, lambda: ran.append("b"))))
        c.advance(1)
        s.run_due()
        self.assertEqual(ran, ["a", "b"])


if __name__ == "__main__":
    unittest.main()
