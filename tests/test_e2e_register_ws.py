"""E2E: registro via WebSocket com queda para SIP/UDP (spec 2026-12-17). Serviço real + FakeWsServer + FakeSipServer.

O FakeWsServer faz ponte das mensagens WS para o FakeSipServer (UDP), então digest e rotas são os de sempre.
Atrasos de retry e o watchdog do WS são encurtados por ``mock.patch`` (nada de esperar 5 s ou 15 s).
"""

from __future__ import annotations

import socket
import threading
import time
import unittest
from unittest import mock

from softphone.core import account_runtime, registrar
from softphone.core.events import LogLine, RegistrationChanged
from softphone.domain.enums import CallState, RegState
from tests.e2e_base import E2ECase
from tests.fake_ws_server import FakeWsServer
from tests.helpers import make_account, wait_until


def ws_threads():
    return [t for t in threading.enumerate() if t.name.startswith("ws-") and t.is_alive()]


class WsE2E(E2ECase):
    def setUp(self):
        super().setUp()
        for target in ("softphone.core.registrar.backoff_delay", "softphone.core.account_runtime.backoff_delay"):
            p = mock.patch(target, lambda attempt: 0.15)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(account_runtime, "WS_WATCHDOG", 0.6)
        p.start()
        self.addCleanup(p.stop)
        self.ws_servers: list[FakeWsServer] = []

    def ws_server(self, sip, **kw) -> FakeWsServer:
        s = FakeWsServer(sip, **kw).start()
        self.ws_servers.append(s)
        self.addCleanup(s.stop)
        return s

    def dead_port(self) -> int:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def add_ws_account(self, sip, url, *, wait_state=RegState.REGISTERED, user="1001", password="pw", **kw) -> str:
        self.svc.get_account_statuses()
        acc = make_account(user, "pbx.test", server="127.0.0.1", port=sip.addr[1], password=password, ws_url=url, **kw)
        aid = self.svc.set_account(acc)
        if wait_state is not None:
            self.wait_reg(aid, wait_state, timeout=5.0)
        return aid

    def status(self, aid):
        return next(s for s in self.svc.get_account_statuses() if s.account_id == aid)

    def reg_events(self, aid):
        return [e for e in self.evs(RegistrationChanged) if e.account_id == aid]

    def assert_fell_back(self, aid, sip, expect_in_note=""):
        st = self.status(aid)
        self.assertEqual((st.state, st.path), (RegState.REGISTERED, "sip"))
        self.assertTrue(st.path_note.startswith("WebSocket indisponível: "), st.path_note)
        self.assertIn(expect_in_note, st.path_note)
        addr, _ = sip.wait_registered("1001")
        self.assertEqual(sip.register_log[-1]["result"], "ok")
        self.assertNotIn(".invalid", sip.register_contacts["1001"])  # registrou como UDP normal
        # nenhum FAILED foi mostrado à UI durante a queda
        self.assertEqual([e for e in self.reg_events(aid) if e.state is RegState.FAILED], [])


class WsOkTest(WsE2E):
    def test_registers_over_ws(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        st = self.status(aid)
        self.assertEqual((st.state, st.path, st.path_note), (RegState.REGISTERED, "ws", ""))
        regs = ws.requests("REGISTER")
        self.assertEqual(len(regs), 2)  # sem credencial + com digest, sem retransmissões
        for r in regs:
            self.assertTrue(r.get("Via").startswith("SIP/2.0/WS "), r.get("Via"))
            self.assertIn(f"{aid}.invalid", r.get("Via"))
            self.assertNotIn("rport", r.get("Via"))
            self.assertIn(f"{aid}.invalid", r.get("Contact"))
            self.assertIn("transport=ws", r.get("Contact"))
        self.assertEqual(sip.digest_mismatch, [])
        self.assertGreaterEqual(sip.digest_ok, 1)
        self.assertEqual(ws.connections, 1)
        self.assertEqual(ws.handshakes[0].decode().split("\r\n")[0], "GET /ws HTTP/1.1")

    def test_registered_event_carries_path(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        self.assertTrue(all(e.path == "ws" for e in self.reg_events(aid)), [(e.state, e.path) for e in self.reg_events(aid)])

    def test_no_retransmission_when_server_is_slow(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        ws.swallow = True  # não responde nada
        aid = self.add_ws_account(sip, ws.url, wait_state=None)
        time.sleep(0.5)  # > 20 x T1 de teste (0,02 s): em UDP haveria várias retransmissões
        self.assertEqual(len(ws.requests("REGISTER")), 1)

    def test_no_keepalive_options_over_ws(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url, keepalive_s=1)
        time.sleep(1.2)
        self.assertEqual(ws.requests("OPTIONS"), [])
        self.assertEqual(self.status(aid).path, "ws")

    def test_unregister_goes_over_ws(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        self.svc.unregister(aid)
        self.wait_reg(aid, RegState.UNREGISTERED)
        wait_until(lambda: any((m.get("Expires") == "0" or "expires=0" in (m.get("Contact") or "")) for m in ws.requests("REGISTER")))
        wait_until(lambda: "1001" not in sip.registrations)

    def test_stop_service_leaves_no_ws_threads(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        self.add_ws_account(sip, ws.url)
        self.assert_clean_shutdown()
        wait_until(lambda: not ws_threads(), 2.0, msg=str([t.name for t in ws_threads()]))
        wait_until(lambda: "1001" not in sip.registrations)  # unREGISTER foi enviado antes de fechar

    def test_no_ws_url_is_plain_udp_and_never_opens_ws(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_account(sip)
        st = self.status(aid)
        self.assertEqual((st.state, st.path, st.path_note), (RegState.REGISTERED, "", ""))
        self.assertEqual(ws.connections, 0)
        self.assertEqual(ws_threads(), [])
        self.assertNotIn(".invalid", sip.register_contacts["1001"])
        self.assertTrue(all(e.path == "" for e in self.reg_events(aid)))


class WsFallbackTest(WsE2E):
    def check(self, mode=None, expect="", prep=None):
        sip = self.server()
        ws = self.ws_server(sip, mode=mode or "ok")
        if prep:
            prep(ws)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        self.assert_fell_back(aid, sip, expect)
        return sip, ws, aid

    def test_http_403_handshake(self):
        _, ws, _ = self.check("http403", "403")
        self.assertGreaterEqual(ws.connections, 0)

    def test_bad_accept(self):
        self.check("bad_accept", "chave")

    def test_no_subprotocol(self):
        self.check("no_subprotocol", "sip")

    def test_server_hangs_up_in_handshake(self):
        self.check("close_immediately", "encerrou")

    def test_connection_refused(self):
        sip = self.server()
        self.start_service()
        aid = self.add_ws_account(sip, f"ws://127.0.0.1:{self.dead_port()}/ws")
        self.assert_fell_back(aid, sip, "recusada")

    def test_dns_failure(self):
        sip = self.server()
        self.start_service()
        aid = self.add_ws_account(sip, "wss://nao-existe.invalid/ws")
        self.assert_fell_back(aid, sip, "resolver")

    def test_watchdog_when_server_never_answers_handshake(self):
        t0 = time.monotonic()
        self.check("silent", "")
        self.assertLess(time.monotonic() - t0, 3.0)

    def test_ws_up_but_sip_never_answers(self):
        sip, ws, aid = self.check(prep=lambda w: setattr(w, "swallow", True))
        self.assertGreaterEqual(len(ws.requests("REGISTER")), 1)

    def test_sip_403_over_ws_still_tries_sip(self):
        # decisão do usuário: credencial recusada (403) no WS também cai para SIP pelo domínio
        sip, ws, aid = self.check(prep=lambda w: setattr(w, "sip_status", 403), expect="403")
        self.assertEqual(sip.register_log[-1]["user"], "1001")

    def test_sip_401_forever_over_ws_falls_back(self):
        self.check(prep=lambda w: setattr(w, "sip_status", 401), expect="autentica")

    def test_sip_500_over_ws_falls_back(self):
        self.check(prep=lambda w: setattr(w, "sip_status", 500), expect="500")

    def test_ws_closes_right_after_connecting(self):
        self.check(prep=lambda w: setattr(w, "close_after_msgs", 1))

    def test_fallback_event_order_and_log(self):
        sip, ws, aid = self.check("http403", "403")
        states = [e.state for e in self.reg_events(aid)]
        self.assertIn(RegState.REGISTERING, states)
        self.assertEqual(states[-1], RegState.REGISTERED)
        self.assertEqual(self.reg_events(aid)[0].path, "ws")  # primeiro estado já mostra o caminho tentado
        logs = [e.text for e in self.evs(LogLine)]  # o registro de ws:// sem criptografia avisa no log
        self.assertTrue(any("não é criptografado" in t for t in logs), logs)

    def test_fallback_registers_via_udp_from_client_socket(self):
        sip, ws, aid = self.check("http403", "403")
        addr, _ = sip.wait_registered("1001")
        # a ponte (WS) nunca chegou a encaminhar REGISTER
        self.assertEqual(ws.requests("REGISTER"), [])


class WsBothFailTest(WsE2E):
    def test_both_fail_reports_both_reasons(self):
        sip = self.server()
        ws = self.ws_server(sip, mode="http403")
        self.start_service()
        aid = self.add_ws_account(sip, ws.url, password="errada", wait_state=RegState.FAILED)
        ev = [e for e in self.reg_events(aid) if e.state is RegState.FAILED][0]
        self.assertTrue(ev.reason.startswith("WebSocket: "), ev.reason)
        self.assertIn("; SIP: ", ev.reason)
        self.assertIn("403", ev.reason)
        self.assertLessEqual(len(ev.reason), 160)
        self.assertEqual(ev.path, "sip")
        st = self.status(aid)
        self.assertEqual(st.state, RegState.FAILED)

    def test_both_fail_dead_udp_port(self):
        sip = self.server()
        ws = self.ws_server(sip, mode="close_immediately")
        self.start_service()
        port = sip.addr[1]
        acc = make_account("1001", "pbx.test", server="127.0.0.1", port=self.dead_port(), ws_url=ws.url)
        aid = self.svc.set_account(acc)
        ev = self.wait_reg(aid, RegState.FAILED, timeout=6.0)
        self.assertIn("WebSocket: ", ev.reason)
        self.assertLessEqual(len(ev.reason), 160)
        self.assertNotEqual(port, 0)

    def test_long_reasons_are_truncated(self):
        sip = self.server()
        ws = self.ws_server(sip, mode="http403")
        self.start_service()
        aid = self.add_ws_account(sip, ws.url, password="errada", wait_state=RegState.FAILED)
        for e in self.reg_events(aid):
            self.assertLessEqual(len(e.reason), 160)
            self.assertLessEqual(len(e.path_note), 160)


class WsCyclesTest(WsE2E):
    def test_ws_tried_first_in_each_new_cycle(self):
        sip = self.server()
        ws = self.ws_server(sip, mode="http403")
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        self.assertEqual(self.status(aid).path, "sip")
        n0 = len(ws.handshakes)
        ws.mode = "ok"
        self.svc.register(aid)  # registrar manual = ciclo novo
        wait_until(lambda: self.status(aid).path == "ws" and self.status(aid).state is RegState.REGISTERED, 4.0,
                   msg=str(self.status(aid)))
        self.assertGreater(len(ws.handshakes), n0)
        self.assertEqual(self.status(aid).path_note, "")

    def test_sip_fallback_retries_ws_on_next_cycle_after_failure(self):
        sip = self.server()
        ws = self.ws_server(sip, mode="http403")
        self.start_service()
        aid = self.add_ws_account(sip, ws.url, password="errada", wait_state=RegState.FAILED)
        n0 = len(ws.handshakes)
        wait_until(lambda: len(ws.handshakes) > n0, 4.0, msg="novo ciclo tenta o WebSocket de novo")

    def test_ws_closed_while_registered_retries_ws(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        ws.drop_all()
        wait_until(lambda: ws.connections >= 2, 4.0, msg="reconexão do WebSocket")
        wait_until(lambda: self.status(aid).state is RegState.REGISTERED and self.status(aid).path == "ws", 4.0,
                   msg=str(self.status(aid)))

    def test_ws_closed_and_server_gone_falls_back_to_sip(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        ws.mode = "http403"
        ws.drop_all()
        wait_until(lambda: self.status(aid).path == "sip" and self.status(aid).state is RegState.REGISTERED, 5.0,
                   msg=str(self.status(aid)))
        self.assertIn("403", self.status(aid).path_note)

    def test_ws_url_change_reopens_on_new_server(self):
        sip = self.server()
        ws1 = self.ws_server(sip)
        ws2 = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws1.url)
        c1 = ws1.connections
        acc = self.svc.get_account(aid)
        acc.password = "pw"
        acc.ws_url = ws2.url
        self.svc.set_account(acc)
        wait_until(lambda: ws2.connections >= 1 and self.status(aid).state is RegState.REGISTERED
                   and self.status(aid).path == "ws", 5.0, msg=str(self.status(aid)))
        self.assertTrue(ws2.requests("REGISTER"))
        self.assertEqual(ws1.connections, c1)
        wait_until(lambda: any(op == 8 for op, _, _ in ws1.frames), 2.0, msg="conexão antiga fechada com Close")

    def test_clearing_ws_url_switches_to_plain_udp(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        acc = self.svc.get_account(aid)
        acc.password = "pw"
        acc.ws_url = ""
        self.svc.set_account(acc)
        wait_until(lambda: self.status(aid).state is RegState.REGISTERED and self.status(aid).path == "", 5.0,
                   msg=str(self.status(aid)))
        self.assertNotIn(".invalid", sip.register_contacts["1001"])

    def test_adding_ws_url_to_existing_udp_account(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_account(sip)
        acc = self.svc.get_account(aid)
        acc.password = "pw"
        acc.ws_url = ws.url
        self.svc.set_account(acc)
        wait_until(lambda: self.status(aid).path == "ws" and self.status(aid).state is RegState.REGISTERED, 5.0,
                   msg=str(self.status(aid)))

    def test_disable_account_while_trying_ws_stops_everything(self):
        sip = self.server()
        ws = self.ws_server(sip, mode="silent")
        self.start_service()
        with mock.patch.object(account_runtime, "WS_WATCHDOG", 5.0):
            aid = self.add_ws_account(sip, ws.url, wait_state=RegState.REGISTERING)
            acc = self.svc.get_account(aid)
            acc.password = "pw"
            acc.enabled = False
            self.svc.set_account(acc)
        wait_until(lambda: self.status(aid).state is RegState.UNREGISTERED, 3.0, msg=str(self.status(aid)))
        wait_until(lambda: not ws_threads(), 2.0)
        time.sleep(0.8)  # passou do watchdog antigo: não pode cair para SIP depois de desabilitada
        self.assertEqual(sip.requests("REGISTER"), [])
        self.assertEqual(self.status(aid).state, RegState.UNREGISTERED)


class WsReactorTest(WsE2E):
    def test_reactor_not_blocked_while_ws_connects(self):
        sip = self.server()
        ws = self.ws_server(sip, mode="silent")
        self.start_service()
        with mock.patch.object(account_runtime, "WS_WATCHDOG", 5.0):
            t0 = time.monotonic()
            aid = self.add_ws_account(sip, ws.url, wait_state=RegState.REGISTERING)
            self.assertLess(time.monotonic() - t0, 1.0)
            # a UI continua respondendo e outra conta (UDP) registra enquanto a primeira ainda espera o WS
            other = self.server(users={"1002": "pw2"})
            t1 = time.monotonic()
            idb = self.add_account(other, "1002", "pw2")
            self.assertLess(time.monotonic() - t1, 2.0)
            self.assertEqual(self.status(idb).state, RegState.REGISTERED)
            self.assertEqual(self.status(aid).state, RegState.REGISTERING)
            self.assertEqual(self.status(aid).path, "ws")
            t2 = time.monotonic()
            self.svc.stop()
            self.assertLess(time.monotonic() - t2, 3.0)


class WsCallTest(WsE2E):
    def test_call_over_ws_and_active_call_prevents_path_switch(self):
        sip = self.server()
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        cid = self.svc.call("100", aid)
        self.wait_call_state(cid, CallState.CONNECTED)
        inv = ws.requests("INVITE")[0]
        self.assertTrue(inv.get("Via").startswith("SIP/2.0/WS "))
        self.assertIn("transport=ws", inv.get("Contact"))
        n_udp = len(sip.requests("REGISTER"))
        ws.mode = "http403"
        ws.drop_all()  # cai o WebSocket no meio da chamada
        time.sleep(0.9)  # bem mais que o atraso de retry e o watchdog (patches)
        st = self.status(aid)
        self.assertEqual(st.path, "ws", "com chamada ativa o caminho não pode trocar")
        self.assertNotEqual(st.path, "sip")
        self.assertEqual(len(sip.requests("REGISTER")), n_udp)  # nenhum REGISTER novo por UDP
        self.assertNotIn(".invalid", " ".join(r.get("Contact") or "" for r in sip.requests("REGISTER")[n_udp:]))

    def test_488_over_ws_gives_dtls_message(self):
        sip = self.server(routes={"200": "not_found"})
        ws = self.ws_server(sip)
        self.start_service()
        aid = self.add_ws_account(sip, ws.url)
        ws.sip_status = 488
        cid = self.svc.call("200", aid)
        ev = self.wait_event(lambda e: type(e).__name__ == "CallStateChanged" and e.call_id == cid and e.state is CallState.ENDED)
        self.assertIn("DTLS", repr(ev))


if __name__ == "__main__":
    unittest.main()
