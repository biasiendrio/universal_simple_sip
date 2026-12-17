"""Campo ``Account.ws_url``: validação, aviso de ws://, strip no set_account, persistência e compatibilidade."""

from __future__ import annotations

import json
import unittest

from softphone.config.models import Account, NETWORK_FIELDS, account_warnings, validate_account
from softphone.config.store import ConfigStore, account_from_dict, account_to_dict
from softphone.core.api import AccountError
from tests.helpers import ServiceCase, TmpHomeCase, make_account

MSG = "O endereço WebSocket deve começar com ws:// ou wss:// e ter o servidor, por exemplo wss://pbx.exemplo.com:8089/ws."


def acc(**kw) -> Account:
    return make_account(**kw)


class ValidateTest(unittest.TestCase):
    def test_empty_is_valid_and_default(self):
        self.assertEqual(Account().ws_url, "")
        self.assertEqual(validate_account(acc(ws_url=""), []), [])

    def test_valid_urls(self):
        for u in ("wss://pbx.exemplo.com:8089/ws", "ws://10.0.0.1:8088/ws", "WSS://h", "  wss://h/ws  ",
                  "wss://h:65535/x?a=b", "wss://[::1]:8089/ws"):
            with self.subTest(u=u):
                self.assertEqual(validate_account(acc(ws_url=u), []), [])

    def test_invalid_urls_use_exact_message(self):
        for u in ("pbx.com", "http://pbx.com/ws", "sip:x@y", "wss://", "wss://u:p@h/ws", "wss://h/ws#frag",
                  "wss://h:0/ws", "wss://h:65536/ws", "wss://h:x/ws", "wss://h w/ws", "wss://h/ws\n", "wss://h/\x00",
                  "wss://" + "a" * 2050):
            with self.subTest(u=u):
                errs = validate_account(acc(ws_url=u), [])
                if u == "wss://h/ws\n":  # espaço em branco nas pontas é removido, como o set_account faz
                    self.assertEqual(errs, [])
                else:
                    self.assertEqual(errs, [MSG])

    def test_non_string_is_rejected_without_crash(self):
        self.assertEqual(validate_account(acc(ws_url=123), []), [MSG])  # type: ignore[arg-type]

    def test_domain_still_required(self):
        errs = validate_account(acc(domain="", server="", ws_url="wss://h/ws"), [])
        self.assertTrue(errs)  # o WebSocket não substitui o domínio

    def test_in_network_fields_at_end(self):
        self.assertEqual(NETWORK_FIELDS[-1], "ws_url")


class WarningTest(unittest.TestCase):
    def test_ws_plain_warns(self):
        self.assertEqual(account_warnings(acc(ws_url="ws://h/ws")), ["ws:// não é criptografado. Prefira wss://."])
        self.assertEqual(account_warnings(acc(ws_url="  WS://h/ws ")), ["ws:// não é criptografado. Prefira wss://."])

    def test_no_warning_for_wss_empty_or_garbage(self):
        for u in ("", "wss://h/ws", "lixo"):
            self.assertEqual(account_warnings(acc(ws_url=u)), [])
        self.assertEqual(account_warnings(acc(ws_url=None)), [])  # type: ignore[arg-type]


class PersistenceTest(TmpHomeCase):
    def test_roundtrip_dict(self):
        a = acc(id="a1", ws_url="wss://h:8089/ws")
        self.assertEqual(account_to_dict(a)["ws_url"], "wss://h:8089/ws")
        self.assertEqual(account_from_dict(account_to_dict(a)).ws_url, "wss://h:8089/ws")

    def test_old_config_without_field_loads_empty(self):
        d = account_to_dict(acc(id="a1"))
        d.pop("ws_url")
        self.assertEqual(account_from_dict(d).ws_url, "")

    def test_wrong_type_in_file_does_not_crash_load(self):
        d = account_to_dict(acc(id="a1"))
        d["ws_url"] = 5
        try:
            a = account_from_dict(d)
        except Exception as exc:  # o contrato do store é ConfigError ou valor padrão
            from softphone.config.store import ConfigError
            self.assertIsInstance(exc, ConfigError)
        else:
            self.assertIsInstance(a.ws_url, str)

    def test_store_file_has_no_password_and_keeps_url(self):
        store = ConfigStore(self.home)
        s = store.load()
        s.accounts.append(acc(id="a1", ws_url="wss://h/ws", password="segredo"))
        store.save(s)
        raw = (self.home / "config.json").read_text()
        self.assertIn("wss://h/ws", raw)
        self.assertNotIn("segredo", raw)
        self.assertEqual(json.loads(raw)["accounts"][0]["ws_url"], "wss://h/ws")
        self.assertEqual(store.load().accounts[0].ws_url, "wss://h/ws")


class ServiceTest(ServiceCase):
    def test_set_account_strips_url(self):
        svc = self.build()
        aid = svc.set_account(acc(ws_url="  wss://h:8089/ws \t"))
        self.assertEqual(svc.get_account(aid).ws_url, "wss://h:8089/ws")

    def test_set_account_rejects_bad_url(self):
        svc = self.build()
        with self.assertRaises(AccountError) as cm:
            svc.set_account(acc(ws_url="http://h/ws"))
        self.assertIn("ws:// ou wss://", str(cm.exception))
        self.assertEqual(svc.list_accounts(), [])

    def test_ws_plain_does_not_block_saving(self):
        svc = self.build()
        aid = svc.set_account(acc(ws_url="ws://127.0.0.1:1/ws", enabled=False))
        self.assertEqual(svc.get_account(aid).ws_url, "ws://127.0.0.1:1/ws")


if __name__ == "__main__":
    unittest.main()
