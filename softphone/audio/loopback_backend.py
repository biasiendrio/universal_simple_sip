"""Backend de laço: o que se escreve volta como captura (spec v2, §6.2). Para testes."""

from __future__ import annotations

import threading
from collections import deque

from softphone.audio._pacing import FRAME_SECONDS, fit_frame
from softphone.audio.base import SILENCE_FRAME, AudioBackend, AudioDevice, AudioSession


class LoopbackSession(AudioSession):
    def __init__(self, backend: "LoopbackBackend", input_id: str | None, output_id: str | None) -> None:
        self.muted = False
        self.input_id = input_id
        self.output_id = output_id
        self.written: list[bytes] = []  # todos os frames escritos (para asserts)
        self.read_count = 0
        self.started = False
        self.stopped = False
        self._backend = backend
        self._queue: deque[bytes] = deque(maxlen=backend.max_queue)
        self._cond = threading.Condition()

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        with self._cond:
            self.stopped = True
            self._cond.notify_all()

    def read_frame(self) -> bytes:
        with self._cond:
            if not self._queue and not self.stopped:
                self._cond.wait(FRAME_SECONDS)
            frame = self._queue.popleft() if self._queue else SILENCE_FRAME
        self.read_count += 1
        return SILENCE_FRAME if self.muted else frame

    def write_frame(self, pcm: bytes) -> None:
        frame = fit_frame(pcm)
        with self._cond:
            self.written.append(frame)
            self._queue.append(frame)  # deque(maxlen) descarta o mais antigo
            self._cond.notify()
        self._backend.all_written.append(frame)


class LoopbackBackend(AudioBackend):
    name = "loopback"

    def __init__(self, max_queue: int = 50) -> None:
        self.max_queue = max_queue
        self.sessions: list[LoopbackSession] = []
        self.all_written: list[bytes] = []
        self.ringtone_kind: str | None = None
        self.ringtone_history: list[str] = []

    def is_available(self) -> bool:
        return True

    def list_inputs(self) -> list[AudioDevice]:
        return [AudioDevice(id="loopback", name="Laço (teste)", is_default=True)]

    def list_outputs(self) -> list[AudioDevice]:
        return [AudioDevice(id="loopback", name="Laço (teste)", is_default=True)]

    def open_session(self, input_id: str | None, output_id: str | None) -> LoopbackSession:
        session = LoopbackSession(self, input_id, output_id)
        self.sessions.append(session)
        return session

    def start_ringtone(self, output_id: str | None = None, kind: str = "ring") -> None:
        self.ringtone_kind = kind
        self.ringtone_history.append(kind)

    def stop_ringtone(self) -> None:
        self.ringtone_kind = None
