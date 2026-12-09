"""RegistrationManager (um por conta) com FakeClock e FakeTransport (spec v2, §4.4, §8.1, §11.3)."""

from __future__ import annotations

import random
import unittest

from softphone.core.registrar import RegistrationManager
from softphone.core.scheduler import Scheduler, SipTimers
from softphone.core.transactions import build_response
from softphone.core.transport import FakeTransport
from softphone.domain.digest import parse_auth_params
from softphone.domain.enums import RegState
from softphone.domain.sip_message import SipMessage, parse_message
from tests.helpers import FakeClock, independent_digest, make_account

T = SipTimers(t1=0.5, t2=4.0, t4=5.0)
CHALLENGE = 'Digest realm="asterisk", nonce="nonce-{n}", algorithm=MD5, qop="auth"'


class Rig:
    """Um gerenciador de registro com transporte falso, relógio manual e 'servidor' manual."""

    def __init__(self, username="1001", password="pw", account_id="acc-1", **acc_kw):
        self.clock = FakeClock()
        self.sched = Scheduler(self.clock)
        self.tr = FakeTransport(local_ip="10.0.0.9", port=5070)
        self.tr.start(lambda d, a: None)
        self.acc = make_account(username, "pbx.test", id=account_id, **acc_kw)
        self.events = []
        self.mgr = RegistrationManager(self.tr, self.sched, self.acc, self.events.append, T, password=password,
                                       rng=random.Random(1))
        self.tr.start(self.mgr.on_datagram)
        self.n = 0

    @property
    def states(self):
        return [e.state for e in self.events]

    def tick(self, dt):
        self.clock.advance(dt)
        self.sched.run_due()

    def reqs(self) -> list[SipMessage]:
        return [parse_message(d) for d, _ in self.tr.sent]

    def last(self) -> SipMessage:
        return self.reqs()[-1]

    def reply(self, req: SipMessage, status: int, extra=(), tag="srvtag"):
        r = build_response(req, status, to_tag=tag, extra=list(extra))
        self.tr.inject(r.serialize(), ("127.0.0.1", 5060))
        return r

    def challenge(self, req=None, status=401, stale=False, algorithm="MD5"):
        self.n += 1
        h = "WWW-Authenticate" if status == 401 else "Proxy-Authenticate"
        val = CHALLENGE.format(n=self.n).replace("MD5", algorithm) + (", stale=true" if stale else "")
        return self.reply(req or self.last(), status, [(h, val)])

    def ok(self, req=None, expires=None):
        req = req or self.last()
        ex = req.get("Expires") if expires is None else str(expires)
        return self.reply(req, 200, [("Contact", f"{req.get('Contact').split('>')[0]}>;expires={ex}")])


class RegisterFlowTest(unittest.TestCase):
    def setUp(self):
        self.r = Rig()

    def test_register_request_shape(self):
        self.r.mgr.register()
        req = self.r.last()
        self.assertEqual(self.r.states, [RegState.REGISTERING])
        self.assertEqual((req.method, req.uri), ("REGISTER", "sip:pbx.test"))
        self.assertIn("<sip:1001@pbx.test>", req.get("From"))
        self.assertIn(";tag=", req.get("From"))
        self.assertEqual(req.get("To"), "<sip:1001@pbx.test>")
        self.assertEqual(req.get("Contact"), "<sip:1001@10.0.0.9:5070;transport=udp>;expires=300")
        self.assertEqual(req.get("Expires"), "300")
        self.assertIn(";rport;branch=z9hG4bK", req.get("Via"))
        self.assertEqual(self.r.tr.sent[0][1], ("127.0.0.1", 5060))

    def test_display_name_in_from(self):
        r = Rig(display_name="Ana Silva")
        r.mgr.register()
        self.assertTrue(r.last().get("From").startswith('"Ana Silva" <sip:1001@pbx.test>'))

    def test_digest_flow(self):
        r = self.r
        r.mgr.register()
        first = r.last()
        r.challenge()
        second = r.last()
        self.assertIsNot(first, second)
        self.assertEqual(second.call_id, first.call_id)
        self.assertEqual(second.cseq[0], first.cseq[0] + 1)
        self.assertNotEqual(second.branch, first.branch)
        auth = parse_auth_params(second.get("Authorization"))
        self.assertEqual(auth["username"], "1001")
        self.assertEqual(auth["realm"], "asterisk")
        self.assertEqual(auth["uri"], "sip:pbx.test")
        self.assertEqual(auth["response"], independent_digest("1001", "asterisk", "pw", "REGISTER", "sip:pbx.test", "nonce-1",
                                                              auth["nc"], auth["cnonce"], "auth"))
        self.assertEqual(r.states, [RegState.REGISTERING])  # 401 não gera evento novo
        r.ok()
        self.assertEqual(r.states, [RegState.REGISTERING, RegState.REGISTERED])
        self.assertEqual(r.events[-1].account_id, "acc-1")
        self.assertEqual(r.events[-1].code, 200)
        self.assertEqual(r.mgr.state, RegState.REGISTERED)

    def test_auth_user_used_for_digest(self):
        r = Rig(auth_user="authid")
        r.mgr.register()
        r.challenge()
        self.assertEqual(parse_auth_params(r.last().get("Authorization"))["username"], "authid")

    def test_proxy_authenticate_407(self):
        r = self.r
        r.mgr.register()
        r.challenge(status=407)
        self.assertIsNotNone(r.last().get("Proxy-Authorization"))
        self.assertIsNone(r.last().get("Authorization"))
        r.ok()
        self.assertEqual(r.mgr.state, RegState.REGISTERED)

    def test_second_401_not_stale_fails_without_loop(self):
        r = self.r
        r.mgr.register()
        r.challenge()
        r.challenge()
        self.assertEqual(r.mgr.state, RegState.FAILED)
        self.assertEqual(r.events[-1].reason, "credenciais inválidas")
        self.assertEqual(r.events[-1].code, 401)
        self.assertEqual(len(r.reqs()), 2)  # nenhum reenvio extra
        r.tick(1)
        self.assertEqual(len(r.reqs()), 2)

    def test_stale_nonce_retries(self):
        r = self.r
        r.mgr.register()
        r.challenge()
        r.challenge(stale=True)
        self.assertEqual(r.mgr.state, RegState.REGISTERING)
        self.assertEqual(len(r.reqs()), 3)
        a = parse_auth_params(r.last().get("Authorization"))
        self.assertEqual(a["nonce"], "nonce-2")
        r.ok()
        self.assertEqual(r.mgr.state, RegState.REGISTERED)

    def test_unsupported_algorithm(self):
        r = self.r
        r.mgr.register()
        r.challenge(algorithm="SHA-256")
        self.assertEqual(r.mgr.state, RegState.FAILED)
        self.assertEqual(r.events[-1].reason, "algoritmo SHA-256 não suportado")
        self.assertEqual(len(r.reqs()), 1)

    def test_challenge_without_header(self):
        r = self.r
        r.mgr.register()
        r.reply(r.last(), 401)
        self.assertEqual(r.mgr.state, RegState.FAILED)

    def test_missing_password(self):
        r = Rig(password=None)
        r.mgr.register()
        r.challenge()
        self.assertEqual(r.mgr.state, RegState.FAILED)
        self.assertIn("senha", r.events[-1].reason)

    def test_without_auth_server_registers_directly(self):
        r = self.r
        r.mgr.register()
        r.ok()
        self.assertEqual(r.mgr.state, RegState.REGISTERED)
        self.assertEqual(len(r.reqs()), 1)

    def test_4xx_fails_with_code(self):
        r = self.r
        r.mgr.register()
        r.reply(r.last(), 403)
        self.assertEqual((r.mgr.state, r.events[-1].code), (RegState.FAILED, 403))
        self.assertIn("403", r.events[-1].reason)

    def test_register_while_registering_is_noop(self):
        r = self.r
        r.mgr.register()
        r.mgr.register()
        self.assertEqual(len(r.reqs()), 1)

    def test_closed_manager_ignores_register(self):
        r = self.r
        r.mgr.close()
        r.mgr.register()
        self.assertEqual(r.reqs(), [])


class Min423Test(unittest.TestCase):
    def test_423_uses_min_expires(self):
        r = Rig()
        r.mgr.register()
        r.reply(r.last(), 423, [("Min-Expires", "600")])
        req = r.last()
        self.assertEqual(req.get("Expires"), "600")
        self.assertIn("expires=600", req.get("Contact"))
        r.ok()
        self.assertEqual(r.mgr.state, RegState.REGISTERED)

    def test_423_without_min_expires_fails(self):
        r = Rig()
        r.mgr.register()
        r.reply(r.last(), 423)
        self.assertEqual(r.mgr.state, RegState.FAILED)

    def test_423_loop_is_bounded(self):
        r = Rig()
        r.mgr.register()
        for _ in range(10):
            if r.mgr.state is RegState.FAILED:
                break
            r.reply(r.last(), 423, [("Min-Expires", "900")])
        self.assertEqual(r.mgr.state, RegState.FAILED)
        self.assertLessEqual(len(r.reqs()), 5)


class RefreshAndBackoffTest(unittest.TestCase):
    def test_refresh_at_80_percent_of_granted(self):
        r = Rig(register_expires=300)
        r.mgr.register()
        r.ok(expires=100)  # servidor concede 100 s
        n = len(r.reqs())
        r.tick(79)
        self.assertEqual(len(r.reqs()), n)
        r.tick(2)
        self.assertEqual(len(r.reqs()), n + 1)
        self.assertEqual(r.states[-1], RegState.REGISTERING)  # REGISTERED -> REGISTERING
        r.ok(expires=100)
        self.assertEqual(r.mgr.state, RegState.REGISTERED)

    def test_refresh_uses_default_expires_when_server_silent_about_it(self):
        r = Rig(register_expires=60)
        r.mgr.register()
        r.reply(r.last(), 200)  # sem Contact/Expires
        n = len(r.reqs())
        r.tick(47)
        self.assertEqual(len(r.reqs()), n)
        r.tick(2)
        self.assertEqual(len(r.reqs()), n + 1)

    def test_timeout_fails_after_64_t1_with_retransmissions(self):
        r = Rig()
        r.mgr.register()
        for _ in range(140):
            r.tick(0.25)
            if r.mgr.state is RegState.FAILED:
                break
        self.assertEqual(r.mgr.state, RegState.FAILED)
        self.assertGreaterEqual(r.clock() - 1000.0, 32.0)
        self.assertEqual(r.events[-1].reason, "Sem resposta do servidor")
        copies = [q for q in r.reqs() if q.branch == r.reqs()[0].branch]
        self.assertGreaterEqual(len(copies), 5)

    def test_backoff_5_10_20(self):
        r = Rig()
        r.mgr.register()
        r.reply(r.last(), 500)  # falha 1
        n = len(r.reqs())
        r.tick(4.9)
        self.assertEqual(len(r.reqs()), n)
        r.tick(0.2)
        self.assertEqual(len(r.reqs()), n + 1)  # retry em 5 s
        self.assertEqual(r.mgr.state, RegState.REGISTERING)
        r.reply(r.last(), 500)  # falha 2 -> 10 s
        n = len(r.reqs())
        r.tick(9.9)
        self.assertEqual(len(r.reqs()), n)
        r.tick(0.2)
        self.assertEqual(len(r.reqs()), n + 1)
        r.reply(r.last(), 500)  # falha 3 -> 20 s
        n = len(r.reqs())
        r.tick(19.9)
        self.assertEqual(len(r.reqs()), n)
        r.tick(0.2)
        self.assertEqual(len(r.reqs()), n + 1)

    def test_success_resets_backoff(self):
        r = Rig()
        r.mgr.register()
        r.reply(r.last(), 500)
        r.tick(5.1)
        r.ok()
        self.assertEqual(r.mgr.state, RegState.REGISTERED)
        r.mgr.network_down()
        n = len(r.reqs())
        r.tick(5.1)  # backoff voltou ao início (5 s)
        self.assertEqual(len(r.reqs()), n + 1)

    def test_explicit_register_after_failure(self):
        r = Rig()
        r.mgr.register()
        r.reply(r.last(), 403)
        n = len(r.reqs())
        r.mgr.register()
        self.assertEqual(len(r.reqs()), n + 1)
        self.assertEqual(r.mgr.state, RegState.REGISTERING)

    def test_dns_failure(self):
        r = Rig()
        r.tr.fail_resolve = True
        r.mgr.register()
        self.assertEqual(r.mgr.state, RegState.FAILED)
        self.assertEqual(r.events[-1].reason, "Não foi possível resolver o servidor")
        self.assertEqual(r.reqs(), [])
        r.tr.fail_resolve = False
        r.tick(5.1)  # retry resolve de novo
        self.assertEqual(len(r.reqs()), 1)

    def test_network_down_fails_registered(self):
        r = Rig()
        r.mgr.register()
        r.ok()
        r.mgr.network_down("sem rede")
        self.assertEqual(r.mgr.state, RegState.FAILED)
        self.assertEqual(r.events[-1].reason, "sem rede")

    def test_refresh_now(self):
        r = Rig()
        r.mgr.register()
        r.ok()
        n = len(r.reqs())
        r.mgr.refresh_now("teste")
        self.assertEqual(len(r.reqs()), n + 1)
        self.assertEqual(r.mgr.state, RegState.REGISTERING)

    def test_send_failure_is_a_registration_failure_eventually(self):
        r = Rig()
        r.tr.fail_send = True
        r.mgr.register()
        for _ in range(140):
            r.tick(0.5)
            if r.mgr.state is RegState.FAILED:
                break
        self.assertEqual(r.mgr.state, RegState.FAILED)


class UnregisterTest(unittest.TestCase):
    def registered(self):
        r = Rig()
        r.mgr.register()
        r.ok()
        return r

    def test_unregister_sends_expires_zero(self):
        r = self.registered()
        done = []
        r.mgr.unregister(lambda: done.append(1))
        req = r.last()
        self.assertEqual(req.get("Expires"), "0")
        self.assertIn("expires=0", req.get("Contact"))
        self.assertEqual(r.mgr.state, RegState.UNREGISTERING)
        r.reply(req, 200)
        self.assertEqual(r.mgr.state, RegState.UNREGISTERED)
        self.assertEqual(done, [1])
        n = len(r.reqs())
        r.tick(1000)
        self.assertEqual(len(r.reqs()), n)  # sem refresh depois de cancelar

    def test_unregister_with_401_then_ok(self):
        r = self.registered()
        r.mgr.unregister()
        r.challenge()
        self.assertEqual(r.last().get("Expires"), "0")
        self.assertIsNotNone(r.last().get("Authorization"))
        r.ok(expires=0)
        self.assertEqual(r.mgr.state, RegState.UNREGISTERED)

    def test_unregister_timeout_counts_as_done(self):
        r = self.registered()
        done = []
        r.mgr.unregister(lambda: done.append(1))
        r.tick(33)
        self.assertEqual(r.mgr.state, RegState.UNREGISTERED)
        self.assertEqual(done, [1])

    def test_unregister_when_already_unregistered_calls_back(self):
        r = Rig()
        done = []
        r.mgr.unregister(lambda: done.append(1))
        self.assertEqual(done, [1])
        self.assertEqual(r.reqs(), [])

    def test_unregister_while_registering_abandons(self):
        r = Rig()
        r.mgr.register()
        r.mgr.unregister()
        self.assertEqual(r.mgr.state, RegState.UNREGISTERED)
        r.tick(100)
        self.assertEqual(len(r.reqs()), 1)

    def test_register_during_unregistering_is_queued(self):
        r = self.registered()
        r.mgr.unregister()
        r.mgr.register()
        n = len(r.reqs())
        r.reply(r.reqs()[-1], 200)
        self.assertEqual(len(r.reqs()), n + 1)
        self.assertEqual(r.mgr.state, RegState.REGISTERING)


class IndependenceTest(unittest.TestCase):
    def test_two_managers_do_not_share_state(self):
        a, b = Rig("1001", account_id="acc-a"), Rig("2002", password="other", account_id="acc-b")
        a.mgr.register()
        b.mgr.register()
        a.reply(a.last(), 403)
        b.challenge()
        b.ok()
        self.assertEqual(a.mgr.state, RegState.FAILED)
        self.assertEqual(b.mgr.state, RegState.REGISTERED)
        self.assertEqual({e.account_id for e in a.events}, {"acc-a"})
        self.assertEqual({e.account_id for e in b.events}, {"acc-b"})
        self.assertNotEqual(a.reqs()[0].call_id, b.reqs()[0].call_id)
        self.assertNotEqual(a.mgr._from_tag, b.mgr._from_tag)
        self.assertIn("1001", a.reqs()[0].get("From"))
        self.assertIn("2002", b.reqs()[0].get("From"))
        a.mgr.unregister()
        self.assertEqual(b.mgr.state, RegState.REGISTERED)

    def test_update_account_changes_credentials(self):
        r = Rig(password="old")
        r.mgr.register()
        r.challenge()
        old = parse_auth_params(r.last().get("Authorization"))["response"]
        r.reply(r.last(), 401, [("WWW-Authenticate", CHALLENGE.format(n=9))])  # 2º 401: falha
        self.assertEqual(r.mgr.state, RegState.FAILED)
        r.mgr.update_account(r.acc, "new")
        r.mgr.register()
        r.challenge()
        newr = parse_auth_params(r.last().get("Authorization"))["response"]
        self.assertNotEqual(old, newr)


if __name__ == "__main__":
    unittest.main()
