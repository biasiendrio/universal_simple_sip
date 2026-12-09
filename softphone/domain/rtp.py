"""RTP (RFC 3550) e eventos DTMF (RFC 4733/2833). Puro."""

from __future__ import annotations

import struct
from dataclasses import dataclass

__all__ = [
    "RtpPacket", "RtpError", "parse_rtp", "build_rtp",
    "DtmfEvent", "parse_dtmf", "build_dtmf", "digit_to_event", "event_to_digit",
]


class RtpError(ValueError):
    """Pacote RTP malformado."""


@dataclass(frozen=True)
class RtpPacket:
    payload_type: int
    seq: int
    timestamp: int
    ssrc: int
    payload: bytes = b""
    marker: bool = False

    def serialize(self) -> bytes:
        return build_rtp(self.payload_type, self.seq, self.timestamp, self.ssrc, self.payload, self.marker)


def build_rtp(payload_type: int, seq: int, timestamp: int, ssrc: int, payload: bytes, marker: bool = False) -> bytes:
    b1 = (0x80 if marker else 0) | (payload_type & 0x7F)
    return struct.pack("!BBHII", 0x80, b1, seq & 0xFFFF, timestamp & 0xFFFFFFFF, ssrc & 0xFFFFFFFF) + payload


def parse_rtp(data: bytes) -> RtpPacket:
    if len(data) < 12:
        raise RtpError("pacote RTP curto demais")
    b0, b1, seq, ts, ssrc = struct.unpack("!BBHII", data[:12])
    if b0 >> 6 != 2:
        raise RtpError("versão RTP inválida")
    cc = b0 & 0x0F
    offset = 12 + 4 * cc
    if b0 & 0x10:  # extensão
        if len(data) < offset + 4:
            raise RtpError("extensão RTP truncada")
        (ext_len,) = struct.unpack("!H", data[offset + 2 : offset + 4])
        offset += 4 + 4 * ext_len
    end = len(data)
    if b0 & 0x20 and end > offset:  # padding
        pad = data[-1]
        if pad == 0 or pad > end - offset:
            raise RtpError("padding RTP inválido")
        end -= pad
    if offset > end:
        raise RtpError("cabeçalho RTP truncado")
    return RtpPacket(payload_type=b1 & 0x7F, seq=seq, timestamp=ts, ssrc=ssrc, payload=bytes(data[offset:end]), marker=bool(b1 & 0x80))


_DTMF_DIGITS = "0123456789*#ABCD"


def digit_to_event(digit: str) -> int:
    d = digit.upper()
    if len(d) != 1 or d not in _DTMF_DIGITS:
        raise ValueError(f"dígito DTMF inválido: {digit!r}")
    return _DTMF_DIGITS.index(d)


def event_to_digit(event: int) -> str | None:
    return _DTMF_DIGITS[event] if 0 <= event < len(_DTMF_DIGITS) else None


@dataclass(frozen=True)
class DtmfEvent:
    event: int
    end: bool
    volume: int
    duration: int  # em unidades de timestamp (8 kHz)

    @property
    def digit(self) -> str | None:
        return event_to_digit(self.event)


def build_dtmf(event: int, end: bool, duration: int, volume: int = 10) -> bytes:
    return struct.pack("!BBH", event & 0xFF, (0x80 if end else 0) | (volume & 0x3F), min(duration, 0xFFFF))


def parse_dtmf(payload: bytes) -> DtmfEvent:
    if len(payload) < 4:
        raise RtpError("payload telephone-event curto demais")
    ev, flags, duration = struct.unpack("!BBH", payload[:4])
    return DtmfEvent(event=ev, end=bool(flags & 0x80), volume=flags & 0x3F, duration=duration)
