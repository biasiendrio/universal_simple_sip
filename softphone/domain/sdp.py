"""SDP (RFC 4566) mínimo para áudio G.711 + telephone-event (RFC 3264). Puro."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

__all__ = ["Media", "SessionDescription", "SdpError", "Negotiated", "parse_sdp", "build_sdp", "negotiate",
           "answer_direction", "CODECS", "DEFAULT_DTMF_PT", "SUPPORTED_DIRECTIONS"]

DEFAULT_DTMF_PT = 101
CODECS = {0: "PCMU", 8: "PCMA"}  # ordem de preferência local: PCMU, PCMA
SUPPORTED_DIRECTIONS = ("sendrecv", "sendonly", "recvonly", "inactive")


class SdpError(ValueError):
    pass


@dataclass
class Media:
    kind: str = "audio"
    port: int = 0
    proto: str = "RTP/AVP"
    formats: list[int] = field(default_factory=list)
    rtpmap: dict[int, str] = field(default_factory=dict)  # pt -> "PCMU/8000"
    fmtp: dict[int, str] = field(default_factory=dict)
    attrs: list[str] = field(default_factory=list)  # demais atributos (sem "a=")
    connection: str | None = None  # c= da mídia
    direction: str | None = None  # a=sendrecv... da mídia


@dataclass
class SessionDescription:
    username: str = "-"
    sess_id: int = 0
    sess_version: int = 0
    origin_ip: str = ""
    name: str = "-"
    connection: str | None = None
    direction: str | None = None  # nível de sessão
    media: list[Media] = field(default_factory=list)

    def audio(self) -> Media | None:
        for m in self.media:
            if m.kind == "audio":
                return m
        return None


def parse_sdp(data: bytes | str) -> SessionDescription:
    text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
    sd = SessionDescription()
    cur: Media | None = None
    seen_v = False
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line or len(line) < 2 or line[1] != "=":
            continue
        t, val = line[0], line[2:]
        if t == "v":
            seen_v = True
        elif t == "o":
            p = val.split()
            if len(p) >= 6:
                sd.username = p[0]
                try:
                    sd.sess_id = int(p[1])
                    sd.sess_version = int(p[2])
                except ValueError:
                    pass
                sd.origin_ip = p[5]
        elif t == "s":
            sd.name = val
        elif t == "c":
            p = val.split()
            ip = p[2].split("/")[0] if len(p) >= 3 else None
            if cur is None:
                sd.connection = ip
            else:
                cur.connection = ip
        elif t == "m":
            p = val.split()
            if len(p) < 4:
                raise SdpError(f"linha m= inválida: {val!r}")
            fmts: list[int] = []
            for f in p[3:]:
                if f.isdigit():
                    fmts.append(int(f))
            try:
                port = int(p[1].split("/")[0])
            except ValueError as exc:
                raise SdpError(f"porta inválida em m=: {val!r}") from exc
            cur = Media(kind=p[0], port=port, proto=p[2], formats=fmts)
            sd.media.append(cur)
        elif t == "a":
            name, _, rest = val.partition(":")
            if name in SUPPORTED_DIRECTIONS and not rest:
                if cur is None:
                    sd.direction = name
                else:
                    cur.direction = name
            elif cur is not None:
                if name == "rtpmap":
                    pt, _, enc = rest.partition(" ")
                    if pt.isdigit():
                        cur.rtpmap[int(pt)] = enc.strip()
                elif name == "fmtp":
                    pt, _, params = rest.partition(" ")
                    if pt.isdigit():
                        cur.fmtp[int(pt)] = params.strip()
                else:
                    cur.attrs.append(val)
    if not seen_v:
        raise SdpError("SDP sem v=")
    return sd


def build_sdp(*, ip: str, port: int, sess_id: int, version: int, direction: str = "sendrecv",
              payload_types: list[int] | None = None, dtmf_pt: int | None = DEFAULT_DTMF_PT,
              username: str = "softphone", ptime: int = 20) -> str:
    pts = list(payload_types) if payload_types is not None else [0, 8]
    fmts = pts + ([dtmf_pt] if dtmf_pt is not None else [])
    lines = [
        "v=0",
        f"o={username} {sess_id} {version} IN IP4 {ip}",
        "s=-",
        f"c=IN IP4 {ip}",
        "t=0 0",
        f"m=audio {port} RTP/AVP {' '.join(str(f) for f in fmts)}",
    ]
    for pt in pts:
        lines.append(f"a=rtpmap:{pt} {CODECS[pt]}/8000")
    if dtmf_pt is not None:
        lines.append(f"a=rtpmap:{dtmf_pt} telephone-event/8000")
        lines.append(f"a=fmtp:{dtmf_pt} 0-16")
    lines.append(f"a=ptime:{ptime}")
    lines.append(f"a={direction}")
    return "\r\n".join(lines) + "\r\n"


@dataclass(frozen=True)
class Negotiated:
    remote_ip: str
    remote_port: int
    payload_type: int  # 0 (PCMU) ou 8 (PCMA)
    codec: str
    dtmf_pt: int | None
    remote_direction: str  # sendrecv | sendonly | recvonly | inactive (a do par)

    @property
    def remote_hold(self) -> bool:
        """O par nos põe em espera: ele só envia (sendonly) ou nada (inactive), ou c=0.0.0.0."""
        return self.remote_direction in ("sendonly", "inactive") or self.remote_ip == "0.0.0.0"

    @property
    def remote_addr(self) -> tuple[str, int]:
        return (self.remote_ip, self.remote_port)


def negotiate(remote: SessionDescription, local_pts: tuple[int, ...] = (0, 8)) -> Negotiated | None:
    """Escolhe o codec (preferência do par entre os que suportamos) e o telephone-event.

    Devolve ``None`` se não há áudio aceitável (o chamador responde 488).
    """
    m = remote.audio()
    if m is None or m.port == 0:
        return None
    chosen: int | None = None
    for pt in m.formats:
        name = (m.rtpmap.get(pt) or "").split("/")[0].upper()
        known = {0: "PCMU", 8: "PCMA"}.get(pt)
        if pt in local_pts and (known and (not name or name == known)):
            chosen = pt
            break
    if chosen is None:
        for pt in m.formats:  # rtpmap dinâmico apontando para PCMU/PCMA
            name = (m.rtpmap.get(pt) or "").split("/")[0].upper()
            if name in ("PCMU", "PCMA") and (0 if name == "PCMU" else 8) in local_pts:
                chosen = 0 if name == "PCMU" else 8
                break
    if chosen is None:
        return None
    dtmf = None
    for pt, enc in m.rtpmap.items():
        parts = enc.split("/")
        if parts[0].lower() == "telephone-event" and (len(parts) < 2 or parts[1] == "8000") and pt in m.formats:
            dtmf = pt
            break
    ip = m.connection or remote.connection or ""
    if not ip:
        return None
    direction = m.direction or remote.direction or "sendrecv"
    return Negotiated(ip, m.port, chosen, CODECS[chosen], dtmf, direction)


def answer_direction(offered: str, locally_held: bool) -> str:
    """Direção da nossa resposta a uma oferta (RFC 3264 §6.1)."""
    if offered == "sendonly":
        return "recvonly"
    if offered == "inactive":
        return "inactive"
    if offered == "recvonly":
        return "sendonly" if not locally_held else "inactive"
    return "sendonly" if locally_held else "sendrecv"


def new_session_id() -> int:
    return int(time.time()) & 0x7FFFFFFF
