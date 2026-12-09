"""Executor de toques: thread que escreve os frames da cadência em um destino a cada 20 ms."""

from __future__ import annotations

import threading
from collections.abc import Callable

from softphone.audio._pacing import FramePacer
from softphone.audio.tones import iter_frames


class RingtonePlayer:
    """``write(frame_8k_mono)`` recebe um frame de 320 bytes por tick. ``on_stop`` fecha o destino."""

    def __init__(self, kind: str, write: Callable[[bytes], None], on_stop: Callable[[], None] | None = None) -> None:
        self.kind = kind
        self._write = write
        self._on_stop = on_stop
        self._pacer = FramePacer()
        self._frames = iter_frames(kind)  # valida o kind (ValueError) já na criação
        self._thread = threading.Thread(target=self._run, name=f"ringtone-{kind}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._pacer.stop()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        if self._on_stop is not None:
            try:
                self._on_stop()
            finally:
                self._on_stop = None

    def _run(self) -> None:
        while self._pacer.wait():
            try:
                self._write(next(self._frames))
            except Exception:
                return
