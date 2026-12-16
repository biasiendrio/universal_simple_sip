"""Volume e mudo: configuração (clamp, tipos, migração, mudos nunca em disco) e API do serviço real e do dev_fake.

Sem Tk, sem rede externa. Os níveis do serviço real vivem em ``SoftphoneService._levels``; aqui só se usa a API pública,
exceto ``_persist`` (trocado por um espião para provar que ``commit=False`` e o mudo não gravam).
"""

from __future__ import annotations

import dataclasses
import json
import threading
import unittest
from unittest import mock

from softphone.config.models import AppSettings, AudioSettings, validate_app_settings
from softphone.config.store import ConfigError, ConfigStore, settings_from_dict, settings_to_dict
from softphone.core.api import AccountError
from softphone.core.events import AudioLevels, AudioLevelsChanged
from tests.helpers import ServiceCase, TmpHomeCase, drain, wait_until


def audio_dict(**kw) -> dict:
    return {"version": 2, "audio": kw}


class AudioSettingsModelTest(unittest.TestCase):
    def test_defaults(self):
        a = AudioSettings()
        self.assertEqual((a.output_volume, a.input_volume, a.output_muted, a.input_muted), (100, 100, False, False))

    def test_validate_accepts_range_edges(self):
        for v in (0, 1, 50, 100):
            self.assertEqual(validate_app_settings(AppSettings(audio=AudioSettings(output_volume=v, input_volume=v))), [])

    def test_validate_rejects_out_of_range_and_types(self):
        for bad in (-1, 101, 1000, True, False, 50.0, "50", None):
            for field in ("output_volume", "input_volume"):
                with self.subTest(field=field, bad=bad):
                    errs = validate_app_settings(AppSettings(audio=AudioSettings(**{field: bad})))
                    self.assertTrue(errs, f"{field}={bad!r} deveria ser recusado")

    def test_validate_rejects_non_bool_mute(self):
        for bad in (0, 1, "sim", None):
            for field in ("output_muted", "input_muted"):
                with self.subTest(field=field, bad=bad):
                    self.assertTrue(validate_app_settings(AppSettings(audio=AudioSettings(**{field: bad}))))

    def test_validate_accepts_bool_mute(self):
        self.assertEqual(validate_app_settings(AppSettings(audio=AudioSettings(output_muted=True, input_muted=True))), [])


class ConfigSerializationTest(unittest.TestCase):
    def test_old_config_without_new_fields_opens_with_defaults(self):
        s = settings_from_dict({"version": 2, "audio": {"backend": "auto", "ringtone": False}})
        self.assertEqual((s.audio.output_volume, s.audio.input_volume), (100, 100))
        self.assertEqual((s.audio.output_muted, s.audio.input_muted), (False, False))
        self.assertFalse(s.audio.ringtone)

    def test_config_without_audio_section(self):
        s = settings_from_dict({"version": 2})
        self.assertEqual(s.audio, AudioSettings())

    def test_volume_roundtrip(self):
        s = AppSettings(audio=AudioSettings(output_volume=35, input_volume=0))
        r = settings_from_dict(settings_to_dict(s))
        self.assertEqual((r.audio.output_volume, r.audio.input_volume), (35, 0))

    def test_out_of_range_is_clamped_not_rejected(self):
        s = settings_from_dict(audio_dict(output_volume=250, input_volume=-40))
        self.assertEqual((s.audio.output_volume, s.audio.input_volume), (100, 0))

    def test_wrong_type_is_config_error(self):
        for field, bad in (("output_volume", "50"), ("input_volume", 50.5), ("output_volume", True), ("input_volume", [50]),
                           ("output_muted", "yes"), ("input_muted", 1), ("output_muted", 0)):
            with self.subTest(field=field, bad=bad):
                with self.assertRaises(ConfigError):
                    settings_from_dict(audio_dict(**{field: bad}))

    def test_null_means_default(self):
        s = settings_from_dict(audio_dict(output_volume=None, input_volume=None))
        self.assertEqual((s.audio.output_volume, s.audio.input_volume), (100, 100))

    def test_mutes_never_serialized_as_true(self):
        s = AppSettings(audio=AudioSettings(output_muted=True, input_muted=True, output_volume=40))
        d = settings_to_dict(s)
        self.assertEqual((d["audio"]["output_muted"], d["audio"]["input_muted"]), (False, False))
        self.assertEqual(d["audio"]["output_volume"], 40)
        self.assertTrue(s.audio.output_muted and s.audio.input_muted, "serializar não pode alterar o objeto em memória")

    def test_mutes_in_file_are_ignored_on_load(self):
        s = settings_from_dict(audio_dict(output_muted=True, input_muted=True, output_volume=20))
        self.assertEqual((s.audio.output_muted, s.audio.input_muted, s.audio.output_volume), (False, False, 20))

    def test_unknown_audio_keys_ignored(self):
        s = settings_from_dict(audio_dict(output_volume=10, balance=3))
        self.assertEqual(s.audio.output_volume, 10)


class ConfigStoreMuteTest(TmpHomeCase):
    def test_file_on_disk_never_holds_mute_true(self):
        store = ConfigStore(self.home)
        store.save(AppSettings(audio=AudioSettings(output_muted=True, input_muted=True, input_volume=64)))
        raw = json.loads(store.path.read_text())
        self.assertIs(raw["audio"]["output_muted"], False)
        self.assertIs(raw["audio"]["input_muted"], False)
        loaded = store.load()
        self.assertEqual((loaded.audio.input_volume, loaded.audio.input_muted), (64, False))


class _ApiContract:
    """Contrato de ``get_audio_levels``/``set_volume``/``set_muted``; vale para o serviço real e para o dev_fake."""

    def make_api(self):  # pragma: no cover
        raise NotImplementedError

    def setUp(self):
        super().setUp()
        self.api = self.make_api()

    def events(self):
        return [e for e in drain(self.api.events) if isinstance(e, AudioLevelsChanged)]

    def test_initial_levels(self):
        self.assertEqual(self.api.get_audio_levels(), AudioLevels(100, 100, False, False))
        self.assertIsInstance(self.api.get_audio_levels(), AudioLevels)

    def test_levels_snapshot_is_immutable(self):
        lv = self.api.get_audio_levels()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            lv.output_volume = 1  # type: ignore[misc]
        self.api.set_volume("output", 10)
        self.assertEqual(lv.output_volume, 100, "o instantâneo antigo não muda")

    def test_event_only_when_value_changes(self):
        drain(self.api.events)
        self.api.set_volume("output", 60)
        evs = self.events()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].levels, AudioLevels(60, 100, False, False))
        self.api.set_volume("output", 60)  # igual: nada
        self.assertEqual(self.events(), [])
        self.api.set_volume("output", 60, commit=False)
        self.assertEqual(self.events(), [])

    def test_mute_event_only_when_changes(self):
        drain(self.api.events)
        self.api.set_muted("input", True)
        self.api.set_muted("input", True)
        evs = self.events()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].levels, AudioLevels(100, 100, False, True))
        self.api.set_muted("input", False)
        self.assertEqual(len(self.events()), 1)
        self.api.set_muted("input", False)
        self.assertEqual(self.events(), [])

    def test_directions_are_independent(self):
        self.api.set_volume("input", 20)
        self.api.set_muted("output", True)
        self.assertEqual(self.api.get_audio_levels(), AudioLevels(100, 20, True, False))
        self.api.set_volume("output", 70)
        self.api.set_muted("input", True)
        self.assertEqual(self.api.get_audio_levels(), AudioLevels(70, 20, True, True))

    def test_mute_does_not_change_stored_volume(self):
        self.api.set_volume("output", 45)
        self.api.set_muted("output", True)
        self.assertEqual(self.api.get_audio_levels().output_volume, 45)
        self.api.set_muted("output", False)
        self.assertEqual(self.api.get_audio_levels().output_volume, 45)

    def test_volume_edges_accepted(self):
        for v in (0, 100):
            self.api.set_volume("input", v)
            self.assertEqual(self.api.get_audio_levels().input_volume, v)

    def test_invalid_direction_is_account_error_and_no_state_change(self):
        before = self.api.get_audio_levels()
        drain(self.api.events)
        for bad in ("both", "", "Output", None, 1):
            with self.subTest(direction=bad):
                with self.assertRaises(AccountError):
                    self.api.set_volume(bad, 50)
                with self.assertRaises(AccountError):
                    self.api.set_muted(bad, True)
        self.assertEqual(self.api.get_audio_levels(), before)
        self.assertEqual(self.events(), [])

    def test_invalid_percent_is_account_error(self):
        before = self.api.get_audio_levels()
        for bad in (-1, 101, 500, 50.0, 12.5, "50", None, True, False):
            with self.subTest(percent=bad):
                with self.assertRaises(AccountError):
                    self.api.set_volume("output", bad)
        self.assertEqual(self.api.get_audio_levels(), before)
        self.assertEqual(self.events(), [])

    def test_invalid_on_is_account_error(self):
        for bad in (1, 0, "true", None, [True]):
            with self.subTest(on=bad):
                with self.assertRaises(AccountError):
                    self.api.set_muted("output", bad)
        self.assertEqual(self.api.get_audio_levels(), AudioLevels())

    def test_thread_safe_concurrent_updates(self):
        def work(d, base):
            for i in range(50):
                self.api.set_volume(d, (base + i) % 101, commit=False)
                self.api.set_muted(d, i % 2 == 0)

        ts = [threading.Thread(target=work, args=(d, b)) for d, b in (("output", 3), ("input", 7))]
        [t.start() for t in ts]
        [t.join(5) for t in ts]
        lv = self.api.get_audio_levels()
        self.assertTrue(0 <= lv.output_volume <= 100 and 0 <= lv.input_volume <= 100)


class FakeApiContractTest(_ApiContract, unittest.TestCase):
    def make_api(self):
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=20.0, autoplay=False)
        self.addCleanup(api.stop)
        return api


class RealApiContractTest(_ApiContract, ServiceCase):
    def make_api(self):
        svc = self.build()
        svc.start()
        return svc


class RealServicePersistenceTest(ServiceCase):
    def setUp(self):
        super().setUp()
        self.svc = self.build()
        self.svc.start()
        self.persist = mock.Mock(wraps=self.svc._persist)
        self.svc._persist = self.persist  # _post(self._persist) resolve o atributo na hora da chamada

    def flush(self):
        """Espera o reator esvaziar o que já foi postado (fila FIFO)."""
        done = threading.Event()
        self.svc._post(done.set)
        self.assertTrue(done.wait(3))

    def disk(self) -> dict:
        return json.loads(ConfigStore(self.home).path.read_text())

    def test_commit_true_persists_volume_to_disk(self):
        self.svc.set_volume("output", 42)
        wait_until(lambda: self.persist.called)
        self.flush()
        self.assertEqual(self.disk()["audio"]["output_volume"], 42)

    def test_commit_false_does_not_write(self):
        for v in (90, 80, 70, 60):
            self.svc.set_volume("input", v, commit=False)
        self.flush()
        self.persist.assert_not_called()
        self.assertEqual(self.svc.get_audio_levels().input_volume, 60, "o nível vale na hora, só a gravação espera")
        self.assertEqual(self.svc.get_app_settings().audio.input_volume, 60)

    def test_drag_then_release_with_same_value_still_persists(self):
        self.svc.set_volume("input", 55, commit=False)
        self.flush()
        self.persist.assert_not_called()
        self.svc.set_volume("input", 55, commit=True)  # soltar o slider no mesmo valor do último passo
        wait_until(lambda: self.persist.called)
        self.flush()
        self.assertEqual(self.disk()["audio"]["input_volume"], 55)

    def test_commit_same_value_without_pending_drag_does_not_rewrite(self):
        self.svc.set_volume("input", 100, commit=True)
        self.flush()
        self.persist.assert_not_called()

    def test_mute_never_persisted(self):
        self.svc.set_volume("output", 30)
        wait_until(lambda: self.persist.called)
        self.flush()
        self.persist.reset_mock()
        self.svc.set_muted("output", True)
        self.svc.set_muted("input", True)
        self.flush()
        self.persist.assert_not_called()
        self.svc.set_volume("input", 10)  # uma gravação qualquer depois do mudo
        wait_until(lambda: self.persist.called)
        self.flush()
        a = self.disk()["audio"]
        self.assertEqual((a["output_muted"], a["input_muted"]), (False, False))
        self.assertEqual((a["output_volume"], a["input_volume"]), (30, 10))

    def test_new_service_loads_volume_and_starts_unmuted(self):
        self.svc.set_volume("output", 25)
        self.svc.set_volume("input", 75)
        self.svc.set_muted("output", True)
        wait_until(lambda: self.persist.called)
        self.flush()
        self.svc.stop()
        svc2 = self.build()
        lv = svc2.get_audio_levels()
        self.assertEqual(lv, AudioLevels(25, 75, False, False))

    def test_service_loads_stored_volume_clamped_and_ignores_stored_mute(self):
        ConfigStore(self.home).path.write_text(json.dumps(audio_dict(output_volume=999, input_volume=12, output_muted=True)))
        svc2 = self.build(home=self.home)
        self.assertEqual(svc2.get_audio_levels(), AudioLevels(100, 12, False, False))

    def test_old_config_without_fields_opens_with_defaults(self):
        ConfigStore(self.home).path.write_text(json.dumps({"version": 2, "audio": {"backend": "auto"}}))
        svc2 = self.build(home=self.home)
        self.assertEqual(svc2.get_audio_levels(), AudioLevels())

    # ---- set_audio_settings / Configurações
    def test_set_audio_settings_preserves_levels_and_ignores_object_levels(self):
        self.svc.set_volume("output", 33)
        self.svc.set_volume("input", 66)
        self.svc.set_muted("input", True)
        self.svc.set_audio_settings(AudioSettings(backend="auto", ringtone=False))  # objeto "do zero": 100/100/sem mudo
        self.assertEqual(self.svc.get_audio_levels(), AudioLevels(33, 66, False, True))
        a = self.svc.get_audio_settings()
        self.assertEqual((a.output_volume, a.input_volume), (33, 66))
        self.assertFalse(a.ringtone)

    def test_set_audio_settings_with_garbage_levels_in_object_is_not_an_error(self):
        self.svc.set_volume("output", 33)
        self.svc.set_audio_settings(AudioSettings(output_volume=999, input_volume=-5, output_muted=True))
        self.assertEqual(self.svc.get_audio_levels(), AudioLevels(33, 100, False, False))

    def test_set_audio_settings_invalid_backend_still_error(self):
        with self.assertRaises(AccountError):
            self.svc.set_audio_settings(AudioSettings(backend="alsa-magica"))
        self.assertEqual(self.svc.get_audio_levels(), AudioLevels())

    def test_set_audio_settings_does_not_emit_levels_event(self):
        self.svc.set_volume("output", 33)
        drain(self.svc.events)
        self.svc.set_audio_settings(AudioSettings(ringtone=False))
        self.assertEqual([e for e in drain(self.svc.events) if isinstance(e, AudioLevelsChanged)], [])

    def test_saving_settings_dialog_sequence_does_not_change_levels(self):
        """Mesma sequência de ``SettingsDialog._save``: replace do audio atual + set_audio_settings + set_app_settings."""
        self.svc.set_volume("output", 18)
        self.svc.set_volume("input", 52)
        self.svc.set_muted("output", True)
        cur = self.svc.get_app_settings()
        audio = dataclasses.replace(cur.audio, backend="auto", ringtone=False)
        self.svc.set_audio_settings(audio)
        cur = self.svc.get_app_settings()
        self.svc.set_app_settings(dataclasses.replace(cur, audio=audio, max_calls=4))
        self.assertEqual(self.svc.get_audio_levels(), AudioLevels(18, 52, True, False))
        self.flush()
        self.assertEqual(self.svc.get_app_settings().audio.output_volume, 18)

    def test_set_app_settings_with_stale_audio_does_not_reset_levels(self):
        self.svc.set_volume("output", 18)
        stale = dataclasses.replace(self.svc.get_app_settings(), audio=AudioSettings())  # volume 100 "de fábrica"
        self.svc.set_app_settings(stale)
        self.flush()
        self.assertEqual(self.svc.get_audio_levels().output_volume, 18)
        self.assertEqual(self.svc.get_app_settings().audio.output_volume, 18)

    def test_get_audio_settings_returns_copy(self):
        a = self.svc.get_audio_settings()
        a.output_volume = 1
        self.assertEqual(self.svc.get_audio_settings().output_volume, 100)

    def test_levels_visible_to_new_calls_via_env(self):
        """O ambiente das chamadas lê sempre o instantâneo atual (a thread de mídia chama ``get_levels`` a cada tick)."""
        self.svc.set_volume("input", 20)
        self.svc.set_muted("output", True)
        self.assertEqual(self.svc.env.get_levels(), AudioLevels(100, 20, True, False))


if __name__ == "__main__":
    unittest.main()
