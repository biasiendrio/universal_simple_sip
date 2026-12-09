"""G.711 (PCMU/PCMA) em Python puro, sem ``audioop`` (removido no Python 3.13).

PCM: s16le mono. Codificação por tabela de 65536 entradas (índice = amostra & 0xFFFF),
decodificação por tabela de 256 entradas. Tabelas construídas uma vez, sob demanda.
"""

from __future__ import annotations

import sys
from array import array
from functools import lru_cache

__all__ = [
    "ulaw_encode", "ulaw_decode", "alaw_encode", "alaw_decode",
    "encode", "decode", "linear_to_ulaw", "ulaw_to_linear", "linear_to_alaw", "alaw_to_linear",
    "PCMU", "PCMA", "SILENCE_ULAW", "SILENCE_ALAW",
]

PCMU = 0
PCMA = 8
SILENCE_ULAW = 0xFF
SILENCE_ALAW = 0xD5

_ULAW_BIAS = 0x84
_ULAW_CLIP = 32635


def linear_to_ulaw(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0
    if sample < 0:
        sample = -sample
    if sample > _ULAW_CLIP:
        sample = _ULAW_CLIP
    sample += _ULAW_BIAS
    exponent = 7
    mask = 0x4000
    while exponent > 0 and not (sample & mask):
        exponent -= 1
        mask >>= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def ulaw_to_linear(byte: int) -> int:
    byte = ~byte & 0xFF
    sign = byte & 0x80
    exponent = (byte >> 4) & 0x07
    mantissa = byte & 0x0F
    sample = (((mantissa << 3) + _ULAW_BIAS) << exponent) - _ULAW_BIAS
    return -sample if sign else sample


def linear_to_alaw(sample: int) -> int:
    sign = 0x80 if sample >= 0 else 0
    if sample < 0:
        sample = -sample - 1
    if sample > 32767:
        sample = 32767
    if sample >= 256:
        exponent = 7
        mask = 0x4000
        while exponent > 1 and not (sample & mask):
            exponent -= 1
            mask >>= 1
        mantissa = (sample >> (exponent + 3)) & 0x0F
        code = (exponent << 4) | mantissa
    else:
        code = sample >> 4
    return (code | sign) ^ 0x55


def alaw_to_linear(byte: int) -> int:
    byte ^= 0x55
    sign = byte & 0x80
    exponent = (byte >> 4) & 0x07
    mantissa = byte & 0x0F
    if exponent == 0:
        sample = (mantissa << 4) + 8
    else:
        sample = ((mantissa << 4) + 0x108) << (exponent - 1)
    return sample if sign else -sample


@lru_cache(maxsize=None)
def _enc_table(kind: int) -> bytes:
    fn = linear_to_ulaw if kind == PCMU else linear_to_alaw
    table = bytearray(65536)
    for idx in range(65536):
        s = idx - 65536 if idx >= 32768 else idx
        table[idx] = fn(s)
    return bytes(table)


@lru_cache(maxsize=None)
def _dec_table(kind: int) -> tuple[int, ...]:
    fn = ulaw_to_linear if kind == PCMU else alaw_to_linear
    return tuple(fn(b) for b in range(256))


def _encode(pcm: bytes, kind: int) -> bytes:
    if len(pcm) & 1:
        pcm = pcm[:-1]
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    table = _enc_table(kind)
    return bytes([table[s & 0xFFFF] for s in samples])


def _decode(data: bytes, kind: int) -> bytes:
    table = _dec_table(kind)
    out = array("h", [table[b] for b in data])
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def ulaw_encode(pcm: bytes) -> bytes:
    return _encode(pcm, PCMU)


def ulaw_decode(data: bytes) -> bytes:
    return _decode(data, PCMU)


def alaw_encode(pcm: bytes) -> bytes:
    return _encode(pcm, PCMA)


def alaw_decode(data: bytes) -> bytes:
    return _decode(data, PCMA)


def encode(payload_type: int, pcm: bytes) -> bytes:
    if payload_type == PCMU:
        return _encode(pcm, PCMU)
    if payload_type == PCMA:
        return _encode(pcm, PCMA)
    raise ValueError(f"payload type {payload_type} não suportado (use 0 ou 8)")


def decode(payload_type: int, data: bytes) -> bytes:
    if payload_type == PCMU:
        return _decode(data, PCMU)
    if payload_type == PCMA:
        return _decode(data, PCMA)
    raise ValueError(f"payload type {payload_type} não suportado (use 0 ou 8)")
