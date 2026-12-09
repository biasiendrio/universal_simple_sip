"""Alocador de portas RTP (spec v2, §4.4). Um socket UDP por chamada.

Um dos três lugares onde ``socket`` é permitido. Faixa padrão 40000-40199: só portas pares
(a ímpar seguinte fica reservada ao RTCP, sem bind). ``port_range=None``: porta efêmera do SO.
"""

from __future__ import annotations

import logging
import random
import socket
import threading

__all__ = ["RtpPortAllocator", "PortExhausted"]

log = logging.getLogger("softphone.rtp_ports")


class PortExhausted(OSError):
    """A faixa de portas RTP acabou."""


class RtpPortAllocator:
    def __init__(self, port_range: tuple[int, int] | None = (40000, 40199), bind_ip: str = "0.0.0.0") -> None:
        self.port_range = port_range
        self.bind_ip = bind_ip
        self._lock = threading.Lock()
        self._in_use: dict[int, socket.socket] = {}

    @property
    def in_use(self) -> list[int]:
        with self._lock:
            return sorted(self._in_use)

    def acquire(self) -> socket.socket:
        with self._lock:
            if self.port_range is None:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    sock.bind((self.bind_ip, 0))
                except OSError as exc:
                    sock.close()
                    raise PortExhausted(f"não foi possível abrir socket RTP: {exc}") from exc
                self._in_use[sock.getsockname()[1]] = sock
                return sock
            lo, hi = self.port_range
            first = lo if lo % 2 == 0 else lo + 1
            candidates = [p for p in range(first, hi + 1, 2) if p not in self._in_use]
            random.shuffle(candidates)
            for port in candidates:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    sock.bind((self.bind_ip, port))
                except OSError:
                    sock.close()
                    continue
                self._in_use[port] = sock
                return sock
            raise PortExhausted(f"portas RTP esgotadas na faixa {lo}-{hi}")

    def release(self, sock: socket.socket | None) -> None:
        if sock is None:
            return
        try:
            port = sock.getsockname()[1]
        except OSError:
            port = None
        with self._lock:
            if port is not None:
                self._in_use.pop(port, None)
            else:  # socket já fechado: procura pelo objeto
                for p, s in list(self._in_use.items()):
                    if s is sock:
                        del self._in_use[p]
        try:
            sock.close()
        except OSError:
            pass

    def close_all(self) -> None:
        with self._lock:
            socks, self._in_use = list(self._in_use.values()), {}
        for s in socks:
            try:
                s.close()
            except OSError:
                pass
