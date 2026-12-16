"""Ganho em software sobre PCM s16le. Puro: sem I/O, sem dependências."""

from __future__ import annotations

from array import array

__all__ = ["apply_gain", "gain_for_percent"]


def gain_for_percent(percent: int) -> float:
    """Curva quadrática: 100% = 1.0 (0 dB), 50% = 0.25 (-12 dB), 0% = silêncio. Nunca passa de 1.0."""
    p = max(0, min(100, int(percent)))
    return (p / 100.0) ** 2


def apply_gain(pcm: bytes, gain: float) -> bytes:
    """Multiplica as amostras s16le por ``gain`` (limitado a 0..1). Mantém o tamanho.

    ``gain >= 1`` devolve os mesmos bytes; ``gain <= 0`` devolve zeros. Byte ímpar final é preservado.
    """
    if gain >= 1.0:
        return bytes(pcm)
    n = len(pcm) // 2 * 2
    if gain <= 0.0:
        return bytes(len(pcm))
    xs = array("h")
    xs.frombytes(bytes(pcm[:n]))
    out = array("h", [max(-32768, min(32767, int(x * gain))) for x in xs])
    return out.tobytes() + bytes(pcm[n:])
