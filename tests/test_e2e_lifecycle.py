"""E2E: ciclo de vida do serviço, persistência, contas, trace e higiene (spec v2, §11.2 e §11.3).

Todos os serviços usam ``keyring_module=False`` + home em tempfile (via ``E2ECase``/``ServiceCase.build``).
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time
import unittest
from pathlib import Path

from softphone.config.models import Account, AudioSettings
from softphone.core.api import AccountError
from softphone.core.events import AccountsChanged, CallStateChanged, LogLine
from softphone.domain.enums import CallState, RegState
from tests.e2e_base import E2ECase
from tests.helpers import app_threads, make_account, wait_until

S = CallState


class ShutdownTest(E2ECase):
    def test_e06_stop_with_active_calls_hangs_up_unregisters_and_leaves_nothing(self):
        a, b, ida, idb = self.two_accounts()
        c1 = self.svc.call("100", ida)
        self.wait_call_state(c1, S.CONNECTED)
        c2 = self.svc.call("100", idb)
        self.wait_call_state(c2, S.CONNECTED)
        fc_wait = a.send_invite_to(self.client_addr(a), from_user="3000")
        self.wait_incoming()
        t0 = time.monotonic()
        self.svc.stop()
        self.assertLess(time.monotonic() - t0, 3.0)
        a.wait_for("BYE")
        b.wait_for("BYE")
        fc_wait.wait_status(480)  # entrada pendente é recusada
        for s in (a, b):
            self.assertTrue(any(m.get("Expires") == "0" or "expires=0" in (m.get("Contact") or "") for m in s.requests("REGISTER")))
        wait_until(lambda: not app_threads(), 2, msg=str([t.name for t in app_threads()]))
        self.assertEqual(self.svc.allocator.in_use, [])

    def test_stop_idempotent_and_before_start(self):
        svc = self.build()
        svc.stop()
        svc.stop()
        self.assertEqual(app_threads(), [])

    def test_start_twice_is_harmless(self):
        srv, aid = self.one_account()
        self.svc.start()
        self.assertEqual(len([t for t in threading.enumerate() if t.name == "softphone-reactor"]), 1)

    def test_stop_then_calls_do_not_raise(self):
        srv, aid = self.one_account()
        self.svc.stop()
        self.svc.call("100", aid)
        self.svc.hangup_all()

    def test_stop_with_unreachable_server_respects_timeout(self):
        self.start_service()
        from tests.helpers import free_udp_port

        aid = self.svc.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=free_udp_port()))
        t0 = time.monotonic()
        self.svc.stop()
        self.assertLess(time.monotonic() - t0, 3.5)

    def test_threads_clean_after_many_cycles(self):
        for i in range(3):
            srv = self.server()
            svc = self.build(home=self.home.parent / f"ciclo{i}")
            svc.start()
            svc.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=srv.addr[1]))
            srv.wait_registered()
            svc.stop()
        wait_until(lambda: not app_threads(), 2)


class PersistenceTest(E2ECase):
    def test_accounts_and_password_survive_restart_without_password_in_config(self):
        srv = self.server()
        svc1 = self.start_service()
        aid = self.add_account(srv)
        self.svc.set_default_account(aid)
        wait_until(lambda: json.loads((self.home / "config.json").read_text())["default_account_id"] == aid)
        cfg = (self.home / "config.json").read_text()
        self.assertNotIn('"pw"', cfg)
        self.assertNotIn("password", cfg)
        secrets = json.loads((self.home / "secrets.json").read_text())["secrets"]
        self.assertEqual(secrets, {f"account/{aid}/password": "pw"})
        self.assertEqual(stat.S_IMODE((self.home / "secrets.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        svc1.stop()
        srv.registrations.clear()
        svc2 = self.build()
        self.svc = svc2
        self._collector_stop.clear()
        self._start_collector(svc2.events)
        self.assertEqual([a.id for a in svc2.list_accounts()], [aid])
        self.assertIsNone(svc2.list_accounts()[0].password)
        self.assertEqual(svc2.get_default_account_id(), aid)
        self.assertTrue(svc2.get_account_statuses()[0].has_password)
        svc2.start()
        wait_until(lambda: srv.registrations.get("1001"), 3, msg="re-registro após reinício")
        wait_until(lambda: svc2.get_account_statuses()[0].state is RegState.REGISTERED)

    def test_history_survives_restart(self):
        srv, aid = self.one_account()
        cid = self.svc.call("100", aid)
        self.wait_call_state(cid, S.CONNECTED)
        self.svc.hangup(cid)
        self.wait_call_state(cid, S.ENDED)
        wait_until(lambda: self.svc.history.list())
        self.svc.stop()
        svc2 = self.build()
        h = svc2.history.list()
        self.assertEqual((len(h), h[0].remote_number, h[0].account_id), (1, "100", aid))

    def test_audio_and_app_settings_persist(self):
        self.start_service()
        self.svc.set_audio_settings(AudioSettings(backend="null", input_id="x", output_id="y", ringtone=False))
        s = self.svc.get_app_settings()
        s.max_calls = 6
        s.reject_code = 603
        self.svc.set_app_settings(s)
        wait_until(lambda: json.loads((self.home / "config.json").read_text())["max_calls"] == 6 if (self.home / "config.json").exists() else False)
        self.svc.stop()
        svc2 = self.build()
        r = svc2.get_app_settings()
        self.assertEqual((r.max_calls, r.reject_code, r.audio.backend, r.audio.input_id, r.audio.ringtone), (6, 603, "null", "x", False))

    def test_remove_account_deletes_secret_and_unregisters(self):
        srv, aid = self.one_account()
        self.svc.remove_account(aid)
        wait_until(lambda: not self.svc.list_accounts())
        wait_until(lambda: any(m.get("Expires") == "0" or "expires=0" in (m.get("Contact") or "") for m in srv.requests("REGISTER")))
        wait_until(lambda: json.loads((self.home / "secrets.json").read_text())["secrets"] == {})
        self.assertEqual(self.svc.get_account_statuses(), [])
        self.assertTrue(self.evs(AccountsChanged))
        self.assertEqual(self.svc.get_app_settings().accounts, [])

    def test_remove_default_account_clears_default(self):
        srv, aid = self.one_account()
        self.svc.set_default_account(aid)
        self.svc.remove_account(aid)
        self.assertIsNone(self.svc.get_default_account_id())

    def test_remove_unknown_is_noop(self):
        self.start_service()
        self.svc.remove_account("acc-nao-existe")

    def test_secret_storage_info_is_file_plaintext(self):
        self.start_service()
        i = self.svc.get_secret_storage_info()
        self.assertEqual((i.kind, i.encrypted), ("file", False))
        self.assertTrue(i.location.startswith(str(self.home)))

    def test_config_too_new_prevents_start(self):
        from softphone.config.store import ConfigTooNewError

        self.home.mkdir(parents=True)
        (self.home / "config.json").write_text('{"version": 99}')
        with self.assertRaises(ConfigTooNewError):
            self.build()


class AccountApiTest(E2ECase):
    def setUp(self):
        super().setUp()
        self.srv, self.aid = self.one_account()

    def test_list_accounts_never_exposes_password(self):
        self.assertIsNone(self.svc.list_accounts()[0].password)
        self.assertIsNone(self.svc.get_account(self.aid).password)
        self.assertIsNone(self.svc.get_app_settings().accounts[0].password)

    def test_invalid_account_raises_accounterror_synchronously(self):
        bad = [make_account("", "pbx.test"), make_account("u2", "pbx.test", port=0), make_account("u3", "", server=""),
               make_account("u4", "pbx.test", register_expires=5), make_account("u5", "pbx.test", transport="TCP")]
        for acc in bad:
            with self.subTest(user=acc.username):
                with self.assertRaises(AccountError):
                    self.svc.set_account(acc)
        self.assertEqual(len(self.svc.list_accounts()), 1)

    def test_duplicate_account_rejected(self):
        dup = make_account("1001", "pbx.test", server="127.0.0.1", port=self.srv.addr[1])
        with self.assertRaises(AccountError):
            self.svc.set_account(dup)

    def test_set_default_unknown_raises(self):
        with self.assertRaises(AccountError):
            self.svc.set_default_account("acc-zzz")
        self.svc.set_default_account(None)

    def test_id_generated_and_stable(self):
        self.assertRegex(self.aid, r"^acc-[0-9a-f]{8}$")
        acc = self.svc.get_account(self.aid)
        acc.label = "Novo rótulo"
        self.assertEqual(self.svc.set_account(acc), self.aid)
        self.assertEqual(self.svc.get_account(self.aid).label, "Novo rótulo")

    def test_label_defaults_to_user_at_domain(self):
        acc = Account(username="2002", domain="pbx.test", server="127.0.0.1", port=self.srv.addr[1], enabled=False)
        aid = self.svc.set_account(acc)
        self.assertEqual(self.svc.get_account(aid).label, "2002@pbx.test")

    def test_network_change_blocked_during_call_but_label_allowed(self):
        cid = self.svc.call("100", self.aid)
        self.wait_call_state(cid, S.CONNECTED)
        acc = self.svc.get_account(self.aid)
        acc.label = "Só rótulo"
        self.svc.set_account(acc)
        acc.port = acc.port + 1
        with self.assertRaises(AccountError) as cm:
            self.svc.set_account(acc)
        self.assertIn("Encerre as chamadas", str(cm.exception))
        with self.assertRaises(AccountError):
            self.svc.remove_account(self.aid)
        self.assertEqual(len(self.svc.list_accounts()), 1)

    def test_password_empty_string_clears(self):
        acc = self.svc.get_account(self.aid)
        acc.password = ""
        self.svc.set_account(acc)
        wait_until(lambda: not self.svc.get_account_statuses()[0].has_password)
        wait_until(lambda: json.loads((self.home / "secrets.json").read_text())["secrets"] == {})

    def test_audio_api(self):
        self.assertEqual(self.svc.get_active_audio_backend(), "loopback")
        ins, outs = self.svc.list_audio_devices()
        self.assertIsInstance(ins, list)
        with self.assertRaises(AccountError):
            self.svc.set_audio_settings(AudioSettings(backend="alsa"))

    def test_injected_backend_is_never_replaced(self):
        self.svc.set_audio_settings(AudioSettings(backend="null"))
        wait_until(lambda: json.loads((self.home / "config.json").read_text())["audio"]["backend"] == "null")
        self.assertEqual(self.svc.get_active_audio_backend(), "loopback")


class TraceE2ETest(E2ECase):
    def test_e07_trace_masks_auth_everywhere_and_server_saw_real_response(self):
        srv, aid = self.one_account()
        self.svc.set_sip_trace(True)
        cid = self.svc.call("100", aid)
        self.wait_call_state(cid, S.CONNECTED)
        self.svc.hangup(cid)
        self.wait_call_state(cid, S.ENDED)
        real = [h for h in srv.auth_headers]
        self.assertTrue(real)
        import re

        secrets = set()
        for h in real:
            for key in ("response", "cnonce"):
                m = re.search(rf'{key}="([^"]+)"', h)
                if m:
                    secrets.add(m.group(1))
        self.assertTrue(secrets)
        buf = "\n".join(self.svc.get_sip_trace_buffer())
        path = self.svc.get_sip_trace_path()
        file = path.read_text()
        for sec in secrets:
            self.assertNotIn(sec, buf)
            self.assertNotIn(sec, file)
        self.assertNotIn("pw", [w.strip('"') for w in re.findall(r'password="([^"]*)"', buf)])
        self.assertIn("Authorization: Digest", buf)
        self.assertIn("SEND", buf)
        self.assertIn("RECV", buf)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(path, self.home / "logs" / "sip-trace.log")

    def test_stream_flag_emits_logline_events_and_off_stops(self):
        srv, aid = self.one_account()
        self.assertEqual(self.evs(LogLine), [])  # trace desligado: só buffer/arquivo
        self.svc.set_sip_trace(True)
        self.svc.register(aid)
        self.wait_event(lambda e: isinstance(e, LogLine) and "REGISTER" in e.text)
        self.assertTrue(all(isinstance(e.text, str) for e in self.evs(LogLine)))
        self.svc.set_sip_trace(False)
        time.sleep(0.1)
        n = len(self.evs(LogLine))
        self.svc.register(aid)
        time.sleep(0.4)
        self.assertEqual(len(self.evs(LogLine)), n)
        self.assertTrue(self.svc.get_app_settings().sip_trace is False)

    def test_trace_buffer_has_at_most_500_lines(self):
        srv, aid = self.one_account()
        self.assertLessEqual(len(self.svc.get_sip_trace_buffer()), 500)
        self.assertGreater(len(self.svc.get_sip_trace_buffer()), 5)

    def test_rtp_not_traced_per_packet(self):
        srv, aid = self.one_account()
        cid = self.svc.call("100", aid)
        self.wait_call_state(cid, S.CONNECTED)
        fc = srv.wait_call("100")
        fc.wait_rtp(20)
        buf = self.svc.get_sip_trace_buffer()
        self.assertLess(len([l for l in buf if "RTP" in l and "INFO" in l]), 10)


class HygieneTest(E2ECase):
    def test_no_fixed_ports_or_real_home_used(self):
        srv, aid = self.one_account()
        self.assertNotIn(5060, [self.client_addr(srv)[1]])
        self.assertTrue(str(self.svc.settings_dir).startswith(self.home.parent.as_posix()))
        real = Path.home() / ".config" / "softphone"
        self.assertNotEqual(self.svc.settings_dir.resolve(), real.resolve())

    def test_environment_home_untouched(self):
        before = os.environ.get("SOFTPHONE_HOME")
        self.one_account()
        self.assertEqual(os.environ.get("SOFTPHONE_HOME"), before)


if __name__ == "__main__":
    unittest.main()
