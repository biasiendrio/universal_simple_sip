"""Auxiliares internos de ritmo e de filas (sem I/O de áudio)."""

from __future__ import annotations

import threading
import time

from softphone.audio.base import FRAME_BYTES, SILENCE_FRAME

FRAME_SECONDS = 0.02


def fit_frame(pcm: bytes) -> bytes:
    """Ajusta para exatamente 320 bytes (completa com silêncio ou corta)."""
    if len(pcm) == FRAME_BYTES:
        return bytes(pcm)
    if len(pcm) > FRAME_BYTES:
        return bytes(pcm[:FRAME_BYTES])
    return bytes(pcm) + SILENCE_FRAME[: FRAME_BYTES - len(pcm)]


class FramePacer:
    """Relógio de 20 ms: ``wait()`` bloqueia até o próximo instante, sem acumular atraso."""

    def __init__(self, period: float = FRAME_SECONDS) -> None:
        self._period = period
        self._next: float | None = None
        self._stop = threading.Event()

    def wait(self) -> bool:
        """Espera o próximo tick. Devolve False se ``stop()`` foi chamado."""
        now = time.monotonic()
        if self._next is None or now - self._next > 5 * self._period:
            self._next = now  # primeira chamada ou grande atraso: reancora
        self._next += self._period
        delay = self._next - now
        if delay > 0:
            return not self._stop.wait(delay)
        return not self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()


class ByteFifo:
    """FIFO de bytes limitado e thread-safe; ao estourar, descarta os bytes mais antigos."""

    def __init__(self, max_bytes: int) -> None:
        self._max = max_bytes
        self._buf = bytearray()
        self._cond = threading.Condition()
        self._closed = False
        self.dropped_bytes = 0

    def push(self, data: bytes) -> None:
        with self._cond:
            self._buf += data
            overflow = len(self._buf) - self._max
            if overflow > 0:
                del self._buf[:overflow]
                self.dropped_bytes += overflow
            self._cond.notify()

    def take_upto(self, n: int) -> bytes:
        """Retira até ``n`` bytes sem bloquear (usado pelos callbacks de saída)."""
        with self._cond:
            chunk = bytes(self._buf[:n])
            del self._buf[:n]
            return chunk

    def take_exact(self, n: int, timeout: float) -> bytes | None:
        """Espera até ``timeout`` por ``n`` bytes; ``None`` se não chegaram."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while len(self._buf) < n and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)
            if len(self._buf) < n:
                return None
            chunk = bytes(self._buf[:n])
            del self._buf[:n]
            return chunk

    def clear(self) -> None:
        with self._cond:
            self._buf.clear()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
