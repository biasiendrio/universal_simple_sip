"""Comportamento de ``build_service`` (spec v2, §4.7 e §11.3). Todos com keyring desligado/falso e home em tempfile."""

from __future__ import annotations

import sqlite3
import stat
import time
import unittest
from pathlib import Path

from softphone.audio.loopback_backend import LoopbackBackend
from softphone.audio.null_backend import NullBackend
from softphone.config.models import Account, AudioSettings
from softphone.config.secrets import KEYRING_SERVICE, password_key
from softphone.config.store import ConfigError, ConfigTooNewError
from softphone.core.factory import build_service
from softphone.core.scheduler import SipTimers
from softphone.core.softphone import SoftphoneService
from softphone.core.transport import FakeTransport
from softphone.persistence.db import DbTooNewError
from tests.helpers import FakeClock, FakeKeyring, TmpHomeCase, app_threads, free_udp_port, make_account, wait_until
from tests.test_sounddevice_backend import FakeSD


class BuildServiceBase(TmpHomeCase):
    def mk(self, **kw):
        kw.setdefault("keyring_module", False)
        kw.setdefault("rtp_port_range", None)
        kw.setdefault("audio_backend", LoopbackBackend())
        home = kw.pop("home", self.home)
        svc = build_service(home, **kw)
        self.addCleanup(svc.stop)
        return svc


class ConstructionTest(BuildServiceBase):
    def test_returns_unstarted_service_with_no_threads(self):
        svc = self.mk()
        self.assertIsInstance(svc, SoftphoneService)
        self.assertEqual(app_threads(), [])
        self.assertEqual(svc.list_accounts(), [])
        self.assertEqual(svc.list_calls(), [])

    def test_home_created_0700_with_db_and_logs_lazy(self):
        self.mk()
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.assertTrue((self.home / "softphone.db").exists())
        conn = sqlite3.connect(self.home / "softphone.db")
        try:
            self.assertGreaterEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
        finally:
            conn.close()

    def test_config_not_written_until_something_changes(self):
        self.mk()
        self.assertFalse((self.home / "config.json").exists())

    def test_service_uses_given_home(self):
        svc = self.mk()
        self.assertEqual(svc.settings_dir, self.home)
        self.assertEqual(svc.get_sip_trace_path(), self.home / "logs" / "sip-trace.log")

    def test_string_home_accepted(self):
        svc = self.mk(home=str(self.home))
        self.assertEqual(Path(svc.settings_dir), self.home)

    def test_start_stop_cycle_leaves_no_thread(self):
        svc = self.mk()
        svc.start()
        wait_until(lambda: any(t.name == "softphone-reactor" for t in app_threads()))
        svc.stop()
        wait_until(lambda: not app_threads())

    def test_config_too_new_raises(self):
        self.home.mkdir(parents=True)
        (self.home / "config.json").write_text('{"version": 3}')
        with self.assertRaises(ConfigTooNewError):
            build_service(self.home, keyring_module=False, audio_backend=NullBackend())

    def test_invalid_config_raises(self):
        self.home.mkdir(parents=True)
        (self.home / "config.json").write_text("{lixo")
        with self.assertRaises(ConfigError):
            build_service(self.home, keyring_module=False, audio_backend=NullBackend())

    def test_db_too_new_raises(self):
        self.home.mkdir(parents=True)
        conn = sqlite3.connect(self.home / "softphone.db")
        conn.execute("PRAGMA user_version = 999")
        conn.commit()
        conn.close()
        with self.assertRaises(DbTooNewError):
            build_service(self.home, keyring_module=False, audio_backend=NullBackend())


class InjectionTest(BuildServiceBase):
    def test_audio_backend_injected_is_used(self):
        be = LoopbackBackend()
        svc = self.mk(audio_backend=be)
        self.assertEqual(svc.get_active_audio_backend(), "loopback")
        self.assertIs(svc._backend, be)

    def test_no_backend_uses_factory_with_failing_sounddevice_falls_back(self):
        class NoDev:
            def query_devices(self, *a, **k):
                raise OSError("sem PortAudio")

        svc = self.mk(audio_backend=None, sd_module=NoDev())
        self.assertIn(svc.get_active_audio_backend(), ("subprocess", "null"))

    def test_no_backend_with_fake_sounddevice_selects_it(self):
        svc = self.mk(audio_backend=None, sd_module=FakeSD())
        self.assertEqual(svc.get_active_audio_backend(), "sounddevice")
        ins, outs = svc.list_audio_devices()
        self.assertEqual([d.id for d in ins], ["Mic USB", "Placa"])

    def test_backend_chosen_from_saved_settings(self):
        svc = self.mk(audio_backend=None, sd_module=FakeSD())
        svc.start()
        svc.set_audio_settings(AudioSettings(backend="null"))
        wait_until(lambda: svc.get_active_audio_backend() == "null")
        svc.stop()
        svc2 = self.mk(audio_backend=None, sd_module=FakeSD())
        self.assertEqual(svc2.get_active_audio_backend(), "null")

    def test_transport_factory_is_used_per_account_and_clock_drives_timers(self):
        made: dict[str, FakeTransport] = {}

        def factory(acc: Account):
            t = FakeTransport(port=5060 + len(made))
            made[acc.id] = t
            return t

        clock = FakeClock()
        svc = self.mk(transport_factory=factory, clock=clock, timers=SipTimers(t1=0.5, t2=4, t4=5))
        svc.start()
        aid = svc.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=5099, password="pw"))
        wait_until(lambda: made.get(aid) and made[aid].sent, msg="REGISTER pelo transporte injetado")
        first = made[aid].sent[0][0]
        self.assertTrue(first.startswith(b"REGISTER "))
        n = len(made[aid].sent)
        time.sleep(0.15)
        self.assertEqual(len(made[aid].sent), n)  # relógio falso parado: nenhuma retransmissão
        clock.advance(0.6)  # passa T1
        wait_until(lambda: len(made[aid].sent) > n, msg="retransmissão guiada pelo relógio injetado")

    def test_rtp_port_range_is_honored(self):
        from tests.test_rtp_ports import probe_even_range

        lo, hi = probe_even_range(6)
        svc = self.mk(rtp_port_range=(lo, hi))
        self.assertEqual(svc.allocator.port_range, (lo, hi))
        s = svc.allocator.acquire()
        self.assertTrue(lo <= s.getsockname()[1] <= hi)
        svc.allocator.release(s)

    def test_rtp_port_range_none_is_ephemeral(self):
        svc = self.mk(rtp_port_range=None)
        self.assertIsNone(svc.allocator.port_range)

    def test_default_rtp_range_is_40000_40199(self):
        import inspect

        self.assertEqual(inspect.signature(build_service).parameters["rtp_port_range"].default, (40000, 40199))

    def test_timers_injected(self):
        t = SipTimers(t1=0.02, t2=0.08, t4=0.1)
        svc = self.mk(timers=t)
        self.assertIs(svc.timers, t)


class KeyringInjectionTest(BuildServiceBase):
    def test_false_means_file_store(self):
        svc = self.mk(keyring_module=False)
        i = svc.get_secret_storage_info()
        self.assertEqual((i.kind, i.encrypted), ("file", False))

    def test_fake_keyring_receives_password_and_file_does_not(self):
        kr = FakeKeyring()
        svc = self.mk(keyring_module=kr)
        self.assertEqual(svc.get_secret_storage_info().kind, "keyring")
        svc.start()
        aid = svc.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=free_udp_port(), password="segredo", enabled=False))
        wait_until(lambda: kr.store.get((KEYRING_SERVICE, password_key(aid))) == "segredo")
        wait_until(lambda: (self.home / "config.json").exists())  # o keyring é gravado antes do _persist
        self.assertFalse((self.home / "secrets.json").exists() and "segredo" in (self.home / "secrets.json").read_text())
        self.assertNotIn("segredo", (self.home / "config.json").read_text())
        self.assertEqual({svc_ for (svc_, _k) in kr.store}, {"softphone-py"})

    def test_password_read_back_from_fake_keyring_after_restart(self):
        kr = FakeKeyring()
        svc = self.mk(keyring_module=kr)
        svc.start()
        aid = svc.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=free_udp_port(), password="segredo", enabled=False))
        wait_until(lambda: kr.store)
        svc.stop()
        svc2 = self.mk(keyring_module=kr)
        self.assertTrue(svc2.get_account_statuses()[0].has_password)

    def test_broken_keyring_falls_back_to_file_and_never_crashes(self):
        kr = FakeKeyring(fail_set=True, fail_get=True)
        svc = self.mk(keyring_module=kr)
        svc.start()
        aid = svc.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=free_udp_port(), password="segredo", enabled=False))
        wait_until(lambda: (self.home / "secrets.json").exists())
        self.assertIn("segredo", (self.home / "secrets.json").read_text())
        self.assertEqual(svc.get_secret_storage_info().kind, "file")

    def test_env_var_forces_file_even_with_fake(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"SOFTPHONE_NO_KEYRING": "1"}):
            svc = self.mk(keyring_module=FakeKeyring())
        self.assertEqual(svc.get_secret_storage_info().kind, "file")


class IsolationTest(BuildServiceBase):
    def test_two_services_in_two_homes_are_independent(self):
        a = self.mk(home=self.home / "a")
        b = self.mk(home=self.home / "b")
        a.start()
        a.set_account(make_account("1001", "pbx.test", server="127.0.0.1", port=free_udp_port(), enabled=False))
        self.assertEqual(len(a.list_accounts()), 1)
        self.assertEqual(b.list_accounts(), [])

    def test_stop_is_bounded_without_start(self):
        svc = self.mk()
        t0 = time.monotonic()
        svc.stop()
        self.assertLess(time.monotonic() - t0, 1.0)


if __name__ == "__main__":
    unittest.main()
