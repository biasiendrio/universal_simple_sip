"""Reamostragem e mixagem PCM s16le (spec v2, §6.3). Puro: sem I/O, sem ``audioop``.

``Resampler(src, dst)`` mantém estado entre chamadas (fluxo contínuo, sem estalos na
fronteira dos blocos). Para reduzir a taxa usa média da janela de entrada; para aumentar
usa interpolação linear.
"""

from __future__ import annotations

import sys
from array import array


def _to_samples(data: bytes) -> array:
    if len(data) % 2:
        data = data[:-1]
    samples = array("h")
    samples.frombytes(data)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _to_bytes(samples: array) -> bytes:
    if sys.byteorder == "big":
        samples = array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def _clip(value: float) -> int:
    v = int(round(value))
    return -32768 if v < -32768 else 32767 if v > 32767 else v


def mix_to_mono(data: bytes, channels: int) -> bytes:
    """Média dos canais intercalados (s16le) => mono."""
    if channels <= 1:
        return data
    samples = _to_samples(data)
    frames = len(samples) // channels
    out = array("h", [0]) * frames
    for i in range(frames):
        base = i * channels
        out[i] = _clip(sum(samples[base : base + channels]) / channels)
    return _to_bytes(out)


def expand_from_mono(data: bytes, channels: int) -> bytes:
    """Duplica o canal mono em ``channels`` canais intercalados."""
    if channels <= 1:
        return data
    samples = _to_samples(data)
    out = array("h", [0]) * (len(samples) * channels)
    for c in range(channels):
        out[c::channels] = samples
    return _to_bytes(out)


class Resampler:
    """Reamostrador mono s16le com estado. ``process(bytes) -> bytes``."""

    def __init__(self, src_rate: int, dst_rate: int) -> None:
        if src_rate <= 0 or dst_rate <= 0:
            raise ValueError("taxas devem ser positivas")
        self.src_rate = src_rate
        self.dst_rate = dst_rate
        self._ratio = src_rate / dst_rate  # amostras de entrada por amostra de saída
        self.reset()

    def reset(self) -> None:
        self._buf: list[int] = []
        self._base = 0  # índice absoluto de _buf[0]
        self._pos = 0.0  # posição absoluta (em amostras de entrada) da próxima saída

    def process(self, data: bytes) -> bytes:
        if self.src_rate == self.dst_rate:
            return data
        self._buf.extend(_to_samples(data))
        buf, base, ratio = self._buf, self._base, self._ratio
        pos = self._pos
        out = array("h")
        end = base + len(buf)
        if ratio > 1.0:  # reduzir: média da janela [pos, pos + ratio)
            while True:
                lo = int(pos)
                hi = max(lo + 1, int(pos + ratio))
                if hi > end:
                    break
                window = buf[lo - base : hi - base]
                out.append(_clip(sum(window) / len(window)))
                pos += ratio
        else:  # aumentar (ou taxa próxima): interpolação linear entre vizinhos
            while True:
                lo = int(pos)
                if lo + 1 >= end:
                    break
                frac = pos - lo
                a, b = buf[lo - base], buf[lo + 1 - base]
                out.append(_clip(a + (b - a) * frac))
                pos += ratio
        drop = int(pos) - base
        if drop > 0:
            del buf[:drop]
            self._base = base + drop
        self._pos = pos
        return _to_bytes(out)
