"""ConfigStore, modelos e caminhos (spec v2, §3.5 e §11.3). Tudo em tempfile; nunca toca ~/.config."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from softphone.config.models import Account, AppSettings, AudioSettings, validate_app_settings
from softphone.config.paths import (
    CONFIG_FILENAME,
    ENV_HOME,
    app_home,
    config_path,
    db_path,
    ensure_private_dir,
    logs_dir,
    secrets_path,
)
from softphone.config.store import (
    ConfigError,
    ConfigStore,
    ConfigTooNewError,
    account_from_dict,
    account_to_dict,
    settings_from_dict,
    settings_to_dict,
    validate_settings,
)
from tests.helpers import TmpHomeCase, make_account


def acc(**kw) -> Account:
    base = dict(id="acc-1", username="1001", domain="pbx.test", password="segredo-xyz")
    base.update(kw)
    return Account(**base)


class PathsTest(TmpHomeCase):
    def test_explicit_home_wins_over_env(self):
        with mock.patch.dict(os.environ, {ENV_HOME: str(self.home / "env")}):
            self.assertEqual(app_home(self.home), self.home)
            self.assertTrue(self.home.is_dir())

    def test_env_home_used_when_no_explicit(self):
        with mock.patch.dict(os.environ, {ENV_HOME: str(self.home / "viaenv")}):
            self.assertEqual(app_home(), self.home / "viaenv")
            self.assertTrue((self.home / "viaenv").is_dir())

    def test_default_is_under_home_config_and_not_created_when_create_false(self):
        env = {k: v for k, v in os.environ.items() if k != ENV_HOME}
        fake_home = self.home / "fake-user-home"
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(Path, "home", return_value=fake_home):
            p = app_home(create=False)
        self.assertEqual(p, fake_home / ".config" / "softphone")
        self.assertFalse(p.exists())

    def test_created_with_0700_and_existing_keeps_mode(self):
        d = app_home(self.home / "novo")
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)
        os.chmod(d, 0o755)
        app_home(d)
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o755)

    def test_nested_parents_created(self):
        d = app_home(self.home / "a" / "b" / "c")
        self.assertTrue(d.is_dir())
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)

    def test_file_paths(self):
        self.assertEqual(config_path(self.home).name, CONFIG_FILENAME)
        self.assertEqual(secrets_path(self.home).name, "secrets.json")
        self.assertEqual(db_path(self.home).name, "softphone.db")
        self.assertEqual(db_path(self.home).parent, self.home)

    def test_logs_dir_0700_and_fixed(self):
        d = logs_dir(self.home)
        self.assertEqual((d.name, stat.S_IMODE(d.stat().st_mode)), ("logs", 0o700))
        os.chmod(d, 0o755)
        logs_dir(self.home)
        self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700)

    def test_ensure_private_dir_idempotent(self):
        p = self.home / "x"
        ensure_private_dir(p)
        ensure_private_dir(p)
        self.assertTrue(p.is_dir())


class SerializationTest(unittest.TestCase):
    def test_account_dict_never_has_password(self):
        d = account_to_dict(acc())
        self.assertNotIn("password", d)
        self.assertNotIn("segredo-xyz", json.dumps(d))

    def test_roundtrip_all_fields(self):
        a = acc(label="L", display_name="D", server="10.0.0.9", port=5070, register_expires=120, auth_user="au",
                enabled=False, local_port=5099, keepalive_s=15)
        b = account_from_dict(account_to_dict(a))
        a.password = None
        self.assertEqual(a, b)

    def test_password_in_file_is_ignored(self):
        d = account_to_dict(acc())
        d["password"] = "do-arquivo"
        self.assertIsNone(account_from_dict(d).password)

    def test_missing_id_generates_acc_prefix(self):
        a = account_from_dict({"username": "u", "domain": "d"})
        self.assertRegex(a.id, r"^acc-[0-9a-f]{8}$")

    def test_unknown_keys_ignored(self):
        a = account_from_dict({"id": "acc-1", "username": "u", "domain": "d", "futuro": 1})
        self.assertEqual(a.id, "acc-1")

    def test_wrong_types_rejected(self):
        for bad in ({"port": "5060"}, {"port": True}, {"enabled": 1}, {"username": 5}, {"keepalive_s": 1.5}):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    account_from_dict({"id": "a", **bad})

    def test_null_means_default(self):
        a = account_from_dict({"id": "a", "port": None, "auth_user": None, "label": None})
        self.assertEqual((a.port, a.auth_user), (5060, None))

    def test_account_not_object(self):
        with self.assertRaises(ConfigError):
            account_from_dict("x")

    def test_settings_dict_has_version_2(self):
        d = settings_to_dict(AppSettings(accounts=[acc()]))
        self.assertEqual(d["version"], 2)
        self.assertEqual(set(d), {"version", "accounts", "default_account_id", "audio", "max_calls", "reject_code", "sip_trace", "single_registration", "theme", "ui_font", "digit_font", "close_to_tray"})

    def test_settings_roundtrip(self):
        s = AppSettings(accounts=[acc(), acc(id="acc-2", username="2")], default_account_id="acc-2",
                        audio=AudioSettings(backend="null", input_id="i", output_id="o", ringtone=False),
                        max_calls=6, reject_code=603, sip_trace=True)
        r = settings_from_dict(json.loads(json.dumps(settings_to_dict(s))))
        for a in s.accounts:
            a.password = None
        self.assertEqual(r, s)

    def test_close_to_tray_default_roundtrip_and_validation(self):
        self.assertTrue(AppSettings().close_to_tray)
        self.assertTrue(settings_from_dict({"version": 2}).close_to_tray)  # arquivo antigo: padrão ligado
        d = settings_to_dict(AppSettings(close_to_tray=False))
        self.assertIs(d["close_to_tray"], False)
        self.assertFalse(settings_from_dict(json.loads(json.dumps(d))).close_to_tray)
        self.assertTrue(settings_from_dict({"version": 2, "close_to_tray": None}).close_to_tray)
        for bad in ("sim", 1, []):
            with self.assertRaises(ConfigError):
                settings_from_dict({"version": 2, "close_to_tray": bad})

    def test_settings_not_object_and_bad_fields(self):
        for bad in ([], "x", {"version": "2"}, {"version": True}, {"accounts": {}}, {"audio": []},
                    {"default_account_id": 5}, {"max_calls": "4"}, {"sip_trace": "sim"}, {"audio": {"ringtone": "s"}}):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    settings_from_dict(bad)

    def test_version_too_new(self):
        with self.assertRaises(ConfigTooNewError) as cm:
            settings_from_dict({"version": 3})
        self.assertEqual((cm.exception.found, cm.exception.supported), (3, 2))
        self.assertIsInstance(cm.exception, ConfigError)
        self.assertIn("3", str(cm.exception))

    def test_older_or_missing_version_accepted(self):
        self.assertEqual(settings_from_dict({}).max_calls, 4)
        self.assertEqual(settings_from_dict({"version": 1, "max_calls": 2}).max_calls, 2)

    def test_defaults(self):
        s = settings_from_dict({})
        self.assertEqual((s.max_calls, s.reject_code, s.sip_trace, s.audio.backend), (4, 486, False, "auto"))


class ValidateSettingsTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate_settings(AppSettings(accounts=[acc()])), [])

    def test_max_calls_bounds(self):
        for n in (0, 9, -1):
            self.assertTrue(validate_app_settings(AppSettings(max_calls=n)), n)
        for n in (1, 4, 8):
            self.assertEqual(validate_app_settings(AppSettings(max_calls=n)), [], n)

    def test_duplicate_ids_and_prefixed_messages(self):
        errs = validate_settings(AppSettings(accounts=[acc(), acc(username="2")]))
        self.assertTrue(any("Id de conta repetido" in e for e in errs))
        errs = validate_settings(AppSettings(accounts=[acc(port=0, label="Casa")]))
        self.assertTrue(any(e.startswith("Conta Casa:") for e in errs))

    def test_duplicate_account_by_user_and_domain(self):
        errs = validate_settings(AppSettings(accounts=[acc(), acc(id="acc-2")]))
        self.assertTrue(any("Já existe uma conta" in e for e in errs))


class StoreTest(TmpHomeCase):
    def setUp(self):
        super().setUp()
        self.store = ConfigStore(self.home)

    def test_load_missing_returns_defaults_without_writing(self):
        s = self.store.load()
        self.assertEqual(s, AppSettings())
        self.assertFalse(self.store.exists())

    def test_save_then_load(self):
        s = AppSettings(accounts=[acc()], default_account_id="acc-1", max_calls=3)
        self.store.save(s)
        self.assertTrue(self.store.exists())
        r = self.store.load()
        self.assertEqual((r.default_account_id, r.max_calls, r.accounts[0].username), ("acc-1", 3, "1001"))
        self.assertIsNone(r.accounts[0].password)

    def test_password_never_in_file(self):
        self.store.save(AppSettings(accounts=[acc(password="senha-super-secreta")]))
        text = self.store.path.read_text()
        self.assertNotIn("senha-super-secreta", text)
        self.assertNotIn('"password"', text)

    def test_file_mode_0600_dir_0700_and_utf8(self):
        self.store.save(AppSettings(accounts=[acc(display_name="José Ação")]))
        self.assertEqual(stat.S_IMODE(self.store.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode), 0o700)
        self.assertIn("José Ação", self.store.path.read_text(encoding="utf-8"))  # ensure_ascii=False
        self.assertTrue(self.store.path.read_text().endswith("\n"))

    def test_no_temp_files_left(self):
        self.store.save(AppSettings())
        self.store.save(AppSettings(max_calls=2))
        self.assertEqual([p.name for p in self.home.iterdir() if p.name != "config.json"], [])

    def test_save_invalid_raises_and_keeps_old_file(self):
        self.store.save(AppSettings(max_calls=2))
        before = self.store.path.read_bytes()
        with self.assertRaises(ConfigError) as cm:
            self.store.save(AppSettings(max_calls=99))
        self.assertTrue(cm.exception.errors)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_failed_write_leaves_original_and_cleans_tmp(self):
        self.store.save(AppSettings(max_calls=2))
        before = self.store.path.read_bytes()
        with mock.patch("softphone.config.store.os.replace", side_effect=OSError("disco cheio")):
            with self.assertRaises(OSError):
                self.store.save(AppSettings(max_calls=3))
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.home.iterdir()], ["config.json"])

    def test_load_invalid_json(self):
        app_home(self.home)
        self.store.path.write_text("{ isto não é json")
        with self.assertRaises(ConfigError) as cm:
            self.store.load()
        self.assertIn("JSON", str(cm.exception))

    def test_load_too_new(self):
        app_home(self.home)
        self.store.path.write_text('{"version": 7}')
        with self.assertRaises(ConfigTooNewError):
            self.store.load()

    def test_load_invalid_values_reports_errors(self):
        app_home(self.home)
        self.store.path.write_text(json.dumps({"version": 2, "max_calls": 50, "reject_code": 500}))
        with self.assertRaises(ConfigError) as cm:
            self.store.load()
        self.assertGreaterEqual(len(cm.exception.errors), 2)

    def test_default_account_nonexistent_normalised_to_none(self):
        app_home(self.home)
        self.store.path.write_text(json.dumps({"version": 2, "accounts": [account_to_dict(acc())], "default_account_id": "acc-zzz"}))
        self.assertIsNone(self.store.load().default_account_id)

    def test_load_generates_id_for_account_without_one(self):
        app_home(self.home)
        self.store.path.write_text(json.dumps({"accounts": [{"username": "u", "domain": "d"}]}))
        self.assertRegex(self.store.load().accounts[0].id, r"^acc-")

    def test_two_accounts_preserve_order(self):
        s = AppSettings(accounts=[acc(id="acc-b", username="b"), acc(id="acc-a", username="a")])
        self.store.save(s)
        self.assertEqual([a.id for a in self.store.load().accounts], ["acc-b", "acc-a"])

    def test_concurrent_saves_stay_valid(self):
        def work(n):
            for i in range(10):
                self.store.save(AppSettings(max_calls=1 + (n + i) % 8))

        ts = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertTrue(1 <= self.store.load().max_calls <= 8)
        self.assertEqual([p.name for p in self.home.iterdir()], ["config.json"])

    def test_unreadable_file_is_config_error(self):
        app_home(self.home)
        self.store.path.mkdir()  # diretório no lugar do arquivo: leitura falha
        with self.assertRaises(ConfigError):
            self.store.load()

    def test_home_is_isolated_from_env(self):
        with mock.patch.dict(os.environ, {ENV_HOME: self.home.as_posix() + "-outro"}):
            self.assertEqual(ConfigStore(self.home).path.parent, self.home)


if __name__ == "__main__":
    unittest.main()
