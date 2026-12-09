"""Backend de arquivo WAV (spec v2, §6.2): captura de um WAV e grava o recebido. Para E2E."""

from __future__ import annotations

import threading
import wave
from pathlib import Path

from softphone.audio._pacing import FramePacer, fit_frame
from softphone.audio.base import (
    FRAME_BYTES,
    SAMPLE_RATE,
    SILENCE_FRAME,
    AudioBackend,
    AudioDevice,
    AudioError,
    AudioSession,
)


def _read_wav(path: Path) -> bytes:
    try:
        with wave.open(str(path), "rb") as wf:
            if (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) != (SAMPLE_RATE, 1, 2):
                raise AudioError(f"{path}: esperado WAV 8000 Hz, mono, 16 bits")
            return wf.readframes(wf.getnframes())
    except (OSError, wave.Error, EOFError) as exc:
        raise AudioError(f"Não foi possível ler {path}: {exc}") from exc


class WavFileSession(AudioSession):
    def __init__(self, source: bytes, sink_path: Path | None, paced: bool, loop: bool) -> None:
        self.muted = False
        self._source = source
        self._pos = 0
        self._loop = loop
        self._sink_path = sink_path
        self._received = bytearray()
        self._lock = threading.Lock()
        self._pacer = FramePacer() if paced else None
        self._stopped = False

    @property
    def received(self) -> bytes:
        with self._lock:
            return bytes(self._received)

    def start(self) -> None:
        pass

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self._pacer:
            self._pacer.stop()
        if self._sink_path is not None:
            with self._lock, wave.open(str(self._sink_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(bytes(self._received))

    def read_frame(self) -> bytes:
        if self._pacer:
            self._pacer.wait()
        if self.muted or not self._source:
            return SILENCE_FRAME
        chunk = self._source[self._pos : self._pos + FRAME_BYTES]
        self._pos += FRAME_BYTES
        if self._pos >= len(self._source):
            self._pos = 0 if self._loop else len(self._source)
        return fit_frame(chunk)

    def write_frame(self, pcm: bytes) -> None:
        with self._lock:
            self._received += fit_frame(pcm)


class WavFileBackend(AudioBackend):
    name = "wav"

    def __init__(
        self,
        input_wav: Path | str | None = None,
        output_wav: Path | str | None = None,
        *,
        paced: bool = False,
        loop: bool = False,
    ) -> None:
        self._source = _read_wav(Path(input_wav)) if input_wav else b""
        self._output = Path(output_wav) if output_wav else None
        self._paced = paced
        self._loop = loop
        self.sessions: list[WavFileSession] = []

    def is_available(self) -> bool:
        return True

    def list_inputs(self) -> list[AudioDevice]:
        return [AudioDevice(id="wav", name="Arquivo WAV", is_default=True)]

    def list_outputs(self) -> list[AudioDevice]:
        return [AudioDevice(id="wav", name="Arquivo WAV", is_default=True)]

    def open_session(self, input_id: str | None, output_id: str | None) -> WavFileSession:
        session = WavFileSession(self._source, self._output, self._paced, self._loop)
        self.sessions.append(session)
        return session
