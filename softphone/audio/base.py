"""Contrato de áudio (spec v2, §6.1).

Formato das sessões: 8000 Hz, mono, s16le, frames de 160 amostras (320 bytes).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

SAMPLE_RATE = 8000
FRAME_SAMPLES = 160
FRAME_BYTES = FRAME_SAMPLES * 2
SILENCE_FRAME = bytes(FRAME_BYTES)


@dataclass(frozen=True)
class AudioDevice:
    id: str
    name: str
    is_default: bool = False


class AudioError(Exception):
    """Falha de áudio (vira AudioFailure; nunca derruba a chamada)."""


class AudioSession(ABC):
    muted: bool = False

    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def read_frame(self) -> bytes:
        """Bloqueia até ~20 ms; devolve 320 bytes (silêncio se faltar)."""

    @abstractmethod
    def write_frame(self, pcm: bytes) -> None:
        """Não bloqueia; descarta o mais antigo se a fila estiver cheia."""


class AudioBackend(ABC):
    name: str = ""
    unavailable_reason: str = ""

    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    def list_inputs(self) -> list[AudioDevice]: ...

    @abstractmethod
    def list_outputs(self) -> list[AudioDevice]: ...

    @abstractmethod
    def open_session(self, input_id: str | None, output_id: str | None) -> AudioSession:
        """``None`` = dispositivo padrão."""

    def start_ringtone(self, output_id: str | None = None, kind: str = "ring") -> None:
        """``kind``: "ring" | "ringback". Padrão: no-op."""

    def stop_ringtone(self) -> None:
        """Padrão: no-op."""
