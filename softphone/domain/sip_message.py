"""Mensagens SIP (RFC 3261 §7): parser e serializador. Puro."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

__all__ = ["SipMessage", "SipParseError", "parse_message", "REASONS", "COMPACT_FORMS", "new_branch", "new_tag",
           "new_call_id", "parse_cseq", "parse_via", "Via"]

CRLF = "\r\n"

COMPACT_FORMS = {
    "i": "Call-ID", "m": "Contact", "e": "Content-Encoding", "l": "Content-Length", "c": "Content-Type",
    "f": "From", "s": "Subject", "k": "Supported", "t": "To", "v": "Via",
}
_CANON = {
    "call-id": "Call-ID", "cseq": "CSeq", "www-authenticate": "WWW-Authenticate",
    "proxy-authenticate": "Proxy-Authenticate", "proxy-authorization": "Proxy-Authorization",
    "authentication-info": "Authentication-Info", "min-expires": "Min-Expires", "rseq": "RSeq",
    "record-route": "Record-Route", "max-forwards": "Max-Forwards", "user-agent": "User-Agent",
    "content-type": "Content-Type", "content-length": "Content-Length",
}

REASONS = {
    100: "Trying", 180: "Ringing", 181: "Call Is Being Forwarded", 183: "Session Progress",
    200: "OK", 202: "Accepted", 300: "Multiple Choices", 301: "Moved Permanently", 302: "Moved Temporarily",
    400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
    406: "Not Acceptable", 407: "Proxy Authentication Required", 408: "Request Timeout", 415: "Unsupported Media Type",
    420: "Bad Extension", 423: "Interval Too Brief", 480: "Temporarily Unavailable",
    481: "Call/Transaction Does Not Exist", 482: "Loop Detected", 486: "Busy Here", 487: "Request Terminated",
    488: "Not Acceptable Here", 491: "Request Pending", 500: "Server Internal Error", 501: "Not Implemented",
    503: "Service Unavailable", 504: "Server Time-out", 600: "Busy Everywhere", 603: "Decline",
    604: "Does Not Exist Anywhere", 606: "Not Acceptable",
}


class SipParseError(ValueError):
    """Datagrama que não é uma mensagem SIP válida."""


def _canon(name: str) -> str:
    n = name.strip()
    low = n.lower()
    if low in COMPACT_FORMS:
        return COMPACT_FORMS[low]
    if low in _CANON:
        return _CANON[low]
    return "-".join(p.capitalize() for p in low.split("-"))


def new_branch() -> str:
    return "z9hG4bK" + uuid.uuid4().hex[:16]


def new_tag() -> str:
    return uuid.uuid4().hex[:10]


def new_call_id(host: str) -> str:
    return f"{uuid.uuid4().hex}@{host}"


@dataclass
class SipMessage:
    """Requisição (``method`` + ``uri``) ou resposta (``status`` + ``reason``)."""

    method: str = ""
    uri: str = ""
    status: int = 0
    reason: str = ""
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""

    # --- tipo
    @property
    def is_request(self) -> bool:
        return bool(self.method)

    @property
    def is_response(self) -> bool:
        return not self.method

    # --- cabeçalhos
    def get(self, name: str, default: str | None = None) -> str | None:
        n = _canon(name)
        for k, v in self.headers:
            if k == n:
                return v
        return default

    def get_all(self, name: str) -> list[str]:
        n = _canon(name)
        return [v for k, v in self.headers if k == n]

    def get_list(self, name: str) -> list[str]:
        """Todos os valores, separando listas por vírgula (Via, Route, Record-Route, Contact)."""
        from softphone.domain.sip_uri import split_top_level

        out: list[str] = []
        for v in self.get_all(name):
            out.extend(split_top_level(v, ","))
        return out

    def set(self, name: str, value: str) -> None:
        n = _canon(name)
        out: list[tuple[str, str]] = []
        done = False
        for k, v in self.headers:
            if k == n:
                if not done:
                    out.append((n, value))
                    done = True
                continue
            out.append((k, v))
        if not done:
            out.append((n, value))
        self.headers = out

    def add(self, name: str, value: str) -> None:
        self.headers.append((_canon(name), value))

    def prepend(self, name: str, value: str) -> None:
        self.headers.insert(0, (_canon(name), value))

    def remove(self, name: str) -> None:
        n = _canon(name)
        self.headers = [h for h in self.headers if h[0] != n]

    # --- atalhos
    @property
    def call_id(self) -> str:
        return (self.get("Call-ID") or "").strip()

    @property
    def cseq(self) -> tuple[int, str]:
        return parse_cseq(self.get("CSeq") or "")

    @property
    def top_via(self) -> "Via | None":
        vias = self.get_list("Via")
        return parse_via(vias[0]) if vias else None

    @property
    def branch(self) -> str:
        v = self.top_via
        return v.branch if v else ""

    @property
    def text_body(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    # --- serialização
    def start_line(self) -> str:
        if self.is_request:
            return f"{self.method} {self.uri} SIP/2.0"
        return f"SIP/2.0 {self.status} {self.reason or REASONS.get(self.status, '')}".rstrip()

    def serialize(self) -> bytes:
        lines = [self.start_line()]
        for k, v in self.headers:
            if k == "Content-Length":
                continue
            lines.append(f"{k}: {v}")
        lines.append(f"Content-Length: {len(self.body)}")
        return (CRLF.join(lines) + CRLF + CRLF).encode("utf-8") + self.body

    def __bytes__(self) -> bytes:
        return self.serialize()


def parse_message(data: bytes | str) -> SipMessage:
    if isinstance(data, str):
        data = data.encode("utf-8")
    # keep-alives (CRLF CRLF) e lixo
    stripped = data.lstrip(b"\r\n")
    if not stripped:
        raise SipParseError("datagrama vazio (keep-alive)")
    sep = stripped.find(b"\r\n\r\n")
    sep_len = 4
    alt = stripped.find(b"\n\n")
    if sep < 0 or (0 <= alt < sep):
        if alt >= 0:
            sep, sep_len = alt, 2
    if sep < 0:
        head, body = stripped, b""
    else:
        head, body = stripped[:sep], stripped[sep + sep_len :]
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError:
        text = head.decode("latin-1")
    raw_lines = re.split(r"\r\n|\n", text)
    start = raw_lines[0].strip()
    if not start:
        raise SipParseError("linha inicial vazia")
    msg = SipMessage()
    m_resp = re.match(r"^SIP/2\.0\s+(\d{3})\s*(.*)$", start)
    if m_resp:
        msg.status = int(m_resp.group(1))
        msg.reason = m_resp.group(2).strip()
    else:
        m_req = re.match(r"^([A-Za-z0-9.!%*_+`'~-]+)\s+(\S+)\s+SIP/2\.0$", start)
        if not m_req:
            raise SipParseError(f"linha inicial inválida: {start[:60]!r}")
        msg.method = m_req.group(1).upper()
        msg.uri = m_req.group(2)
    # cabeçalhos com dobra (linha iniciada por espaço/tab continua a anterior)
    logical: list[str] = []
    for line in raw_lines[1:]:
        if not line:
            continue
        if line[0] in " \t" and logical:
            logical[-1] += " " + line.strip()
        else:
            logical.append(line)
    for line in logical:
        if ":" not in line:
            raise SipParseError(f"cabeçalho inválido: {line[:60]!r}")
        name, value = line.split(":", 1)
        msg.headers.append((_canon(name), value.strip()))
    length = msg.get("Content-Length")
    if length is not None and length.strip().isdigit():
        n = int(length.strip())
        if n <= len(body):
            body = body[:n]
        # se for maior (datagrama truncado), mantém o que veio
    msg.body = bytes(body)
    for required in ("Call-ID", "CSeq"):
        if msg.get(required) is None:
            raise SipParseError(f"cabeçalho obrigatório ausente: {required}")
    return msg


def parse_cseq(value: str) -> tuple[int, str]:
    parts = value.split()
    if len(parts) != 2 or not parts[0].isdigit():
        raise SipParseError(f"CSeq inválido: {value!r}")
    return int(parts[0]), parts[1].upper()


@dataclass(frozen=True)
class Via:
    transport: str
    host: str
    port: int | None
    params: tuple[tuple[str, str | None], ...]

    @property
    def branch(self) -> str:
        return self.param("branch") or ""

    def param(self, name: str) -> str | None:
        for k, v in self.params:
            if k.lower() == name.lower():
                return v if v is not None else ""
        return None


def parse_via(value: str) -> Via:
    m = re.match(r"^\s*SIP\s*/\s*2\.0\s*/\s*([A-Za-z]+)\s+([^;\s]+)\s*(.*)$", value)
    if not m:
        raise SipParseError(f"Via inválido: {value!r}")
    hostport = m.group(2)
    host, port = hostport, None
    if hostport.startswith("["):
        end = hostport.find("]")
        host = hostport[1:end]
        if hostport[end + 1 : end + 2] == ":":
            port = int(hostport[end + 2 :])
    elif ":" in hostport:
        host, p = hostport.rsplit(":", 1)
        port = int(p) if p.isdigit() else None
    params: list[tuple[str, str | None]] = []
    for p in m.group(3).split(";"):
        p = p.strip()
        if not p:
            continue
        if "=" in p:
            k, v = p.split("=", 1)
            params.append((k.strip(), v.strip()))
        else:
            params.append((p, None))
    return Via(m.group(1).upper(), host, port, tuple(params))
