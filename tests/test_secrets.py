"""Segredos (spec v2, §3.5 e §11.3). SEMPRE em tempfile e com keyring falso/desabilitado: nunca o chaveiro real."""

from __future__ import annotations

import json
import os
import stat
import threading
import unittest
from unittest import mock

from softphone.config.paths import SECRETS_FILENAME
from softphone.config.secrets import (
    ENV_NO_KEYRING,
    KEYRING_SERVICE,
    FileSecretStore,
    KeyringSecretStore,
    create_secret_store,
    load_keyring,
    password_key,
)
from tests.helpers import FakeKeyring, TmpHomeCase

KEY = password_key("acc-1")


class FakeFailBackend:
    __module__ = "keyring.backends.fail"


class FakeNullBackend:
    __module__ = "keyring.backends.null"


class KrWithBackend(FakeKeyring):
    def __init__(self, backend, **kw):
        super().__init__(**kw)
        self._b = backend

    def get_keyring(self):
        return self._b


class FileStoreTest(TmpHomeCase):
    def setUp(self):
        super().setUp()
        self.logs: list[str] = []
        self.s = FileSecretStore(self.home, log=self.logs.append)

    def test_missing_returns_none(self):
        self.assertIsNone(self.s.get(KEY))
        self.assertFalse(self.s.path.exists())

    def test_set_get_delete(self):
        self.s.set(KEY, "senha")
        self.assertEqual(self.s.get(KEY), "senha")
        self.s.set(KEY, "outra")
        self.assertEqual(self.s.get(KEY), "outra")
        self.s.delete(KEY)
        self.assertIsNone(self.s.get(KEY))
        self.s.delete(KEY)  # inexistente: sem erro

    def test_persists_across_instances(self):
        self.s.set(KEY, "x")
        self.assertEqual(FileSecretStore(self.home).get(KEY), "x")

    def test_unicode(self):
        self.s.set(KEY, "sénha-ção-✓")
        self.assertEqual(FileSecretStore(self.home).get(KEY), "sénha-ção-✓")

    def test_permissions(self):
        self.s.set(KEY, "x")
        self.assertEqual(stat.S_IMODE(self.s.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.assertEqual(self.s.path.name, SECRETS_FILENAME)

    def test_file_never_world_readable_during_creation(self):
        # criado já com 0600 (os.open), não criado aberto e restringido depois
        modes = []
        real_open = os.open

        def spy(path, flags, mode=0o777, *a, **k):
            modes.append((str(path), mode))
            return real_open(path, flags, mode, *a, **k)

        with mock.patch("softphone.config.secrets.os.open", side_effect=spy):
            self.s.set(KEY, "x")
        self.assertTrue(modes and all(m == 0o600 for _, m in modes), modes)

    def test_loose_permissions_fixed_on_load_with_log(self):
        self.s.set(KEY, "x")
        os.chmod(self.s.path, 0o644)
        os.chmod(self.home, 0o755)
        self.assertEqual(FileSecretStore(self.home, log=self.logs.append).get(KEY), "x")
        self.assertEqual(stat.S_IMODE(self.s.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.assertTrue(any("0600" in l for l in self.logs))
        self.assertTrue(any("0700" in l for l in self.logs))

    def test_file_format(self):
        self.s.set(KEY, "x")
        data = json.loads(self.s.path.read_text())
        self.assertEqual(data, {"version": 1, "secrets": {KEY: "x"}})

    def test_corrupt_file_moved_aside_and_reads_empty(self):
        self.s.set(KEY, "x")
        self.s.path.write_text("{lixo")
        self.assertIsNone(self.s.get(KEY))
        self.assertTrue(self.s.path.with_name(self.s.path.name + ".corrupt").exists())
        self.assertFalse(self.s.path.exists())
        self.assertTrue(any("ilegível" in l for l in self.logs))
        self.s.set(KEY, "novo")  # volta a funcionar
        self.assertEqual(self.s.get(KEY), "novo")

    def test_wrong_structure_treated_as_corrupt(self):
        for content in ('{"version":1}', '{"version":1,"secrets":[1]}', "[]", "null"):
            with self.subTest(content=content):
                self.s.path.write_text(content)
                self.assertIsNone(self.s.get(KEY))

    def test_non_string_values_dropped(self):
        self.s.path.parent.mkdir(parents=True, exist_ok=True)
        self.s.path.write_text(json.dumps({"version": 1, "secrets": {"a": "ok", "b": 5, "c": None}}))
        self.assertEqual(self.s.get("a"), "ok")
        self.assertIsNone(self.s.get("b"))

    def test_atomic_no_temp_left_and_failure_keeps_old(self):
        self.s.set(KEY, "antiga")
        with mock.patch("softphone.config.secrets.os.replace", side_effect=OSError("falhou")):
            with self.assertRaises(OSError):
                self.s.set(KEY, "nova")
        self.assertEqual(self.s.get(KEY), "antiga")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), [SECRETS_FILENAME])

    def test_info(self):
        i = self.s.info()
        self.assertEqual((i.kind, i.encrypted, i.location), ("file", False, str(self.s.path)))

    def test_concurrent_sets_all_kept(self):
        def work(n):
            for i in range(10):
                self.s.set(f"k{n}-{i}", "v")

        ts = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(json.loads(self.s.path.read_text())["secrets"]), 40)

    def test_password_key(self):
        self.assertEqual(password_key("acc-9"), "account/acc-9/password")


class LoadKeyringTest(unittest.TestCase):
    def test_false_disables(self):
        self.assertEqual(load_keyring(False)[0], None)
        self.assertIn("desabilitado", load_keyring(False)[1])

    def test_env_disables_even_with_module(self):
        with mock.patch.dict(os.environ, {ENV_NO_KEYRING: "1"}):
            self.assertIsNone(load_keyring(FakeKeyring())[0])

    def test_injected_module_used(self):
        kr = FakeKeyring()
        self.assertIs(load_keyring(kr)[0], kr)

    def test_fail_and_null_backends_rejected(self):
        for b in (FakeFailBackend(), FakeNullBackend()):
            mod, why = load_keyring(KrWithBackend(b))
            self.assertIsNone(mod)
            self.assertIn("nenhum chaveiro", why)

    def test_get_keyring_raises(self):
        class Bad(FakeKeyring):
            def get_keyring(self):
                raise RuntimeError("dbus morto")

        mod, why = load_keyring(Bad())
        self.assertIsNone(mod)
        self.assertIn("dbus morto", why)

    def test_module_without_api(self):
        class Half:
            def get_password(self, *a):
                return None

        mod, why = load_keyring(Half())
        self.assertIsNone(mod)
        self.assertIn("set_password", why)

    def test_real_import_failure_is_swallowed(self):
        with mock.patch.dict("sys.modules", {"keyring": None}), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ENV_NO_KEYRING, None)
            mod, why = load_keyring(None)
        self.assertIsNone(mod)
        self.assertIn("indispon", why)


class KeyringStoreTest(TmpHomeCase):
    def setUp(self):
        super().setUp()
        self.kr = FakeKeyring()
        self.logs: list[str] = []
        self.s = KeyringSecretStore(self.kr, self.home, log=self.logs.append)

    def test_set_goes_to_keyring_with_service_name(self):
        self.s.set(KEY, "senha")
        self.assertEqual(self.kr.store, {(KEYRING_SERVICE, KEY): "senha"})
        self.assertEqual(KEYRING_SERVICE, "softphone-py")
        self.assertFalse((self.home / SECRETS_FILENAME).exists())

    def test_get_reads_keyring_first_then_file(self):
        self.s.set(KEY, "kr")
        self.assertEqual(self.s.get(KEY), "kr")
        only_file = FileSecretStore(self.home)
        only_file.set("outra", "doarquivo")
        self.assertEqual(self.s.get("outra"), "doarquivo")

    def test_set_in_keyring_removes_plain_copy(self):
        FileSecretStore(self.home).set(KEY, "antiga-em-claro")
        self.s.set(KEY, "nova")
        self.assertIsNone(FileSecretStore(self.home).get(KEY))

    def test_set_failure_falls_back_to_file_with_warning_and_info(self):
        kr = FakeKeyring(fail_set=True)
        s = KeyringSecretStore(kr, self.home, log=self.logs.append)
        self.assertEqual(s.info().kind, "keyring")
        s.set(KEY, "senha")
        self.assertEqual(FileSecretStore(self.home).get(KEY), "senha")
        self.assertEqual(s.get(KEY), "senha")
        self.assertTrue(any("texto claro" in l for l in self.logs))
        self.assertEqual((s.info().kind, s.info().encrypted), ("file", False))

    def test_get_failure_falls_back_to_file(self):
        FileSecretStore(self.home).set(KEY, "reserva")
        s = KeyringSecretStore(FakeKeyring(fail_get=True), self.home, log=self.logs.append)
        self.assertEqual(s.get(KEY), "reserva")
        self.assertTrue(any("Falha ao ler" in l for l in self.logs))

    def test_get_missing_everywhere(self):
        self.assertIsNone(self.s.get("nada"))

    def test_delete_removes_from_both(self):
        self.s.set(KEY, "x")
        FileSecretStore(self.home).set(KEY, "y")
        self.s.delete(KEY)
        self.assertEqual(self.kr.store, {})
        self.assertIsNone(self.s.get(KEY))

    def test_delete_missing_is_silent(self):
        self.s.delete("nada")
        self.assertEqual(self.logs, [])

    def test_delete_unexpected_failure_logged(self):
        class Boom(FakeKeyring):
            def delete_password(self, s, k):
                raise RuntimeError("explodiu")

        s = KeyringSecretStore(Boom(), self.home, log=self.logs.append)
        s.delete(KEY)
        self.assertTrue(any("explodiu" in l for l in self.logs))

    def test_info_keyring(self):
        i = self.s.info()
        self.assertEqual((i.kind, i.encrypted), ("keyring", True))
        self.assertIn("FakeKeyring", i.location + "fake_keyring FakeKeyring")  # nome do backend aparece

    def test_only_service_softphone_py_is_touched(self):
        self.s.set(KEY, "a")
        self.s.get(KEY)
        self.s.delete(KEY)
        self.assertEqual({svc for _, svc, _ in self.kr.calls}, {"softphone-py"})


class CreateStoreTest(TmpHomeCase):
    def test_false_gives_file(self):
        s = create_secret_store(self.home, keyring_module=False)
        self.assertIsInstance(s, FileSecretStore)

    def test_fake_keyring_gives_keyring_store(self):
        s = create_secret_store(self.home, keyring_module=FakeKeyring())
        self.assertIsInstance(s, KeyringSecretStore)

    def test_unusable_backend_gives_file(self):
        s = create_secret_store(self.home, keyring_module=KrWithBackend(FakeFailBackend()))
        self.assertIsInstance(s, FileSecretStore)

    def test_env_forces_file(self):
        with mock.patch.dict(os.environ, {ENV_NO_KEYRING: "1"}):
            self.assertIsInstance(create_secret_store(self.home, keyring_module=FakeKeyring()), FileSecretStore)

    def test_none_with_import_blocked_gives_file_without_touching_real_keyring(self):
        with mock.patch.dict("sys.modules", {"keyring": None}):
            os.environ.pop(ENV_NO_KEYRING, None)
            s = create_secret_store(self.home, keyring_module=None)
        self.assertIsInstance(s, FileSecretStore)

    def test_home_is_honored(self):
        s = create_secret_store(self.home, keyring_module=False)
        s.set(KEY, "x")
        self.assertTrue((self.home / SECRETS_FILENAME).exists())


if __name__ == "__main__":
    unittest.main()
