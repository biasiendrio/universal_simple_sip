"""Toques gerados em código (spec v2, §6.5). Puro: PCM s16le, 8 kHz, mono, sem arquivos.

- ``ring``: 440+480 Hz, 1 s ligado e 2 s desligado.
- ``ringback``: 425 Hz, 1 s ligado e 4 s desligado.
- ``waiting``: 425 Hz, 200 ms (bipe de chamada em espera; mixado pela mídia).
"""

from __future__ import annotations

import math
from array import array
from collections.abc import Iterator
from functools import lru_cache

from softphone.audio.base import FRAME_BYTES, SAMPLE_RATE

AMPLITUDE = 0.25  # fração da escala cheia (soma de duas senoides não satura)
FADE_MS = 5  # rampa de entrada/saída para evitar estalos

# kind -> (frequências em Hz, segundos ligado, segundos desligado)
CADENCES: dict[str, tuple[tuple[float, ...], float, float]] = {
    "ring": ((440.0, 480.0), 1.0, 2.0),
    "ringback": ((425.0,), 1.0, 4.0),
    "waiting": ((425.0,), 0.2, 0.0),
}


def _to_bytes(samples: array) -> bytes:
    import sys

    if sys.byteorder == "big":
        samples = array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def generate_tone(
    freqs: tuple[float, ...] | list[float],
    duration_s: float,
    *,
    amplitude: float = AMPLITUDE,
    rate: int = SAMPLE_RATE,
    fade_ms: float = FADE_MS,
) -> bytes:
    """Senoides somadas (cada uma com ``amplitude / len(freqs)``), com rampas nas pontas."""
    n = int(round(duration_s * rate))
    fade = min(int(rate * fade_ms / 1000), n // 2)
    peak = 32767 * amplitude / max(1, len(freqs))
    out = array("h", [0]) * n
    for i in range(n):
        value = sum(math.sin(2 * math.pi * f * i / rate) for f in freqs) * peak
        if fade:
            if i < fade:
                value *= i / fade
            elif i >= n - fade:
                value *= (n - 1 - i) / fade
        out[i] = int(value)
    return _to_bytes(out)


def silence(duration_s: float, rate: int = SAMPLE_RATE) -> bytes:
    return bytes(int(round(duration_s * rate)) * 2)


@lru_cache(maxsize=None)
def cadence(kind: str) -> bytes:
    """Um ciclo completo (tom + pausa), com tamanho múltiplo de 320 bytes (frames de 20 ms)."""
    try:
        freqs, on_s, off_s = CADENCES[kind]
    except KeyError:
        raise ValueError(f"toque desconhecido: {kind!r} (use {', '.join(CADENCES)})") from None
    data = generate_tone(freqs, on_s) + silence(off_s)
    if len(data) % FRAME_BYTES:
        data += bytes(FRAME_BYTES - len(data) % FRAME_BYTES)
    return data


def ring_cycle() -> bytes:
    return cadence("ring")


def ringback_cycle() -> bytes:
    return cadence("ringback")


def waiting_beep() -> bytes:
    return cadence("waiting")


DTMF_ROWS = (697.0, 770.0, 852.0, 941.0)
DTMF_COLS = (1209.0, 1336.0, 1477.0, 1633.0)
DTMF_KEYPAD = "123A456B789C*0#D"


@lru_cache(maxsize=None)
def dtmf_beep(digit: str) -> bytes:
    """Retorno local de 160 ms do dígito enviado (só para quem digita; o par recebe RFC 4733)."""
    row, col = divmod(DTMF_KEYPAD.index(digit.upper()), 4)
    return generate_tone((DTMF_ROWS[row], DTMF_COLS[col]), 0.16)


def iter_frames(kind: str) -> Iterator[bytes]:
    """Frames de 320 bytes, em ciclo infinito, seguindo a cadência de ``kind``.

    Levanta ``ValueError`` já na chamada (não na primeira iteração) se ``kind`` for desconhecido.
    """
    data = cadence(kind)
    frames = [data[i : i + FRAME_BYTES] for i in range(0, len(data), FRAME_BYTES)]

    def _loop() -> Iterator[bytes]:
        while True:
            yield from frames

    return _loop()
