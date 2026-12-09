"""Fallback opcional: ``parec``/``paplay`` (PulseAudio/PipeWire) ou ``arecord``/``aplay`` (ALSA).

PCM s16le, 8000 Hz, mono, blocos de 320 bytes, via ``subprocess``. As ferramentas são
detectadas com ``shutil.which``. Latência maior que a do ``sounddevice``: serve de reserva.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any

from softphone.audio._pacing import fit_frame
from softphone.audio.base import (
    FRAME_BYTES,
    SILENCE_FRAME,
    AudioBackend,
    AudioDevice,
    AudioError,
    AudioSession,
)
from softphone.audio.ringtone import RingtonePlayer

MAX_QUEUE_FRAMES = 5
READ_TIMEOUT = 0.04

_log = logging.getLogger(__name__)
LogFn = Callable[[str], None]


class _FrameQueue:
    """Fila de frames limitada; ``put`` descarta o mais antigo quando cheia."""

    def __init__(self, maxlen: int = MAX_QUEUE_FRAMES) -> None:
        self._q: deque[bytes] = deque(maxlen=maxlen)
        self._cond = threading.Condition()
        self._closed = False

    def put(self, frame: bytes) -> None:
        with self._cond:
            self._q.append(frame)
            self._cond.notify()

    def get(self, timeout: float) -> bytes | None:
        with self._cond:
            if not self._q and not self._closed:
                self._cond.wait(timeout)
            return self._q.popleft() if self._q else None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


def _terminate(proc: Any) -> None:
    for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None)):
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass
    try:
        proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except Exception:
            proc.kill()
            proc.wait(timeout=1.0)
    except Exception:
        pass


class _PipeInput:
    def __init__(self, popen: Callable, cmd: Sequence[str], log: LogFn) -> None:
        self._popen, self._cmd, self._log = popen, list(cmd), log
        self._proc: Any = None
        self._queue = _FrameQueue()
        self._thread: threading.Thread | None = None

    def open(self) -> None:
        try:
            self._proc = self._popen(self._cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise AudioError(f"Não foi possível iniciar {self._cmd[0]}: {exc}") from exc
        self._thread = threading.Thread(target=self._run, name="audio-capture", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        proc = self._proc
        try:
            while True:
                data = proc.stdout.read(FRAME_BYTES)  # BufferedReader: bloqueia até 320 bytes ou EOF
                if not data or len(data) < FRAME_BYTES:
                    break
                self._queue.put(data)
        except (OSError, ValueError):
            pass
        finally:
            self._queue.close()

    def read(self) -> bytes:
        frame = self._queue.get(READ_TIMEOUT)
        return frame if frame is not None else SILENCE_FRAME

    def close(self) -> None:
        self._queue.close()
        if self._proc is not None:
            _terminate(self._proc)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)


class _PipeOutput:
    def __init__(self, popen: Callable, cmd: Sequence[str], log: LogFn) -> None:
        self._popen, self._cmd, self._log = popen, list(cmd), log
        self._proc: Any = None
        self._queue = _FrameQueue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def open(self) -> None:
        try:
            self._proc = self._popen(self._cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise AudioError(f"Não foi possível iniciar {self._cmd[0]}: {exc}") from exc
        self._thread = threading.Thread(target=self._run, name="audio-playback", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        proc = self._proc
        try:
            while not self._stop.is_set():
                frame = self._queue.get(0.1)
                if frame is None:
                    continue
                proc.stdin.write(frame)
                proc.stdin.flush()
        except (OSError, ValueError) as exc:
            if not self._stop.is_set():
                self._log(f"Reprodução de áudio interrompida ({self._cmd[0]}): {exc}")

    def write(self, pcm: bytes) -> None:
        self._queue.put(fit_frame(pcm))

    def close(self) -> None:
        self._stop.set()
        self._queue.close()
        if self._proc is not None:
            _terminate(self._proc)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)


class SubprocessSession(AudioSession):
    def __init__(self, in_cmd: Sequence[str], out_cmd: Sequence[str], popen: Callable, log: LogFn) -> None:
        self.muted = False
        self._input = _PipeInput(popen, in_cmd, log)
        self._output = _PipeOutput(popen, out_cmd, log)
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        try:
            self._output.open()
            self._input.open()
        except Exception:
            self._input.close()
            self._output.close()
            raise
        self._started = True

    def stop(self) -> None:
        self._started = False
        self._input.close()
        self._output.close()

    def read_frame(self) -> bytes:
        frame = self._input.read()
        return SILENCE_FRAME if self.muted else frame

    def write_frame(self, pcm: bytes) -> None:
        self._output.write(pcm)


class SubprocessBackend(AudioBackend):
    name = "subprocess"

    def __init__(
        self,
        *,
        which: Callable[[str], str | None] = shutil.which,
        popen: Callable = subprocess.Popen,
        run: Callable = subprocess.run,
        log: LogFn | None = None,
    ) -> None:
        self._which, self._popen, self._run = which, popen, run
        self._log = log or _log.warning
        self._ring: RingtonePlayer | None = None
        self._lock = threading.Lock()
        self._flavor: str | None = None  # "pulse" | "alsa"
        self._checked = False
        self.unavailable_reason = ""

    # --- detecção ----------------------------------------------------------
    def _detect(self) -> str | None:
        if self._checked:
            return self._flavor
        self._checked = True
        if self._which("parec") and self._which("paplay"):
            if self._which("pactl") and not self._pulse_alive():
                self.unavailable_reason = "servidor PulseAudio/PipeWire não responde (pactl info falhou)"
            else:
                self._flavor = "pulse"
                return self._flavor
        if self._which("arecord") and self._which("aplay"):
            self._flavor = "alsa"
            self.unavailable_reason = ""
        elif not self.unavailable_reason:
            self.unavailable_reason = "parec/paplay e arecord/aplay não encontrados no PATH"
        return self._flavor

    def _pulse_alive(self) -> bool:
        try:
            result = self._run(["pactl", "info"], capture_output=True, timeout=2.0)
            return result.returncode == 0
        except Exception:
            return False

    def is_available(self) -> bool:
        return self._detect() is not None

    @property
    def flavor(self) -> str | None:
        return self._detect()

    # --- dispositivos ------------------------------------------------------
    def _pactl_list(self, what: str) -> list[str]:
        try:
            result = self._run(["pactl", "list", "short", what], capture_output=True, text=True, timeout=3.0)
            if result.returncode != 0:
                return []
            names = [line.split("\t")[1] for line in result.stdout.splitlines() if line.count("\t") >= 1]
            return [n for n in names if not n.endswith(".monitor")]
        except Exception:
            return []

    def _pactl_default(self, what: str) -> str | None:
        try:
            result = self._run(["pactl", what], capture_output=True, text=True, timeout=2.0)
            return result.stdout.strip() or None if result.returncode == 0 else None
        except Exception:
            return None

    def _devices(self, what: str, default_cmd: str) -> list[AudioDevice]:
        if self._detect() == "pulse" and self._which("pactl"):
            default = self._pactl_default(default_cmd)
            devices = [AudioDevice(id=n, name=n, is_default=(n == default)) for n in self._pactl_list(what)]
            if devices:
                return devices
        if self._detect() is None:
            return []
        return [AudioDevice(id="default", name="Padrão do sistema", is_default=True)]

    def list_inputs(self) -> list[AudioDevice]:
        return self._devices("sources", "get-default-source")

    def list_outputs(self) -> list[AudioDevice]:
        return self._devices("sinks", "get-default-sink")

    # --- comandos ----------------------------------------------------------
    def _command(self, direction: str, device: str | None) -> list[str]:
        flavor = self._detect()
        if flavor is None:
            raise AudioError(self.unavailable_reason or "backend subprocess indisponível")
        device = None if device in (None, "", "default") else device
        if flavor == "pulse":
            tool = "parec" if direction == "input" else "paplay"
            cmd = [tool, "--raw", "--format=s16le", "--rate=8000", "--channels=1"]
            cmd.append("--latency-msec=20" if direction == "input" else "--latency-msec=40")
            if device:
                cmd.append(f"--device={device}")
            return cmd
        tool = "arecord" if direction == "input" else "aplay"
        cmd = [tool, "-q", "-t", "raw", "-f", "S16_LE", "-r", "8000", "-c", "1", "--buffer-time=40000"]
        if device:
            cmd += ["-D", device]
        return cmd

    # --- sessões e toques --------------------------------------------------
    def open_session(self, input_id: str | None, output_id: str | None) -> SubprocessSession:
        return SubprocessSession(
            self._command("input", input_id), self._command("output", output_id), self._popen, self._log
        )

    def start_ringtone(self, output_id: str | None = None, kind: str = "ring") -> None:
        self.stop_ringtone()
        try:
            out = _PipeOutput(self._popen, self._command("output", output_id), self._log)
            out.open()
            player = RingtonePlayer(kind, out.write, on_stop=out.close)
        except Exception as exc:
            self._log(f"Não foi possível tocar o toque '{kind}': {exc}")
            return
        with self._lock:
            self._ring = player
        player.start()

    def stop_ringtone(self) -> None:
        with self._lock:
            player, self._ring = self._ring, None
        if player is not None:
            player.stop()
