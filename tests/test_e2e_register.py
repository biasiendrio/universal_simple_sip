"""E2E: registro, digest, múltiplas contas, falhas (spec v2, §11.2). Serviço real + FakeSipServer UDP."""

from __future__ import annotations

import time
import unittest

from softphone.config.models import Account
from softphone.domain.enums import RegState
from tests.e2e_base import E2ECase
from tests.helpers import free_udp_port, make_account, wait_until


class RegisterTest(E2ECase):
    def test_e01_register_with_digest_and_status(self):
        srv, aid = self.one_account()
        st = self.svc.get_account_statuses()[0]
        self.assertEqual((st.account_id, st.state, st.has_password), (aid, RegState.REGISTERED, True))
        self.assertGreaterEqual(srv.digest_ok, 1)
        self.assertEqual(srv.digest_mismatch, [], "digest do cliente difere do cálculo independente")
        self.assertTrue(srv.auth_headers and all(h.lower().startswith("digest") for h in srv.auth_headers))
        self.assertEqual(srv.digest_bad, 0)

    def test_registration_contact_points_at_client_socket(self):
        srv, aid = self.one_account()
        addr, exp = srv.wait_registered("1001")
        self.assertEqual(addr[0], "127.0.0.1")
        self.assertGreater(addr[1], 0)
        self.assertGreater(exp, 0)

    def test_wrong_password_fails_with_403_or_401_and_no_loop(self):
        srv = self.server()
        self.start_service()
        aid = self.add_account(srv, password="errada", wait=False)
        ev = self.wait_reg(aid, RegState.FAILED)
        self.assertIn(ev.code, (401, 403))
        n = len(srv.requests("REGISTER"))
        time.sleep(0.4)
        self.assertLessEqual(len(srv.requests("REGISTER")) - n, 1)  # sem laço de reenvio com a mesma senha

    def test_fix_password_re_registers(self):
        srv = self.server()
        self.start_service()
        aid = self.add_account(srv, password="errada", wait=False)
        self.wait_reg(aid, RegState.FAILED)
        acc = self.svc.get_account(aid)
        acc.password = "pw"
        self.svc.set_account(acc)
        wait_until(lambda: srv.registrations.get("1001"))
        wait_until(lambda: self.svc.get_account_statuses()[0].state is RegState.REGISTERED)

    def test_two_accounts_two_servers_distinct_sockets(self):
        a, b, ida, idb = self.two_accounts()
        pa, pb = self.client_addr(a, "1001")[1], self.client_addr(b, "1002")[1]
        self.assertNotEqual(pa, pb)
        self.assertEqual({s.account_id: s.state for s in self.svc.get_account_statuses()}, {ida: RegState.REGISTERED, idb: RegState.REGISTERED})

    def test_unregister_sends_expires_zero(self):
        srv, aid = self.one_account()
        self.svc.unregister(aid)
        self.wait_reg(aid, RegState.UNREGISTERED)
        self.assertTrue(any((m.get("Expires") == "0") or ("expires=0" in (m.get("Contact") or "")) for m in srv.requests("REGISTER")))
        wait_until(lambda: "1001" not in srv.registrations)

    def test_register_again_after_unregister(self):
        srv, aid = self.one_account()
        self.svc.unregister(aid)
        self.wait_reg(aid, RegState.UNREGISTERED)
        self.svc.register(aid)
        wait_until(lambda: self.svc.get_account_statuses()[0].state is RegState.REGISTERED)

    def test_disabled_account_never_contacts_server(self):
        srv = self.server()
        self.start_service()
        acc = make_account("1001", "pbx.test", server="127.0.0.1", port=srv.addr[1], enabled=False)
        self.svc.set_account(acc)
        time.sleep(0.3)
        self.assertEqual(srv.requests("REGISTER"), [])
        self.assertEqual(self.svc.get_account_statuses()[0].state, RegState.UNREGISTERED)

    def test_enable_account_registers(self):
        srv = self.server()
        self.start_service()
        acc = make_account("1001", "pbx.test", server="127.0.0.1", port=srv.addr[1], enabled=False)
        aid = self.svc.set_account(acc)
        acc2 = self.svc.get_account(aid)
        acc2.enabled = True
        acc2.password = "pw"
        self.svc.set_account(acc2)
        self.wait_reg(aid, RegState.REGISTERED)

    def test_server_without_auth(self):
        srv = self.server(require_auth=False)
        self.start_service()
        aid = self.add_account(srv)
        self.assertEqual(srv.digest_ok, 0)

    def test_proxy_authenticate_407(self):
        srv = self.server(proxy_auth=True)
        self.start_service()
        self.add_account(srv)
        self.assertGreaterEqual(srv.digest_ok, 1)
        self.assertTrue(any(m.get("Proxy-Authorization") for m in srv.requests("REGISTER")))

    def test_unreachable_server_fails_after_timer_f(self):
        self.start_service()
        port = free_udp_port()  # ninguém escutando
        acc = make_account("1001", "pbx.test", server="127.0.0.1", port=port)
        aid = self.svc.set_account(acc)
        ev = self.wait_reg(aid, RegState.FAILED, timeout=5)
        self.assertTrue(ev.reason)

    def test_unresolvable_server_fails_without_crash(self):
        self.start_service()
        acc = make_account("1001", "pbx.test", server="host-que-nao-existe.invalid", port=free_udp_port())
        aid = self.svc.set_account(acc)
        ev = self.wait_reg(aid, RegState.FAILED, timeout=5)
        self.assertIn("resolver", ev.reason.lower())

    def test_stop_unregisters_all(self):
        a, b, ida, idb = self.two_accounts()
        self.svc.stop()
        for s in (a, b):
            self.assertTrue(any((m.get("Expires") == "0") or ("expires=0" in (m.get("Contact") or "")) for m in s.requests("REGISTER")), s.name)

    def test_password_not_sent_in_clear(self):
        srv = self.server(users={"1001": "s3nh4-ultra-secreta"})
        self.start_service()
        self.add_account(srv, password="s3nh4-ultra-secreta")
        for m, _ in srv.received_from:
            self.assertNotIn(b"s3nh4-ultra-secreta", m.serialize())
        self.assertEqual(srv.digest_mismatch, [])


if __name__ == "__main__":
    unittest.main()
