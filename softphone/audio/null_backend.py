"""Backend nulo: silêncio na captura, descarte na reprodução (spec v2, §6.2)."""

from __future__ import annotations

from softphone.audio._pacing import FramePacer
from softphone.audio.base import SILENCE_FRAME, AudioBackend, AudioDevice, AudioSession

_NULL_IN = AudioDevice(id="null", name="Silêncio (sem áudio)", is_default=True)
_NULL_OUT = AudioDevice(id="null", name="Descartar (sem áudio)", is_default=True)


class NullSession(AudioSession):
    """``read_frame`` respeita o ritmo de 20 ms para não girar em laço fechado."""

    def __init__(self, *, paced: bool = True) -> None:
        self.muted = False
        self.frames_written = 0
        self.started = False
        self.stopped = False
        self._paced = paced
        self._pacer = FramePacer()

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True
        self._pacer.stop()

    def read_frame(self) -> bytes:
        if self._paced:
            self._pacer.wait()
        return SILENCE_FRAME

    def write_frame(self, pcm: bytes) -> None:
        self.frames_written += 1


class NullBackend(AudioBackend):
    name = "null"

    def __init__(self, *, paced: bool = True) -> None:
        self._paced = paced
        self.ringtone_kind: str | None = None  # kind do toque ativo (None = parado)
        self.ringtone_history: list[str] = []

    def is_available(self) -> bool:
        return True

    def list_inputs(self) -> list[AudioDevice]:
        return [_NULL_IN]

    def list_outputs(self) -> list[AudioDevice]:
        return [_NULL_OUT]

    def open_session(self, input_id: str | None, output_id: str | None) -> NullSession:
        return NullSession(paced=self._paced)

    def start_ringtone(self, output_id: str | None = None, kind: str = "ring") -> None:
        self.ringtone_kind = kind
        self.ringtone_history.append(kind)

    def stop_ringtone(self) -> None:
        self.ringtone_kind = None
