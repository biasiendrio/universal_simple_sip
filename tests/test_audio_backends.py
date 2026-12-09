"""Backends de áudio: Null, Loopback, WavFile, fábrica e SubprocessBackend com Popen falso (spec v2, §6 e §11.3).

Nenhum áudio real, nenhum processo externo: ``which``/``Popen``/``run`` são falsos.
"""

from __future__ import annotations

import io
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from softphone.audio import factory
from softphone.audio.base import FRAME_BYTES, SILENCE_FRAME, AudioBackend, AudioError, AudioSession
from softphone.audio.loopback_backend import LoopbackBackend
from softphone.audio.null_backend import NullBackend
from softphone.audio.subprocess_backend import MAX_QUEUE_FRAMES, SubprocessBackend
from softphone.audio.wav_backend import WavFileBackend
from tests.helpers import wait_until


def frame(v: int) -> bytes:
    return struct.pack("<160h", *([v] * 160))


class BaseContractTest(unittest.TestCase):
    def test_abstract_and_defaults(self):
        with self.assertRaises(TypeError):
            AudioBackend()  # type: ignore[abstract]
        with self.assertRaises(TypeError):
            AudioSession()  # type: ignore[abstract]
        nb = NullBackend()
        self.assertEqual(AudioBackend.start_ringtone(nb), None)  # padrão: no-op
        self.assertEqual(AudioBackend.stop_ringtone(nb), None)
        self.assertEqual(AudioBackend.unavailable_reason, "")

    def test_constants(self):
        self.assertEqual(FRAME_BYTES, 320)
        self.assertEqual(SILENCE_FRAME, bytes(320))


class NullBackendTest(unittest.TestCase):
    def test_basics(self):
        b = NullBackend(paced=False)
        self.assertTrue(b.is_available())
        self.assertEqual(b.name, "null")
        self.assertEqual([d.id for d in b.list_inputs()], ["null"])
        self.assertTrue(b.list_outputs()[0].is_default)
        s = b.open_session(None, None)
        s.start()
        self.assertEqual(s.read_frame(), SILENCE_FRAME)
        s.write_frame(frame(5))
        s.write_frame(frame(6))
        self.assertEqual(s.frames_written, 2)
        s.stop()
        self.assertTrue(s.started and s.stopped)

    def test_paced_read_takes_about_20ms(self):
        s = NullBackend().open_session(None, None)
        t0 = time.monotonic()
        for _ in range(6):
            s.read_frame()
        self.assertGreater(time.monotonic() - t0, 0.06)
        s.stop()

    def test_ringtone_records_kind(self):
        b = NullBackend()
        b.start_ringtone(None, "ringback")
        self.assertEqual(b.ringtone_kind, "ringback")
        b.start_ringtone(None, "ring")
        b.stop_ringtone()
        self.assertIsNone(b.ringtone_kind)
        self.assertEqual(b.ringtone_history, ["ringback", "ring"])


class LoopbackTest(unittest.TestCase):
    def test_write_comes_back_as_capture_in_order(self):
        b = LoopbackBackend()
        s = b.open_session("in", "out")
        s.start()
        for v in (1, 2, 3):
            s.write_frame(frame(v))
        self.assertEqual([s.read_frame()[:2] for _ in range(3)], [frame(v)[:2] for v in (1, 2, 3)])
        self.assertEqual(len(s.written), 3)
        self.assertEqual(b.all_written, s.written)
        self.assertEqual((s.input_id, s.output_id), ("in", "out"))

    def test_empty_read_returns_silence_after_one_frame_time(self):
        s = LoopbackBackend().open_session(None, None)
        t0 = time.monotonic()
        self.assertEqual(s.read_frame(), SILENCE_FRAME)
        self.assertLess(time.monotonic() - t0, 0.2)

    def test_muted_capture_is_silence_but_consumes(self):
        s = LoopbackBackend().open_session(None, None)
        s.write_frame(frame(9))
        s.muted = True
        self.assertEqual(s.read_frame(), SILENCE_FRAME)
        s.muted = False
        self.assertEqual(s.read_frame(), SILENCE_FRAME)  # o frame foi consumido

    def test_queue_overflow_drops_oldest(self):
        b = LoopbackBackend(max_queue=3)
        s = b.open_session(None, None)
        for v in range(1, 7):
            s.write_frame(frame(v))
        got = [struct.unpack("<h", s.read_frame()[:2])[0] for _ in range(3)]
        self.assertEqual(got, [4, 5, 6])
        self.assertEqual(len(s.written), 6)

    def test_frames_fitted_to_320_bytes(self):
        s = LoopbackBackend().open_session(None, None)
        s.write_frame(b"\x01\x02" * 10)
        s.write_frame(bytes(1000))
        self.assertEqual({len(f) for f in s.written}, {320})
        self.assertEqual(s.written[0][:4], b"\x01\x02\x01\x02")

    def test_stop_unblocks_reader(self):
        s = LoopbackBackend().open_session(None, None)
        out = []
        t = threading.Thread(target=lambda: out.append(s.read_frame()))
        t.start()
        s.stop()
        t.join(1)
        self.assertFalse(t.is_alive())

    def test_sessions_tracked_and_ringtone(self):
        b = LoopbackBackend()
        b.open_session(None, None)
        b.open_session(None, None)
        self.assertEqual(len(b.sessions), 2)
        b.start_ringtone(None, "ring")
        self.assertEqual(b.ringtone_kind, "ring")


class WavFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="softphone-wav-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write_wav(self, name, frames: bytes, rate=8000, ch=1, width=2) -> Path:
        p = self.tmp / name
        with wave.open(str(p), "wb") as w:
            w.setnchannels(ch)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(frames)
        return p

    def test_reads_sequential_frames_then_silence(self):
        src = frame(1) + frame(2) + frame(3)
        b = WavFileBackend(self.write_wav("in.wav", src))
        s = b.open_session(None, None)
        s.start()
        self.assertEqual([s.read_frame() for _ in range(3)], [frame(1), frame(2), frame(3)])
        self.assertEqual(s.read_frame(), SILENCE_FRAME)
        self.assertEqual(s.read_frame(), SILENCE_FRAME)

    def test_partial_last_frame_padded(self):
        src = frame(1) + frame(2)[:100]
        s = WavFileBackend(self.write_wav("in.wav", src)).open_session(None, None)
        s.read_frame()
        last = s.read_frame()
        self.assertEqual(len(last), 320)
        self.assertEqual(last[:100], frame(2)[:100])
        self.assertEqual(last[100:], bytes(220))

    def test_loop(self):
        s = WavFileBackend(self.write_wav("in.wav", frame(1) + frame(2)), loop=True).open_session(None, None)
        got = [s.read_frame() for _ in range(5)]
        self.assertEqual(got, [frame(1), frame(2), frame(1), frame(2), frame(1)])

    def test_muted_returns_silence(self):
        s = WavFileBackend(self.write_wav("in.wav", frame(1))).open_session(None, None)
        s.muted = True
        self.assertEqual(s.read_frame(), SILENCE_FRAME)

    def test_no_input_is_silence(self):
        s = WavFileBackend().open_session(None, None)
        self.assertEqual(s.read_frame(), SILENCE_FRAME)

    def test_received_is_recorded_and_saved_on_stop(self):
        out = self.tmp / "out.wav"
        b = WavFileBackend(output_wav=out)
        s = b.open_session(None, None)
        s.write_frame(frame(7))
        s.write_frame(frame(8))
        self.assertEqual(s.received, frame(7) + frame(8))
        s.stop()
        s.stop()  # idempotente
        with wave.open(str(out), "rb") as w:
            self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (8000, 1, 2))
            self.assertEqual(w.readframes(w.getnframes()), frame(7) + frame(8))

    def test_wrong_format_rejected(self):
        for kw in ({"rate": 16000}, {"ch": 2}, {"width": 1}):
            with self.subTest(kw=kw):
                with self.assertRaises(AudioError):
                    WavFileBackend(self.write_wav("bad.wav", bytes(320), **kw))

    def test_missing_or_corrupt_file(self):
        with self.assertRaises(AudioError):
            WavFileBackend(self.tmp / "nao-existe.wav")
        bad = self.tmp / "lixo.wav"
        bad.write_bytes(b"isto nao e wav")
        with self.assertRaises(AudioError):
            WavFileBackend(bad)

    def test_paced_read(self):
        s = WavFileBackend(self.write_wav("in.wav", frame(1) * 5), paced=True).open_session(None, None)
        t0 = time.monotonic()
        for _ in range(5):
            s.read_frame()
        self.assertGreater(time.monotonic() - t0, 0.07)
        s.stop()

    def test_devices(self):
        b = WavFileBackend()
        self.assertTrue(b.is_available())
        self.assertEqual(b.list_inputs()[0].id, "wav")


class FactoryTest(unittest.TestCase):
    def setUp(self):
        self.logs: list[str] = []
        self.addCleanup(factory.set_active_audio_backend, None)

    def sub_unavailable(self, name, sd_module, log):
        if name == "subprocess":
            return SubprocessBackend(which=lambda n: None, log=log)
        return self._orig(name, sd_module, log)

    def patch_no_subprocess(self):
        self._orig = factory._build
        p = mock.patch.object(factory, "_build", side_effect=self.sub_unavailable)
        p.start()
        self.addCleanup(p.stop)

    def test_null_and_loopback(self):
        self.assertEqual(factory.create_backend("null", log=self.logs.append).name, "null")
        self.assertEqual(factory.create_backend("loopback", log=self.logs.append).name, "loopback")
        self.assertEqual(self.logs, [])

    def test_active_backend_is_tracked(self):
        b = factory.create_backend("null", log=self.logs.append)
        self.assertIs(factory.get_active_audio_backend(), b)

    def test_unknown_name_treated_as_auto_with_log(self):
        self.patch_no_subprocess()
        sd = FailingSd()
        b = factory.create_backend("xyz", sd_module=sd, log=self.logs.append)
        self.assertEqual(b.name, "null")
        self.assertTrue(any("desconhecido" in l for l in self.logs))

    def test_auto_prefers_sounddevice_when_available(self):
        from tests.test_sounddevice_backend import FakeSD

        b = factory.create_backend("auto", sd_module=FakeSD(), log=self.logs.append)
        self.assertEqual(b.name, "sounddevice")

    def test_auto_falls_back_without_exception_and_logs_reasons(self):
        self.patch_no_subprocess()
        b = factory.create_backend("auto", sd_module=FailingSd(), log=self.logs.append)
        self.assertEqual(b.name, "null")
        joined = " | ".join(self.logs)
        self.assertIn("sounddevice", joined)
        self.assertIn("indispon", joined)
        self.assertIn("subprocess", joined)

    def test_explicit_sounddevice_falls_back_too(self):
        self.patch_no_subprocess()
        b = factory.create_backend("sounddevice", sd_module=FailingSd(), log=self.logs.append)
        self.assertEqual(b.name, "null")
        self.assertTrue(any("usando 'null'" in l for l in self.logs))

    def test_explicit_subprocess_unavailable_falls_to_null(self):
        self.patch_no_subprocess()
        self.assertEqual(factory.create_backend("subprocess", log=self.logs.append).name, "null")

    def test_detection_exception_becomes_refusal(self):
        class Boom(NullBackend):
            name = "sounddevice"

            def is_available(self):
                raise RuntimeError("explodiu")

        self._orig = factory._build
        with mock.patch.object(factory, "_build", side_effect=lambda n, sd, lg: Boom() if n == "sounddevice" else self.sub_unavailable(n, sd, lg)):
            b = factory.create_backend("auto", log=self.logs.append)
        self.assertEqual(b.name, "null")
        self.assertTrue(any("explodiu" in l for l in self.logs))


class FailingSd:
    """Módulo sounddevice falso cujo PortAudio não lista dispositivos."""

    def query_devices(self, *a, **k):
        raise OSError("PortAudio error")


# ----------------------------------------------------------------------------- SubprocessBackend
class Sink(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.chunks: list[bytes] = []
        self._lock = threading.Lock()

    def write(self, b):
        with self._lock:
            self.chunks.append(bytes(b))
        return len(b)

    def flush(self):
        pass


class FakePopen:
    instances: list["FakePopen"] = []

    def __init__(self, cmd, stdin=None, stdout=None, stderr=None, **kw):
        self.cmd = list(cmd)
        self.stdin = Sink() if stdin == subprocess.PIPE else None
        data = FakePopen.capture_data if stdout == subprocess.PIPE else None
        self.stdout = io.BytesIO(data) if data is not None else None
        self.terminated = False
        self.killed = False
        self.waited = False
        FakePopen.instances.append(self)

    capture_data = b""

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True
        return 0

    def written(self) -> bytes:
        return b"".join(self.stdin.chunks) if self.stdin else b""


def fake_run_factory(outputs: dict, rc: int = 0):
    calls = []

    def run(cmd, **kw):
        calls.append(list(cmd))
        key = " ".join(cmd)
        if key in outputs:
            val = outputs[key]
            if isinstance(val, Exception):
                raise val
            return SimpleNamespace(returncode=val[0], stdout=val[1])
        return SimpleNamespace(returncode=rc, stdout="")

    run.calls = calls
    return run


PULSE_TOOLS = {"parec", "paplay", "pactl"}
SOURCES = "1\talsa_input.pci-0000\tmodule\ts16le\tRUNNING\n2\talsa_output.pci-0000.monitor\tmodule\ts16le\tIDLE\n3\tusb-mic\tm\ts16le\tIDLE\n"
SINKS = "5\talsa_output.pci-0000\tmodule\ts16le\tRUNNING\n6\tusb-speaker\tm\ts16le\tIDLE\n"


def make_sub(tools=PULSE_TOOLS, run_outputs=None, rc=0, log=None):
    FakePopen.instances = []
    FakePopen.capture_data = b""
    run = fake_run_factory(run_outputs or {}, rc)
    be = SubprocessBackend(which=lambda n: f"/usr/bin/{n}" if n in tools else None, popen=FakePopen, run=run,
                           log=(log or (lambda m: None)))
    return be, run


class SubprocessDetectTest(unittest.TestCase):
    def test_no_tools_unavailable_with_reason(self):
        be, _ = make_sub(tools=set())
        self.assertFalse(be.is_available())
        self.assertIn("não encontrados", be.unavailable_reason)
        self.assertIsNone(be.flavor)
        self.assertEqual(be.list_inputs(), [])
        with self.assertRaises(AudioError):
            be.open_session(None, None)

    def test_pulse_detected_when_pactl_info_ok(self):
        be, run = make_sub()
        self.assertTrue(be.is_available())
        self.assertEqual(be.flavor, "pulse")
        self.assertIn(["pactl", "info"], run.calls)

    def test_pulse_tools_but_server_dead_and_no_alsa(self):
        be, _ = make_sub(run_outputs={"pactl info": (1, "")})
        self.assertFalse(be.is_available())
        self.assertIn("PulseAudio", be.unavailable_reason)

    def test_pulse_dead_falls_to_alsa(self):
        be, _ = make_sub(tools=PULSE_TOOLS | {"arecord", "aplay"}, run_outputs={"pactl info": (1, "")})
        self.assertTrue(be.is_available())
        self.assertEqual(be.flavor, "alsa")
        self.assertEqual(be.unavailable_reason, "")

    def test_pactl_info_exception_means_dead(self):
        be, _ = make_sub(run_outputs={"pactl info": OSError("sem pactl")})
        self.assertFalse(be.is_available())

    def test_parec_without_pactl_is_assumed_ok(self):
        be, _ = make_sub(tools={"parec", "paplay"})
        self.assertEqual(be.flavor, "pulse")

    def test_alsa_only(self):
        be, _ = make_sub(tools={"arecord", "aplay"})
        self.assertEqual(be.flavor, "alsa")

    def test_half_toolset_is_unavailable(self):
        be, _ = make_sub(tools={"parec"})
        self.assertFalse(be.is_available())


class SubprocessDevicesTest(unittest.TestCase):
    def test_pulse_lists_exclude_monitors_and_mark_default(self):
        be, _ = make_sub(run_outputs={"pactl list short sources": (0, SOURCES), "pactl list short sinks": (0, SINKS),
                                      "pactl get-default-source": (0, "usb-mic\n"), "pactl get-default-sink": (0, "alsa_output.pci-0000\n")})
        ins, outs = be.list_inputs(), be.list_outputs()
        self.assertEqual([d.id for d in ins], ["alsa_input.pci-0000", "usb-mic"])
        self.assertEqual([d.is_default for d in ins], [False, True])
        self.assertEqual([d.id for d in outs], ["alsa_output.pci-0000", "usb-speaker"])
        self.assertTrue(outs[0].is_default)

    def test_pactl_failure_gives_default_device(self):
        be, _ = make_sub(run_outputs={"pactl list short sources": (1, "")})
        self.assertEqual([d.id for d in be.list_inputs()], ["default"])

    def test_alsa_lists_default_only(self):
        be, _ = make_sub(tools={"arecord", "aplay"})
        self.assertEqual([d.id for d in be.list_inputs()], ["default"])


class SubprocessCommandsTest(unittest.TestCase):
    def test_pulse_commands(self):
        be, _ = make_sub()
        s = be.open_session("usb-mic", "usb-speaker")
        self.assertEqual(s._input._cmd, ["parec", "--raw", "--format=s16le", "--rate=8000", "--channels=1", "--latency-msec=20", "--device=usb-mic"])
        self.assertEqual(s._output._cmd, ["paplay", "--raw", "--format=s16le", "--rate=8000", "--channels=1", "--latency-msec=40", "--device=usb-speaker"])

    def test_default_device_has_no_device_flag(self):
        be, _ = make_sub()
        for dev in (None, "", "default"):
            s = be.open_session(dev, dev)
            self.assertFalse(any(a.startswith("--device") for a in s._input._cmd))

    def test_alsa_commands(self):
        be, _ = make_sub(tools={"arecord", "aplay"})
        s = be.open_session("hw:1,0", None)
        self.assertEqual(s._input._cmd[:9], ["arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", "8000", "-c"])
        self.assertIn("1", s._input._cmd)
        self.assertEqual(s._input._cmd[-2:], ["-D", "hw:1,0"])
        self.assertEqual(s._output._cmd[0], "aplay")
        self.assertNotIn("-D", s._output._cmd)


class SubprocessSessionTest(unittest.TestCase):
    def test_capture_frames_then_silence_on_eof(self):
        be, _ = make_sub()
        FakePopen.capture_data = frame(11) + frame(12)
        s = be.open_session(None, None)
        s.start()
        got = [s.read_frame() for _ in range(2)]
        self.assertEqual(got, [frame(11), frame(12)])
        self.assertEqual(s.read_frame(), SILENCE_FRAME)
        s.stop()

    def test_partial_last_block_dropped(self):
        be, _ = make_sub()
        FakePopen.capture_data = frame(1) + b"\x01" * 100
        s = be.open_session(None, None)
        s.start()
        self.assertEqual(s.read_frame(), frame(1))
        self.assertEqual(s.read_frame(), SILENCE_FRAME)
        s.stop()

    def test_muted_capture_is_silence(self):
        be, _ = make_sub()
        FakePopen.capture_data = frame(5) * 3
        s = be.open_session(None, None)
        s.start()
        s.muted = True
        self.assertEqual(s.read_frame(), SILENCE_FRAME)
        s.stop()

    def test_playback_written_to_stdin(self):
        be, _ = make_sub()
        s = be.open_session(None, None)
        s.start()
        s.write_frame(frame(3))
        s.write_frame(frame(4)[:50])  # curto: completado com silêncio
        out_proc = next(p for p in FakePopen.instances if p.cmd[0] == "paplay")
        wait_until(lambda: len(out_proc.written()) >= 640)
        self.assertEqual(out_proc.written()[:320], frame(3))
        self.assertEqual(len(out_proc.written()), 640)
        s.stop()

    def test_stop_terminates_both_processes_and_threads(self):
        be, _ = make_sub()
        s = be.open_session(None, None)
        s.start()
        s.stop()
        self.assertEqual(len(FakePopen.instances), 2)
        self.assertTrue(all(p.terminated and p.waited for p in FakePopen.instances))
        self.assertEqual([t for t in threading.enumerate() if t.name in ("audio-capture", "audio-playback")], [])
        s.stop()  # idempotente

    def test_popen_failure_raises_audio_error_and_cleans(self):
        calls = []

        def popen(cmd, **kw):
            calls.append(cmd[0])
            if cmd[0] == "parec":
                raise OSError("sem parec")
            return FakePopen(cmd, **kw)

        FakePopen.instances = []
        be = SubprocessBackend(which=lambda n: "/x/" + n, popen=popen, run=fake_run_factory({}), log=lambda m: None)
        s = be.open_session(None, None)
        with self.assertRaises(AudioError) as cm:
            s.start()
        self.assertIn("parec", str(cm.exception))
        self.assertTrue(all(p.terminated for p in FakePopen.instances))  # o que já abriu foi fechado

    def test_playback_queue_is_bounded(self):
        self.assertEqual(MAX_QUEUE_FRAMES, 5)
        from softphone.audio.subprocess_backend import _FrameQueue

        q = _FrameQueue()
        for i in range(12):
            q.put(bytes([i]))
        got = [q.get(0.01) for _ in range(6)]
        self.assertEqual(got[:5], [bytes([i]) for i in range(7, 12)])
        self.assertIsNone(got[5])

    def test_write_error_logged_not_raised(self):
        logs = []
        be, _ = make_sub(log=logs.append)
        s = be.open_session(None, None)
        s.start()
        proc = next(p for p in FakePopen.instances if p.cmd[0] == "paplay")
        proc.stdin.write = mock.Mock(side_effect=BrokenPipeError("pipe quebrado"))
        s.write_frame(frame(1))
        wait_until(lambda: any("interrompida" in l for l in logs))
        s.stop()


class SubprocessRingtoneTest(unittest.TestCase):
    def test_ringtone_plays_and_stops(self):
        be, _ = make_sub()
        be.start_ringtone("usb-speaker", "ring")
        out = next(p for p in FakePopen.instances if p.cmd[0] == "paplay")
        self.assertIn("--device=usb-speaker", out.cmd)
        wait_until(lambda: len(out.written()) >= 640)
        be.stop_ringtone()
        self.assertTrue(out.terminated)
        be.stop_ringtone()  # idempotente

    def test_new_ringtone_replaces_previous(self):
        be, _ = make_sub()
        be.start_ringtone(None, "ring")
        first = FakePopen.instances[-1]
        be.start_ringtone(None, "ringback")
        self.assertTrue(first.terminated)
        be.stop_ringtone()

    def test_ringtone_failure_is_logged(self):
        logs = []
        be = SubprocessBackend(which=lambda n: "/x/" + n, popen=mock.Mock(side_effect=OSError("nao deu")),
                               run=fake_run_factory({}), log=logs.append)
        be.start_ringtone(None, "ring")
        self.assertTrue(any("toque" in l for l in logs))


if __name__ == "__main__":
    unittest.main()
