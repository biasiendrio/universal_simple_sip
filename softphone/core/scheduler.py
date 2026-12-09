"""Agendador de timers para o reator (spec v2, §4.1). Sem threads próprias.

``Scheduler(clock)``: ``call_later`` devolve um ``Timer`` cancelável; o reator
consulta ``next_deadline()`` para calcular o timeout da fila e chama ``run_due()``.
Com ``FakeClock`` nos testes, basta avançar o relógio e chamar ``run_due()``.
"""

from __future__ import annotations

import heapq
import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

__all__ = ["Scheduler", "Timer", "SipTimers"]


@dataclass
class SipTimers:
    """Timers SIP (RFC 3261 §17). Os testes usam ``t1=0.02``."""

    t1: float = 0.5
    t2: float = 4.0
    t4: float = 5.0


class Timer:
    __slots__ = ("when", "fn", "cancelled", "name")

    def __init__(self, when: float, fn: Callable[[], None], name: str = "") -> None:
        self.when = when
        self.fn = fn
        self.cancelled = False
        self.name = name

    def cancel(self) -> None:
        self.cancelled = True

    @property
    def active(self) -> bool:
        return not self.cancelled


class Scheduler:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._heap: list[tuple[float, int, Timer]] = []
        self._counter = itertools.count()
        self._lock = threading.Lock()

    def now(self) -> float:
        return self.clock()

    def call_later(self, delay: float, fn: Callable[[], None], name: str = "") -> Timer:
        t = Timer(self.clock() + max(0.0, delay), fn, name)
        with self._lock:
            heapq.heappush(self._heap, (t.when, next(self._counter), t))
        return t

    def next_deadline(self) -> float | None:
        """Instante (no relógio do agendador) do próximo timer ativo, ou ``None``."""
        with self._lock:
            while self._heap and self._heap[0][2].cancelled:
                heapq.heappop(self._heap)
            return self._heap[0][0] if self._heap else None

    def timeout(self, default: float | None = None) -> float | None:
        """Segundos até o próximo timer (>= 0), ou ``default`` se não houver."""
        d = self.next_deadline()
        if d is None:
            return default
        return max(0.0, d - self.clock())

    def run_due(self) -> int:
        """Executa os timers vencidos (inclusive os agendados por eles já vencidos). Devolve quantos."""
        ran = 0
        while True:
            with self._lock:
                while self._heap and self._heap[0][2].cancelled:
                    heapq.heappop(self._heap)
                if not self._heap or self._heap[0][0] > self.clock():
                    return ran
                _, _, t = heapq.heappop(self._heap)
            if t.cancelled:
                continue
            ran += 1
            try:
                t.fn()
            except Exception:  # um timer defeituoso não derruba o reator
                import logging

                logging.getLogger("softphone.scheduler").exception("erro no timer %s", t.name)

    def pending(self) -> int:
        with self._lock:
            return sum(1 for _, _, t in self._heap if not t.cancelled)
