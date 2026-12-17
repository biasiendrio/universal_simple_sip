"""Testes de contrato da Fase 0 (spec v2, §3, §8, §11.3). Sem rede, áudio ou DISPLAY."""

from __future__ import annotations

import dataclasses
import inspect
import unittest

from softphone.config.models import (
    DEFAULT_MAX_CALLS,
    NETWORK_FIELDS,
    Account,
    AppSettings,
    AudioSettings,
    new_account_id,
    validate_account,
    validate_app_settings,
)
from softphone.config.secrets import SecretStorageInfo, SecretStore, password_key
from softphone.core import api as api_mod
from softphone.core import events as ev
from softphone.core.api import AccountError, AccountStatus, SoftphoneAPI
from softphone.core.factory import build_service
from softphone.domain import call_fsm, registration_fsm
from softphone.domain.call_fsm import CallEvent
from softphone.domain.enums import (
    CallState,
    Direction,
    EndReason,
    InvalidTransition,
    RegState,
)
from softphone.domain.registration_fsm import RegEvent, backoff_delay


def names(enum_cls) -> set[str]:
    return {m.name for m in enum_cls}


def acc(**kw) -> Account:
    base = dict(id="acc-1", username="1001", domain="pbx.example.com")
    base.update(kw)
    return Account(**base)


class EnumsTest(unittest.TestCase):
    def test_reg_state(self):
        self.assertEqual(
            names(RegState),
            {"UNREGISTERED", "REGISTERING", "REGISTERED", "FAILED", "UNREGISTERING"},
        )

    def test_call_state(self):
        self.assertEqual(
            names(CallState),
            {"IDLE", "DIALING", "RINGING", "INCOMING", "ANSWERING", "CONNECTED", "HELD",
             "TERMINATING", "CANCELLING", "ENDED"},
        )

    def test_direction(self):
        self.assertEqual(names(Direction), {"IN", "OUT"})

    def test_end_reason(self):
        self.assertEqual(
            names(EndReason),
            {"LOCAL_HANGUP", "REMOTE_HANGUP", "CANCELLED", "REJECTED_LOCAL", "REJECTED_REMOTE",
             "BUSY", "MISSED", "TIMEOUT", "NETWORK_ERROR", "FAILED", "TRANSFERRED"},
        )

    def test_enums_are_str_with_name_as_value(self):
        for cls in (RegState, CallState, Direction, EndReason):
            for m in cls:
                self.assertIsInstance(m, str)
                self.assertEqual(m.value, m.name)

    def test_invalid_transition_is_exception(self):
        self.assertTrue(issubclass(InvalidTransition, Exception))


class EventsTest(unittest.TestCase):
    def test_registration_changed_defaults(self):
        e = ev.RegistrationChanged("acc-1", RegState.REGISTERED)
        self.assertEqual(e.account_id, "acc-1")
        self.assertIsNone(e.code)
        self.assertEqual(e.reason, "")
        self.assertEqual(e.path, "")
        self.assertEqual(e.path_note, "")

    def test_incoming_call_defaults(self):
        e = ev.IncomingCall("acc-1", "cid", "sip:a@b", "Ana", "1002")
        self.assertEqual(e.account_id, "acc-1")
        self.assertFalse(e.waiting)
        self.assertEqual(e.account_label, "")

    def test_call_state_changed_defaults(self):
        e = ev.CallStateChanged("acc-1", "cid", CallState.IDLE, Direction.OUT, "1002", "Ana")
        self.assertEqual(e.account_id, "acc-1")
        self.assertIsNone(e.connected_at)
        self.assertIsNone(e.end_reason)
        self.assertIsNone(e.code)
        self.assertEqual(e.reason, "")
        for flag in ("muted", "on_hold", "remote_hold", "is_active", "early_media"):
            self.assertIs(getattr(e, flag), False, flag)
        self.assertEqual(e.account_label, "")
        self.assertEqual(e.sip_call_id, "")

    def test_dtmf_defaults(self):
        e = ev.DtmfReceived("cid", "5")
        self.assertEqual(e.account_id, "")

    def test_misc_events(self):
        ev.AccountsChanged()
        ev.HistoryChanged()
        ev.ContactsChanged()
        a = ev.AudioFailure("falhou")
        self.assertIsNone(a.call_id)
        l = ev.LogLine("x")
        self.assertEqual(l.account_id, "")

    def test_all_frozen(self):
        samples = [
            ev.RegistrationChanged("a", RegState.FAILED),
            ev.AccountsChanged(),
            ev.IncomingCall("a", "c", "u", "n", "1"),
            ev.CallStateChanged("a", "c", CallState.IDLE, Direction.IN, "1", "n"),
            ev.DtmfReceived("c", "1"),
            ev.HistoryChanged(),
            ev.ContactsChanged(),
            ev.AudioFailure("m"),
            ev.LogLine("t"),
        ]
        for s in samples:
            self.assertTrue(dataclasses.is_dataclass(s))
            fields = dataclasses.fields(s)
            target = fields[0].name if fields else "novo_campo"
            with self.assertRaises(dataclasses.FrozenInstanceError, msg=type(s).__name__):
                setattr(s, target, "x")

    def test_new_fields_have_defaults(self):
        # Campos novos só com valor padrão: os obrigatórios são os do contrato original.
        required = {
            ev.RegistrationChanged: ["account_id", "state"],
            ev.IncomingCall: ["account_id", "call_id", "remote_uri", "remote_name", "remote_number"],
            ev.CallStateChanged: ["account_id", "call_id", "state", "direction",
                                  "remote_number", "remote_name"],
            ev.DtmfReceived: ["call_id", "digit"],
            ev.AudioFailure: ["message"],
            ev.LogLine: ["text"],
        }
        for cls, req in required.items():
            got = [f.name for f in dataclasses.fields(cls)
                   if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING]
            self.assertEqual(got, req, cls.__name__)


class ApiTest(unittest.TestCase):
    def test_account_error_is_value_error(self):
        self.assertTrue(issubclass(AccountError, ValueError))

    def test_account_status(self):
        s = AccountStatus("acc-1", RegState.REGISTERED, 200, "OK", True, False, 0)
        self.assertEqual(s.active_calls, 0)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            s.state = RegState.FAILED
        self.assertEqual(
            [f.name for f in dataclasses.fields(AccountStatus)],
            ["account_id", "state", "code", "reason", "has_password", "is_default", "active_calls", "path", "path_note"],
        )

    def test_secret_storage_info_reexported(self):
        self.assertIs(api_mod.SecretStorageInfo, SecretStorageInfo)

    def test_protocol_methods(self):
        expected = {
            "start", "stop", "list_accounts", "get_account", "set_account", "remove_account",
            "set_default_account", "get_default_account_id", "get_account_statuses", "register",
            "unregister", "call", "answer", "reject", "hangup", "hangup_all", "set_mute",
            "set_hold", "switch_to", "send_dtmf", "list_calls", "get_audio_settings",
            "set_audio_settings", "list_audio_devices", "get_active_audio_backend",
            "get_app_settings", "set_app_settings", "get_secret_storage_info", "set_sip_trace",
            "get_sip_trace_path", "get_sip_trace_buffer",
        }
        present = {n for n, v in vars(SoftphoneAPI).items() if inspect.isfunction(v)}
        self.assertTrue(expected <= present, expected - present)

    def test_protocol_signatures(self):
        sig = inspect.signature
        self.assertEqual(list(sig(SoftphoneAPI.call).parameters), ["self", "number", "account_id"])
        self.assertIsNone(sig(SoftphoneAPI.call).parameters["account_id"].default)
        self.assertEqual(list(sig(SoftphoneAPI.reject).parameters), ["self", "call_id", "code"])
        self.assertIsNone(sig(SoftphoneAPI.reject).parameters["code"].default)
        self.assertEqual(list(sig(SoftphoneAPI.register).parameters), ["self", "account_id"])
        self.assertEqual(list(sig(SoftphoneAPI.unregister).parameters), ["self", "account_id"])
        self.assertEqual(list(sig(SoftphoneAPI.set_mute).parameters), ["self", "call_id", "on"])
        self.assertEqual(list(sig(SoftphoneAPI.set_hold).parameters), ["self", "call_id", "on"])
        self.assertEqual(list(sig(SoftphoneAPI.send_dtmf).parameters), ["self", "call_id", "digit"])

    def test_protocol_attribute_annotations(self):
        ann = SoftphoneAPI.__annotations__
        for k in ("events", "history", "contacts"):
            self.assertIn(k, ann)
        self.assertIn("Queue", str(ann["events"]))


class AccountModelTest(unittest.TestCase):
    def test_defaults(self):
        a = Account()
        self.assertEqual(a.id, "")
        self.assertIsNone(a.password)
        self.assertEqual(a.port, 5060)
        self.assertEqual(a.transport, "UDP")
        self.assertEqual(a.register_expires, 300)
        self.assertTrue(a.enabled)
        self.assertEqual(a.local_port, 0)
        self.assertEqual(a.keepalive_s, 30)
        self.assertIsNone(a.auth_user)
        self.assertEqual(a.server, "")

    def test_id_stable_when_given(self):
        a = Account(id="acc-xyz", username="u", domain="d")
        self.assertEqual(a.id, "acc-xyz")
        b = dataclasses.replace(a, label="Outro")
        self.assertEqual(b.id, "acc-xyz")

    def test_network_fields(self):
        self.assertEqual(
            NETWORK_FIELDS,
            ("username", "auth_user", "domain", "server", "port", "transport", "local_port", "enabled", "ws_url"),
        )
        names_ = {f.name for f in dataclasses.fields(Account)}
        self.assertTrue(set(NETWORK_FIELDS) <= names_)

    def test_new_account_id(self):
        ids = {new_account_id() for _ in range(200)}
        self.assertEqual(len(ids), 200)
        for i in ids:
            self.assertRegex(i, r"^acc-[0-9a-f]{8}$")


class ValidateAccountTest(unittest.TestCase):
    def test_valid_minimal(self):
        self.assertEqual(validate_account(acc(), []), [])

    def test_valid_with_server_only(self):
        self.assertEqual(validate_account(acc(domain="", server="10.0.0.1"), []), [])

    def test_missing_username(self):
        self.assertTrue(validate_account(acc(username=""), []))
        self.assertTrue(validate_account(acc(username="   "), []))

    def test_missing_domain_and_server(self):
        self.assertTrue(validate_account(acc(domain="", server=""), []))
        self.assertTrue(validate_account(acc(domain="  ", server="  "), []))

    def test_port_bounds(self):
        for p in (0, -1, 65536, 100000):
            self.assertTrue(validate_account(acc(port=p), []), p)
        for p in (1, 5060, 65535):
            self.assertEqual(validate_account(acc(port=p), []), [], p)

    def test_port_wrong_type(self):
        self.assertTrue(validate_account(acc(port="5060"), []))
        self.assertTrue(validate_account(acc(port=True), []))

    def test_register_expires_bounds(self):
        for v in (0, 29, 3601):
            self.assertTrue(validate_account(acc(register_expires=v), []), v)
        for v in (30, 300, 3600):
            self.assertEqual(validate_account(acc(register_expires=v), []), [], v)

    def test_local_port_rules(self):
        for v in (1, 1023, 65536, -5):
            self.assertTrue(validate_account(acc(local_port=v), []), v)
        for v in (0, 1024, 5070, 65535):
            self.assertEqual(validate_account(acc(local_port=v), []), [], v)

    def test_local_port_duplicate(self):
        other = acc(id="acc-2", username="2002", local_port=5070)
        self.assertTrue(validate_account(acc(local_port=5070), [other]))
        self.assertEqual(validate_account(acc(local_port=5071), [other]), [])

    def test_local_port_zero_not_duplicate(self):
        other = acc(id="acc-2", username="2002", local_port=0)
        self.assertEqual(validate_account(acc(local_port=0), [other]), [])

    def test_transport_only_udp(self):
        self.assertEqual(validate_account(acc(transport="UDP"), []), [])
        for t in ("TCP", "TLS", "udp", ""):
            self.assertTrue(validate_account(acc(transport=t), []), t)

    def test_duplicate_username_domain(self):
        other = acc(id="acc-2")
        self.assertTrue(validate_account(acc(id="acc-3"), [other]))

    def test_duplicate_case_insensitive(self):
        other = acc(id="acc-2", username="Ana", domain="PBX.example.com")
        self.assertTrue(validate_account(acc(id="acc-3", username="ana", domain="pbx.EXAMPLE.com"), [other]))

    def test_duplicate_ignores_self(self):
        self_acc = acc(id="acc-1")
        self.assertEqual(validate_account(acc(id="acc-1"), [self_acc]), [])

    def test_new_account_without_id_duplicates(self):
        other = acc(id="acc-2")
        self.assertTrue(validate_account(acc(id=""), [other]))

    def test_same_user_other_domain_ok(self):
        other = acc(id="acc-2", domain="outro.example.com")
        self.assertEqual(validate_account(acc(id="acc-3"), [other]), [])

    def test_duplicate_via_server_fallback(self):
        other = acc(id="acc-2", domain="", server="10.0.0.1")
        self.assertTrue(validate_account(acc(id="acc-3", domain="10.0.0.1"), [other]))

    def test_messages_are_strings_pt_br(self):
        errs = validate_account(acc(username="", port=0, transport="TCP"), [])
        self.assertGreaterEqual(len(errs), 3)
        self.assertTrue(all(isinstance(e, str) and e for e in errs))


class AppSettingsTest(unittest.TestCase):
    def test_defaults(self):
        s = AppSettings()
        self.assertEqual(s.max_calls, 4)
        self.assertEqual(DEFAULT_MAX_CALLS, 4)
        self.assertEqual(s.reject_code, 486)
        self.assertFalse(s.sip_trace)
        self.assertTrue(s.single_registration)
        self.assertEqual(s.accounts, [])
        self.assertIsNone(s.default_account_id)
        self.assertIsInstance(s.audio, AudioSettings)
        self.assertEqual(validate_app_settings(s), [])

    def test_instances_do_not_share_state(self):
        a, b = AppSettings(), AppSettings()
        a.accounts.append(Account())
        self.assertEqual(b.accounts, [])
        self.assertIsNot(a.audio, b.audio)

    def test_audio_defaults(self):
        a = AudioSettings()
        self.assertEqual(a.backend, "auto")
        self.assertIsNone(a.input_id)
        self.assertIsNone(a.output_id)
        self.assertTrue(a.ringtone)

    def test_max_calls_bounds(self):
        for v in (0, 9, -1, 100):
            self.assertTrue(validate_app_settings(AppSettings(max_calls=v)), v)
        for v in range(1, 9):
            self.assertEqual(validate_app_settings(AppSettings(max_calls=v)), [], v)

    def test_max_calls_wrong_type(self):
        self.assertTrue(validate_app_settings(AppSettings(max_calls=True)))
        self.assertTrue(validate_app_settings(AppSettings(max_calls="4")))

    def test_reject_code(self):
        for c in (486, 603):
            self.assertEqual(validate_app_settings(AppSettings(reject_code=c)), [], c)
        for c in (480, 404, 0, 200):
            self.assertTrue(validate_app_settings(AppSettings(reject_code=c)), c)

    def test_audio_backend(self):
        for b in ("auto", "sounddevice", "subprocess", "null"):
            self.assertEqual(
                validate_app_settings(AppSettings(audio=AudioSettings(backend=b))), [], b
            )
        for b in ("alsa", "", "AUTO"):
            self.assertTrue(
                validate_app_settings(AppSettings(audio=AudioSettings(backend=b))), b
            )


class SecretsTest(unittest.TestCase):
    def test_secret_storage_info(self):
        i = SecretStorageInfo("file", "/tmp/secrets.json", False)
        self.assertEqual((i.kind, i.location, i.encrypted), ("file", "/tmp/secrets.json", False))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            i.kind = "keyring"
        self.assertEqual(i, SecretStorageInfo("file", "/tmp/secrets.json", False))

    def test_password_key(self):
        self.assertEqual(password_key("acc-1"), "account/acc-1/password")

    def test_secret_store_abstract(self):
        with self.assertRaises(TypeError):
            SecretStore()  # type: ignore[abstract]


class BuildServiceTest(unittest.TestCase):
    def test_signature(self):
        p = inspect.signature(build_service).parameters
        self.assertEqual(
            list(p),
            ["home", "audio_backend", "transport_factory", "timers", "clock",
             "rtp_port_range", "sd_module", "keyring_module", "ws_transport_factory"],
        )
        self.assertEqual(p["home"].kind, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        self.assertIsNone(p["home"].default)
        for k in ("audio_backend", "transport_factory", "timers", "clock", "sd_module", "keyring_module",
                  "ws_transport_factory"):
            self.assertEqual(p[k].kind, inspect.Parameter.KEYWORD_ONLY, k)
            self.assertIsNone(p[k].default, k)
        self.assertEqual(p["rtp_port_range"].kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertEqual(p["rtp_port_range"].default, (40000, 40199))


class CallFsmTableTest(unittest.TestCase):
    S = CallState
    E = CallEvent

    def _expected(self):
        S, E = self.S, self.E
        rows = [
            (S.IDLE, E.DIAL, S.DIALING),
            (S.IDLE, E.INVITE_RECEIVED, S.INCOMING),
            (S.DIALING, E.RESP_180_183, S.RINGING),
            (S.DIALING, E.RESP_2XX, S.CONNECTED),
            (S.RINGING, E.RESP_2XX, S.CONNECTED),
            (S.DIALING, E.RESP_3XX_6XX, S.ENDED),
            (S.RINGING, E.RESP_3XX_6XX, S.ENDED),
            (S.DIALING, E.TIMEOUT, S.ENDED),
            (S.RINGING, E.TIMEOUT, S.ENDED),
            (S.DIALING, E.HANGUP, S.CANCELLING),
            (S.RINGING, E.HANGUP, S.CANCELLING),
            (S.CANCELLING, E.RESP_487, S.ENDED),
            (S.CANCELLING, E.TIMEOUT, S.ENDED),
            (S.CANCELLING, E.RESP_2XX, S.TERMINATING),
            (S.INCOMING, E.ANSWER, S.ANSWERING),
            (S.INCOMING, E.REJECT, S.ENDED),
            (S.INCOMING, E.HANGUP, S.ENDED),
            (S.INCOMING, E.CANCEL_RECEIVED, S.ENDED),
            (S.ANSWERING, E.ACK_RECEIVED, S.CONNECTED),
            (S.ANSWERING, E.HANGUP, S.TERMINATING),
            (S.ANSWERING, E.TIMEOUT_ACK, S.ENDED),
            (S.ANSWERING, E.BYE_RECEIVED, S.ENDED),
            (S.CONNECTED, E.HOLD, S.HELD),
            (S.HELD, E.UNHOLD, S.CONNECTED),
            (S.CONNECTED, E.UNHOLD, S.CONNECTED),
            (S.HELD, E.HOLD, S.HELD),
            (S.CONNECTED, E.HANGUP, S.TERMINATING),
            (S.HELD, E.HANGUP, S.TERMINATING),
            (S.CONNECTED, E.BYE_RECEIVED, S.ENDED),
            (S.HELD, E.BYE_RECEIVED, S.ENDED),
            (S.TERMINATING, E.RESP_2XX_BYE, S.ENDED),
            (S.TERMINATING, E.TIMEOUT, S.ENDED),
        ]
        return rows

    def test_every_spec_row(self):
        for state, event, new in self._expected():
            with self.subTest(state=state.name, event=event.name):
                self.assertEqual(call_fsm.transition(state, event), new)
                self.assertEqual(call_fsm.transition(state.value, event.value), new)

    def test_table_has_exactly_the_spec_rows(self):
        exp = {(s, e): n for s, e, n in self._expected()}
        self.assertEqual(call_fsm.TABLE, exp)

    def test_answering_hangup_is_terminating(self):
        self.assertEqual(call_fsm.transition(self.S.ANSWERING, self.E.HANGUP), self.S.TERMINATING)

    def test_hold_idempotent(self):
        S, E = self.S, self.E
        self.assertEqual(call_fsm.transition(S.HELD, E.HOLD), S.HELD)
        self.assertEqual(call_fsm.transition(S.CONNECTED, E.UNHOLD), S.CONNECTED)
        st = S.CONNECTED
        for _ in range(3):
            st = call_fsm.transition(st, E.HOLD)
            self.assertEqual(st, S.HELD)

    def test_ended_is_terminal_for_every_event(self):
        for e in CallEvent:
            self.assertEqual(call_fsm.transition(CallState.ENDED, e), CallState.ENDED, e)

    def test_every_other_pair_is_invalid(self):
        valid = set(call_fsm.TABLE)
        for s in CallState:
            if s is CallState.ENDED:
                continue
            for e in CallEvent:
                if (s, e) in valid:
                    continue
                with self.subTest(state=s.name, event=e.name):
                    with self.assertRaises(InvalidTransition):
                        call_fsm.transition(s, e)

    def test_specific_invalid_examples(self):
        S, E = self.S, self.E
        for s, e in [(S.IDLE, E.HANGUP), (S.INCOMING, E.HOLD), (S.RINGING, E.ANSWER),
                     (S.TERMINATING, E.HANGUP), (S.CANCELLING, E.HANGUP),
                     (S.ANSWERING, E.HOLD), (S.CONNECTED, E.DIAL), (S.HELD, E.ANSWER)]:
            with self.assertRaises(InvalidTransition, msg=f"{s}/{e}"):
                call_fsm.transition(s, e)

    def test_unknown_event(self):
        with self.assertRaises(InvalidTransition):
            call_fsm.transition(CallState.IDLE, "nao_existe")

    def test_happy_paths(self):
        S, E = self.S, self.E
        st = S.IDLE
        for e, exp in [(E.DIAL, S.DIALING), (E.RESP_180_183, S.RINGING), (E.RESP_2XX, S.CONNECTED),
                       (E.HOLD, S.HELD), (E.UNHOLD, S.CONNECTED), (E.HANGUP, S.TERMINATING),
                       (E.RESP_2XX_BYE, S.ENDED)]:
            st = call_fsm.transition(st, e)
            self.assertEqual(st, exp)


class RegFsmTableTest(unittest.TestCase):
    R = RegState
    E = RegEvent

    def _expected(self):
        R, E = self.R, self.E
        rows = [
            (R.UNREGISTERED, E.REGISTER, R.REGISTERING),
            (R.REGISTERING, E.RESP_401_407, R.REGISTERING),
            (R.REGISTERING, E.RESP_200, R.REGISTERED),
            (R.REGISTERING, E.RESP_401_407_REPEATED, R.FAILED),
            (R.REGISTERING, E.RESP_4XX_5XX, R.FAILED),
            (R.REGISTERING, E.TIMEOUT, R.FAILED),
            (R.REGISTERED, E.REFRESH_TIMER, R.REGISTERING),
            (R.REGISTERED, E.UNREGISTER, R.UNREGISTERING),
            (R.UNREGISTERING, E.RESP_200, R.UNREGISTERED),
            (R.UNREGISTERING, E.TIMEOUT, R.UNREGISTERED),
            (R.FAILED, E.REGISTER, R.REGISTERING),
            (R.FAILED, E.RETRY_TIMER, R.REGISTERING),
        ]
        rows += [(s, E.NETWORK_DOWN, R.FAILED) for s in RegState]
        return rows

    def test_every_spec_row(self):
        for s, e, n in self._expected():
            with self.subTest(state=s.name, event=e.name):
                self.assertEqual(registration_fsm.transition(s, e), n)
                self.assertEqual(registration_fsm.transition(s.value, e.value), n)

    def test_table_exact(self):
        self.assertEqual(registration_fsm.TABLE, {(s, e): n for s, e, n in self._expected()})

    def test_every_other_pair_is_invalid(self):
        valid = set(registration_fsm.TABLE)
        for s in RegState:
            for e in RegEvent:
                if (s, e) in valid:
                    continue
                with self.subTest(state=s.name, event=e.name):
                    with self.assertRaises(InvalidTransition):
                        registration_fsm.transition(s, e)

    def test_unknown_event(self):
        with self.assertRaises(InvalidTransition):
            registration_fsm.transition(RegState.UNREGISTERED, "xyz")

    def test_invalid_examples(self):
        R, E = self.R, self.E
        for s, e in [(R.UNREGISTERED, E.RESP_200), (R.REGISTERED, E.REGISTER),
                     (R.FAILED, E.UNREGISTER), (R.UNREGISTERED, E.UNREGISTER)]:
            with self.assertRaises(InvalidTransition):
                registration_fsm.transition(s, e)

    def test_backoff(self):
        self.assertEqual([backoff_delay(i) for i in range(8)], [5, 10, 20, 40, 80, 120, 120, 120])

    def test_backoff_cap_and_negative(self):
        self.assertEqual(backoff_delay(1000), 120)
        self.assertEqual(backoff_delay(-3), 5)
        for i in range(0, 50):
            self.assertLessEqual(backoff_delay(i), 120)
            self.assertGreaterEqual(backoff_delay(i), 5)


class ImportHygieneTest(unittest.TestCase):
    def test_domain_does_not_import_io(self):
        import ast
        import pathlib

        base = pathlib.Path(call_fsm.__file__).parent
        banned = {"socket", "threading", "tkinter", "sqlite3", "subprocess", "asyncio"}
        for f in base.glob("*.py"):
            tree = ast.parse(f.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    mods = [node.module.split(".")[0]]
                self.assertFalse(banned & set(mods), f"{f.name} importa {banned & set(mods)}")


if __name__ == "__main__":
    unittest.main()
