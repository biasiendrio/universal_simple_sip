"""Conformidade de ``SoftphoneService`` e ``FakeSoftphoneService`` com ``SoftphoneAPI`` + higiene da suíte (spec v2, §11.3)."""

from __future__ import annotations

import ast
import inspect
import re
import unittest
from pathlib import Path

from softphone.core.api import SoftphoneAPI
from softphone.core.softphone import SoftphoneService
from softphone.ui.dev_fake import FakeSoftphoneService

PROTOCOL_ATTRS = {"events", "history", "contacts"}


def api_methods() -> dict[str, inspect.Signature]:
    out = {}
    for name, member in inspect.getmembers(SoftphoneAPI, predicate=inspect.isfunction):
        if name.startswith("_"):
            continue
        out[name] = inspect.signature(member)
    return out


class ConformanceTest(unittest.TestCase):
    def check(self, cls):
        for name, proto_sig in api_methods().items():
            with self.subTest(cls=cls.__name__, method=name):
                self.assertTrue(hasattr(cls, name), f"{cls.__name__} não implementa {name}")
                impl = inspect.signature(getattr(cls, name))
                self.assertEqual(list(impl.parameters), list(proto_sig.parameters), "nomes/ordem dos parâmetros")
                for pname, pp in proto_sig.parameters.items():
                    ip = impl.parameters[pname]
                    self.assertEqual(ip.default, pp.default, f"padrão de {pname}")
                    self.assertEqual(ip.kind, pp.kind, f"tipo do parâmetro {pname}")

    def test_real_service(self):
        self.check(SoftphoneService)

    def test_fake_service(self):
        self.check(FakeSoftphoneService)

    def test_protocol_has_expected_surface(self):
        expected = {"start", "stop", "list_accounts", "get_account", "set_account", "remove_account", "set_default_account",
                    "get_default_account_id", "get_account_statuses", "register", "unregister", "call", "answer", "reject",
                    "hangup", "hangup_all", "set_mute", "set_hold", "switch_to", "send_dtmf", "transfer", "list_calls", "get_audio_settings",
                    "set_audio_settings", "get_audio_levels", "set_volume", "set_muted", "list_audio_devices", "get_active_audio_backend", "get_app_settings", "set_app_settings",
                    "get_secret_storage_info", "set_sip_trace", "get_sip_trace_path", "get_sip_trace_buffer"}
        self.assertEqual(set(api_methods()), expected)

    def test_instances_expose_events_history_contacts(self):
        import tempfile

        from softphone.audio.null_backend import NullBackend
        from softphone.core.factory import build_service

        with tempfile.TemporaryDirectory(prefix="softphone-conf-") as home:
            svc = build_service(Path(home), audio_backend=NullBackend(), keyring_module=False, rtp_port_range=None)
            try:
                for attr in PROTOCOL_ATTRS:
                    self.assertTrue(hasattr(svc, attr), attr)
            finally:
                svc.stop()
        fake = FakeSoftphoneService(autoplay=False)
        try:
            for attr in PROTOCOL_ATTRS:
                self.assertTrue(hasattr(fake, attr), attr)
        finally:
            fake.stop()

    def test_demo_and_real_agree_on_basic_behaviour(self):
        import tempfile

        from softphone.audio.null_backend import NullBackend
        from softphone.core.factory import build_service

        with tempfile.TemporaryDirectory(prefix="softphone-conf-") as home:
            real = build_service(Path(home), audio_backend=NullBackend(), keyring_module=False, rtp_port_range=None)
            fake = FakeSoftphoneService(autoplay=False)
            try:
                for api in (real, fake):
                    api.start()
                    self.assertIsInstance(api.call("x", None), str)  # sempre devolve call_id (mesmo sem conta)
                    self.assertEqual(api.get_app_settings().max_calls in range(1, 9), True)
                    with self.assertRaises(ValueError):  # AccountError é ValueError
                        api.set_default_account("acc-inexistente")
            finally:
                real.stop()
                fake.stop()


TESTS_DIR = Path(__file__).parent


class HygieneTest(unittest.TestCase):
    """Garantias estáticas da suíte: nada de chaveiro real, home real, porta fixa ou sleep longo."""

    def files(self):
        return [p for p in sorted(TESTS_DIR.glob("*.py")) if p.name != Path(__file__).name]

    def test_service_builders_always_get_keyring_disabled_or_fake(self):
        offenders = []
        for p in self.files():
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                    if name in ("build_service", "create_secret_store", "SoftphoneService", "KeyringSecretStore"):
                        kws = {k.arg for k in node.keywords}
                        if name in ("build_service", "create_secret_store", "SoftphoneService") and "keyring_module" not in kws \
                                and not any(k.arg is None for k in node.keywords):
                            # ServiceCase.build injeta keyring_module=False por setdefault (helpers.py): é a única exceção
                            if p.name != "helpers.py":
                                offenders.append(f"{p.name}:{node.lineno} {name}() sem keyring_module")
        self.assertEqual(offenders, [])

    def test_no_real_keyring_import_in_tests(self):
        for p in self.files():
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"^\s*(import keyring|from keyring)", text, re.M), p.name)

    def test_files_that_open_sockets_never_bind_literal_ports(self):
        pat = re.compile(r"\.bind\(\([^)]*,\s*(?!0\)|self\.|p\)|port\)|base|lo\b|hi\b)[^)]*\d{4,5}\)\)")
        for p in self.files():
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                self.assertIsNone(pat.search(line), f"{p.name}:{i}: {line.strip()}")

    def test_no_use_of_real_home_defaults(self):
        for p in self.files():
            if p.name == "test_config.py":  # testa o padrão de app_home() com SOFTPHONE_HOME/Path.home em mock
                continue
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"(build_service|app_home|FileSecretStore|ConfigStore)\(\s*(None|\))", line):
                    self.fail(f"{p.name}:{i}: construtor sem home explícito: {line.strip()}")

    def test_waits_use_helpers_not_long_sleeps(self):
        long_sleep = re.compile(r"time\.sleep\(\s*([1-9]\d*(\.\d+)?|0?\.[5-9]\d*)\s*\)")
        offenders = []
        for p in self.files():
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                m = long_sleep.search(line)
                if m and float(m.group(1)) > 1.2:
                    offenders.append(f"{p.name}:{i}: {line.strip()}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
