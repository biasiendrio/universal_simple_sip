"""SoundDeviceBackend com módulo ``sounddevice`` FALSO injetado (spec v2, §6.3 e §11.3).

Nenhum PortAudio real: ``FakeSD`` oferece ``query_devices``, ``default.device``, ``RawInputStream`` e
``RawOutputStream`` roteirizáveis (falhas por taxa/canais, callbacks acionados pelo teste).
"""

from __future__ import annotations

import struct
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from softphone.audio.base import FRAME_BYTES, SILENCE_FRAME, AudioError
from softphone.audio.sounddevice_backend import MAX_QUEUE_FRAMES, SoundDeviceBackend
from tests.helpers import wait_until

DEVICES = [
    {"name": "Mic USB", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000.0},
    {"name": "Placa", "max_input_channels": 2, "max_output_channels": 2, "default_samplerate": 44100.0},
    {"name": "Caixa", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0},
    {"name": "Placa", "max_input_channels": 2, "max_output_channels": 2, "default_samplerate": 44100.0},  # duplicado
]


def frame(v: int) -> bytes:
    return struct.pack("<160h", *([v] * 160))


class FakeStream:
    def __init__(self, kind, owner, **kw):
        self.kind = kind
        self.owner = owner
        self.kw = kw
        self.callback = kw["callback"]
        self.started = self.stopped = self.closed = False

    def start(self):
        rule = self.owner.reject_rule
        if rule and rule(self.kind, self.kw["samplerate"], self.kw["channels"]):
            raise OSError(f"Invalid sample rate/channels {self.kw['samplerate']}/{self.kw['channels']}")
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeSD:
    def __init__(self, devices=None, default=(1, 1), reject_rule=None):
        self.devices = DEVICES if devices is None else devices
        self.default = SimpleNamespace(device=default)
        self.reject_rule = reject_rule
        self.streams: list[FakeStream] = []
        self.queries: list[tuple] = []

    def query_devices(self, device=None, kind=None):
        self.queries.append((device, kind))
        if device is None and kind is None:
            return list(self.devices)
        if device is None:  # como o sounddevice real: dispositivo padrão do tipo
            idx = self.default.device[0 if kind == "input" else 1]
            return self.devices[idx]
        return self.devices[device]

    def RawInputStream(self, **kw):
        s = FakeStream("input", self, **kw)
        self.streams.append(s)
        return s

    def RawOutputStream(self, **kw):
        s = FakeStream("output", self, **kw)
        self.streams.append(s)
        return s

    def of(self, kind):
        return [s for s in self.streams if s.kind == kind]


class AvailabilityTest(unittest.TestCase):
    def test_available_with_devices(self):
        b = SoundDeviceBackend(FakeSD())
        self.assertTrue(b.is_available())
        self.assertEqual(b.unavailable_reason, "")

    def test_no_devices(self):
        b = SoundDeviceBackend(FakeSD(devices=[]))
        self.assertFalse(b.is_available())
        self.assertIn("nenhum dispositivo", b.unavailable_reason)

    def test_query_error(self):
        class Bad(FakeSD):
            def query_devices(self, *a, **k):
                raise OSError("PortAudio error -9999")

        b = SoundDeviceBackend(Bad())
        self.assertFalse(b.is_available())
        self.assertIn("PortAudio", b.unavailable_reason)

    def test_module_missing_gives_install_hint(self):
        with mock.patch.dict(sys.modules, {"sounddevice": None}):
            b = SoundDeviceBackend()
            self.assertFalse(b.is_available())
        self.assertIn("pip install sounddevice", b.unavailable_reason)
        with self.assertRaises(AudioError):
            b.open_session(None, None)
        self.assertEqual(b.list_inputs(), [])
        b.start_ringtone()  # não levanta

    def test_portaudio_missing_oserror_hint(self):
        class Raising:
            def __getattr__(self, n):
                raise OSError("libportaudio.so not found")

        import builtins

        real = builtins.__import__

        def fake_import(name, *a, **k):
            if name == "sounddevice":
                raise OSError("PortAudio library not found")
            return real(name, *a, **k)

        with mock.patch("builtins.__import__", side_effect=fake_import):
            b = SoundDeviceBackend()
            self.assertFalse(b.is_available())
        self.assertIn("libportaudio2", b.unavailable_reason)


class DeviceListTest(unittest.TestCase):
    def test_inputs_filter_channels_dedupe_and_default(self):
        b = SoundDeviceBackend(FakeSD(default=(1, 2)))
        ins = b.list_inputs()
        self.assertEqual([d.id for d in ins], ["Mic USB", "Placa"])
        self.assertEqual([d.is_default for d in ins], [False, True])
        outs = b.list_outputs()
        self.assertEqual([d.id for d in outs], ["Placa", "Caixa"])
        self.assertEqual([d.is_default for d in outs], [False, True])

    def test_default_index_invalid(self):
        b = SoundDeviceBackend(FakeSD(default=(-1, None)))
        self.assertFalse(any(d.is_default for d in b.list_inputs()))

    def test_id_is_name_not_index(self):
        self.assertTrue(all(isinstance(d.id, str) and d.id == d.name for d in SoundDeviceBackend(FakeSD()).list_inputs()))

    def test_listing_failure_returns_empty_and_logs(self):
        logs = []

        class Bad(FakeSD):
            def query_devices(self, *a, **k):
                raise OSError("x")

        b = SoundDeviceBackend(Bad(), log=logs.append)
        self.assertEqual(b.list_inputs(), [])
        self.assertTrue(any("listar" in l for l in logs))


class SessionOpenTest(unittest.TestCase):
    def open(self, sd=None, **kw):
        sd = sd or FakeSD()
        logs = []
        b = SoundDeviceBackend(sd, log=logs.append)
        s = b.open_session(kw.get("i"), kw.get("o"))
        self.addCleanup(s.stop)
        return sd, s, logs

    def test_default_8k_mono(self):
        sd, s, logs = self.open()
        s.start()
        ins, outs = sd.of("input"), sd.of("output")
        self.assertEqual((len(ins), len(outs)), (1, 1))
        for st in (ins[0], outs[0]):
            self.assertEqual((st.kw["samplerate"], st.kw["channels"], st.kw["dtype"], st.kw["blocksize"], st.kw["device"]), (8000, 1, "int16", 160, None))
            self.assertTrue(st.started)
        self.assertEqual(logs, [])

    def test_names_resolved_to_indexes(self):
        sd, s, _ = self.open(i="Mic USB", o="Caixa")
        s.start()
        self.assertEqual(sd.of("input")[0].kw["device"], 0)
        self.assertEqual(sd.of("output")[0].kw["device"], 2)

    def test_missing_name_falls_to_default_with_log(self):
        sd, s, logs = self.open(i="Fantasma", o="Placa")
        s.start()
        self.assertIsNone(sd.of("input")[0].kw["device"])
        self.assertEqual(sd.of("output")[0].kw["device"], 1)
        self.assertTrue(any("Fantasma" in l and "não encontrado" in l for l in logs))

    def test_name_with_wrong_direction_not_resolved(self):
        sd, s, logs = self.open(i="Caixa")  # Caixa não tem entrada
        s.start()
        self.assertIsNone(sd.of("input")[0].kw["device"])

    def test_fallback_to_native_rate_with_resampler(self):
        sd, s, logs = self.open(sd=FakeSD(reject_rule=lambda k, r, c: r == 8000))
        s.start()
        self.assertEqual({st.kw["samplerate"] for st in sd.of("input") if st.started}, {44100})
        self.assertTrue(any("44100 Hz" in l for l in logs))
        self.assertEqual(len([st for st in sd.of("input") if st.closed]), 1)  # tentativa falha foi fechada

    def test_fallback_to_stereo(self):
        sd, s, logs = self.open(sd=FakeSD(reject_rule=lambda k, r, c: c == 1))
        s.start()
        started = [st for st in sd.streams if st.started]
        self.assertTrue(all(st.kw["channels"] == 2 for st in started))
        self.assertTrue(all(st.kw["samplerate"] == 8000 for st in started))

    def test_all_attempts_fail_raises_audio_error_and_closes(self):
        sd = FakeSD(reject_rule=lambda k, r, c: True)
        b = SoundDeviceBackend(sd, log=lambda m: None)
        s = b.open_session(None, None)
        with self.assertRaises(AudioError) as cm:
            s.start()
        self.assertIn("output", str(cm.exception))
        self.assertTrue(all(st.closed for st in sd.streams))
        self.assertFalse(any(st.started for st in sd.streams))

    def test_input_open_failure_closes_output(self):
        sd = FakeSD(reject_rule=lambda k, r, c: k == "input")
        b = SoundDeviceBackend(sd, log=lambda m: None)
        s = b.open_session(None, None)
        with self.assertRaises(AudioError):
            s.start()
        out = sd.of("output")[0]
        self.assertTrue(out.stopped and out.closed)

    def test_start_idempotent_and_stop_closes(self):
        sd, s, _ = self.open()
        s.start()
        s.start()
        self.assertEqual(len(sd.streams), 2)
        s.stop()
        s.stop()
        self.assertTrue(all(st.stopped and st.closed for st in sd.streams))


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.sd = FakeSD()
        self.b = SoundDeviceBackend(self.sd, log=lambda m: None)
        self.s = self.b.open_session(None, None)
        self.s.start()
        self.addCleanup(self.s.stop)
        self.inp = self.sd.of("input")[0]
        self.out = self.sd.of("output")[0]

    def test_callback_data_comes_out_of_read_frame(self):
        self.inp.callback(frame(5), 160, None, None)
        self.assertEqual(self.s.read_frame(), frame(5))

    def test_read_without_data_returns_silence_quickly(self):
        import time

        t0 = time.monotonic()
        self.assertEqual(self.s.read_frame(), SILENCE_FRAME)
        self.assertLess(time.monotonic() - t0, 0.3)

    def test_partial_blocks_accumulate_to_frames(self):
        f = frame(9)
        self.inp.callback(f[:100], 50, None, None)
        self.inp.callback(f[100:], 110, None, None)
        self.assertEqual(self.s.read_frame(), f)

    def test_overflow_keeps_most_recent_5_frames(self):
        for v in range(1, 10):
            self.inp.callback(frame(v), 160, None, None)
        got = [struct.unpack("<h", self.s.read_frame()[:2])[0] for _ in range(MAX_QUEUE_FRAMES)]
        self.assertEqual(got, [5, 6, 7, 8, 9])

    def test_mute_returns_silence_but_consumes(self):
        self.inp.callback(frame(3), 160, None, None)
        self.s.muted = True
        self.assertEqual(self.s.read_frame(), SILENCE_FRAME)
        self.s.muted = False
        self.assertEqual(self.s.read_frame(), SILENCE_FRAME)

    def test_read_unblocks_on_stop(self):
        out = []
        t = threading.Thread(target=lambda: out.append(self.s.read_frame()))
        t.start()
        self.s.stop()
        t.join(1)
        self.assertFalse(t.is_alive())


class PlaybackTest(unittest.TestCase):
    def setUp(self):
        self.sd = FakeSD()
        self.s = SoundDeviceBackend(self.sd, log=lambda m: None).open_session(None, None)
        self.s.start()
        self.addCleanup(self.s.stop)
        self.out = self.sd.of("output")[0]

    def play(self, n=320):
        buf = bytearray(b"\xaa" * n)
        self.out.callback(buf, n // 2, None, None)
        return bytes(buf)

    def test_written_frame_is_played_in_order(self):
        self.s.write_frame(frame(1))
        self.s.write_frame(frame(2))
        self.assertEqual(self.play(), frame(1))
        self.assertEqual(self.play(), frame(2))

    def test_underrun_plays_silence(self):
        self.assertEqual(self.play(), bytes(320))
        self.s.write_frame(frame(1)[:200])
        self.assertEqual(self.play()[:200], frame(1)[:200])

    def test_queue_limited_to_5_frames_drops_oldest(self):
        for v in range(1, 10):
            self.s.write_frame(frame(v))
        got = [struct.unpack("<h", self.play()[:2])[0] for _ in range(MAX_QUEUE_FRAMES)]
        self.assertEqual(got, [5, 6, 7, 8, 9])
        self.assertEqual(self.play(), bytes(320))

    def test_short_and_long_frames_fitted(self):
        self.s.write_frame(b"\x01\x00" * 10)
        self.assertEqual(self.play()[:4], b"\x01\x00\x01\x00")
        self.s.write_frame(bytes(2000))
        self.assertEqual(len(self.play(640)), 640)

    def test_write_before_start_is_ignored(self):
        s = SoundDeviceBackend(FakeSD(), log=lambda m: None).open_session(None, None)
        s.write_frame(frame(1))  # sem levantar

    def test_resampled_playback_size(self):
        sd = FakeSD(reject_rule=lambda k, r, c: r == 8000)
        s = SoundDeviceBackend(sd, log=lambda m: None).open_session(None, None)
        s.start()
        self.addCleanup(s.stop)
        out = sd.of("output")[-1]
        self.assertEqual(out.kw["samplerate"], 44100)
        for _ in range(3):
            s.write_frame(frame(1000))
        n = 882 * 2
        buf = bytearray(n)
        out.callback(buf, 882, None, None)
        samples = struct.unpack(f"<{882}h", bytes(buf))
        self.assertTrue(any(abs(x - 1000) < 50 for x in samples))

    def test_stereo_playback_duplicates_channels(self):
        sd = FakeSD(reject_rule=lambda k, r, c: c == 1)
        s = SoundDeviceBackend(sd, log=lambda m: None).open_session(None, None)
        s.start()
        self.addCleanup(s.stop)
        out = sd.of("output")[-1]
        s.write_frame(frame(7))
        buf = bytearray(640)
        out.callback(buf, 160, None, None)
        v = struct.unpack("<4h", bytes(buf[:8]))
        self.assertEqual(v, (7, 7, 7, 7))

    def test_stereo_capture_mixed_to_mono(self):
        sd = FakeSD(reject_rule=lambda k, r, c: c == 1)
        s = SoundDeviceBackend(sd, log=lambda m: None).open_session(None, None)
        s.start()
        self.addCleanup(s.stop)
        inp = sd.of("input")[-1]
        inp.callback(struct.pack("<320h", *([100, 300] * 160)), 160, None, None)
        self.assertEqual(struct.unpack("<2h", s.read_frame()[:4]), (200, 200))


class RingtoneTest(unittest.TestCase):
    def test_ringtone_opens_output_plays_and_closes(self):
        sd = FakeSD()
        b = SoundDeviceBackend(sd, log=lambda m: None)
        b.start_ringtone("Caixa", "ring")
        out = sd.of("output")[0]
        self.assertEqual(out.kw["device"], 2)
        self.assertTrue(out.started)
        wait_until(lambda: self._has_audio(out))
        b.stop_ringtone()
        self.assertTrue(out.closed)
        b.stop_ringtone()

    @staticmethod
    def _has_audio(out):
        buf = bytearray(320)
        out.callback(buf, 160, None, None)
        return any(buf)

    def test_new_ringtone_replaces_old(self):
        sd = FakeSD()
        b = SoundDeviceBackend(sd, log=lambda m: None)
        b.start_ringtone(None, "ring")
        b.start_ringtone(None, "ringback")
        self.assertTrue(sd.of("output")[0].closed)
        self.assertFalse(sd.of("output")[1].closed)
        b.stop_ringtone()

    def test_open_failure_is_logged_not_raised(self):
        logs = []
        sd = FakeSD(reject_rule=lambda k, r, c: True)
        b = SoundDeviceBackend(sd, log=logs.append)
        b.start_ringtone(None, "ring")
        self.assertTrue(any("toque" in l for l in logs))
        self.assertTrue(all(st.closed for st in sd.streams))


if __name__ == "__main__":
    unittest.main()
