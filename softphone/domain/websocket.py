"""WebSocket (RFC 6455) para SIP sobre WS (RFC 7118). Python puro: sem socket, sem threads, sem aleatoriedade.

- ``parse_ws_url``: valida e decompõe ``ws://`` / ``wss://``.
- ``build_handshake`` / ``compute_accept`` / ``parse_handshake_response``: abertura da conexão (HTTP Upgrade).
- ``encode_frame``: quadro do cliente (sempre mascarado; a chave de 4 bytes vem por parâmetro).
- ``FrameParser``: leitor incremental de quadros do servidor.
- ``encode_close`` / ``parse_close``: payload do quadro Close.
"""

from __future__ import annotations

import base64
import hashlib
import struct
from typing import NamedTuple
from urllib.parse import urlsplit

__all__ = [
    "WS_GUID", "MAX_HEADER", "MAX_MESSAGE", "OP_CONT", "OP_TEXT", "OP_BINARY", "OP_CLOSE", "OP_PING", "OP_PONG",
    "WsUrl", "WsUrlError", "WsHandshakeError", "WsProtocolError", "WsFrame", "FrameParser",
    "parse_ws_url", "build_handshake", "compute_accept", "find_header_end", "parse_handshake_response",
    "encode_frame", "encode_close", "parse_close", "URL_ERROR_MESSAGE",
]

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HEADER = 16 * 1024  # cabeçalho HTTP da resposta do handshake
MAX_MESSAGE = 65535  # mensagem (já remontada) do servidor
MAX_URL = 2048

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
_DATA_OPS = (OP_TEXT, OP_BINARY)
_CONTROL_OPS = (OP_CLOSE, OP_PING, OP_PONG)

URL_ERROR_MESSAGE = ("O endereço WebSocket deve começar com ws:// ou wss:// e ter o servidor, "
                     "por exemplo wss://pbx.exemplo.com:8089/ws.")


class WsUrlError(ValueError):
    """URL WebSocket inválida (a mensagem já está em pt-BR)."""


class WsHandshakeError(ValueError):
    """Resposta de handshake recusada (mensagem em pt-BR, com o código HTTP quando houver)."""


class WsProtocolError(Exception):
    """Violação do protocolo pelo servidor. ``code`` é o código Close sugerido (1002, 1007, 1009...)."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------- URL
class WsUrl(NamedTuple):
    scheme: str  # "ws" ou "wss"
    host: str
    port: int
    target: str  # caminho + consulta para a linha GET ("/" se vazio)
    secure: bool

    @property
    def authority(self) -> str:
        """Valor do cabeçalho Host (porta só se não for a padrão do esquema)."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        default = 443 if self.secure else 80
        return host if self.port == default else f"{host}:{self.port}"

    @property
    def display(self) -> str:
        """``host:porta`` para logs (nunca inclui caminho nem consulta)."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


def parse_ws_url(url: str) -> WsUrl:
    """Decompõe e valida ``ws://`` / ``wss://``. Levanta ``WsUrlError``."""
    if not isinstance(url, str):
        raise WsUrlError(URL_ERROR_MESSAGE)
    raw = url.strip()
    if (not raw or len(raw) > MAX_URL or not raw.isascii() or "#" in raw
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in raw)):
        raise WsUrlError(URL_ERROR_MESSAGE)
    try:
        parts = urlsplit(raw)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise WsUrlError(URL_ERROR_MESSAGE) from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in ("ws", "wss") or not host or "@" in parts.netloc or parts.fragment:
        raise WsUrlError(URL_ERROR_MESSAGE)
    secure = scheme == "wss"
    if port is None:
        port = 443 if secure else 80
    if not 1 <= port <= 65535:
        raise WsUrlError(URL_ERROR_MESSAGE)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return WsUrl(scheme, host, port, target, secure)


# --------------------------------------------------------------------------- handshake
def compute_accept(key: str) -> str:
    """``Sec-WebSocket-Accept`` esperado para ``key`` (RFC 6455 §4.2.2)."""
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")


def build_handshake(url: WsUrl, key: str, user_agent: str = "") -> bytes:
    """Requisição GET de upgrade. Sem ``Origin`` (decisão da spec). ``key``: base64 de 16 bytes aleatórios."""
    lines = [
        f"GET {url.target} HTTP/1.1",
        f"Host: {url.authority}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
        "Sec-WebSocket-Protocol: sip",
    ]
    if user_agent:
        lines.append(f"User-Agent: {user_agent}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")


def find_header_end(buf: bytes) -> int:
    """Posição logo após ``\\r\\n\\r\\n`` ou -1. Levanta ``WsHandshakeError`` se o cabeçalho passar de 16 KiB."""
    i = buf.find(b"\r\n\r\n")
    if i < 0:
        if len(buf) > MAX_HEADER:
            raise WsHandshakeError("A resposta do servidor WebSocket é grande demais.")
        return -1
    if i + 4 > MAX_HEADER:
        raise WsHandshakeError("A resposta do servidor WebSocket é grande demais.")
    return i + 4


def parse_handshake_response(header: bytes, key: str) -> None:
    """Confere a resposta (só o cabeçalho, até ``\\r\\n\\r\\n``). Levanta ``WsHandshakeError`` com mensagem pt-BR."""
    if len(header) > MAX_HEADER:
        raise WsHandshakeError("A resposta do servidor WebSocket é grande demais.")
    text = header.decode("latin-1")
    lines = text.split("\r\n")
    status_line = lines[0].strip()
    bits = status_line.split(None, 2)
    if len(bits) < 2 or not bits[0].upper().startswith("HTTP/") or not bits[1].isdigit():
        raise WsHandshakeError("O servidor não respondeu como um servidor WebSocket.")
    code = int(bits[1])
    reason = bits[2].strip() if len(bits) > 2 else ""
    if code != 101:
        shown = f"{code} {reason}".strip()
        raise WsHandshakeError(f"O servidor recusou a conexão WebSocket (HTTP {shown}).")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        if not sep:
            continue
        headers.setdefault(name.strip().lower(), value.strip())
    if headers.get("upgrade", "").lower() != "websocket":
        raise WsHandshakeError("O servidor não aceitou o upgrade para WebSocket (HTTP 101 sem Upgrade).")
    if "upgrade" not in [t.strip().lower() for t in headers.get("connection", "").split(",")]:
        raise WsHandshakeError("O servidor não aceitou o upgrade para WebSocket (HTTP 101 sem Connection: Upgrade).")
    if headers.get("sec-websocket-accept", "") != compute_accept(key):
        raise WsHandshakeError("O servidor WebSocket respondeu com uma chave de aceite inválida (HTTP 101).")
    proto = [t.strip().lower() for t in headers.get("sec-websocket-protocol", "").split(",") if t.strip()]
    if proto != ["sip"]:
        raise WsHandshakeError("O servidor WebSocket não aceitou o subprotocolo sip (HTTP 101).")


# --------------------------------------------------------------------------- quadros
def encode_frame(opcode: int, payload: bytes, mask_key: bytes, *, fin: bool = True) -> bytes:
    """Quadro do cliente (sempre mascarado). ``mask_key``: 4 bytes. Controle: payload <= 125 e ``fin``."""
    if len(mask_key) != 4:
        raise ValueError("a chave de máscara deve ter 4 bytes")
    if opcode in _CONTROL_OPS and (len(payload) > 125 or not fin):
        raise ValueError("quadro de controle: até 125 bytes e sem fragmentar")
    if not 0 <= opcode <= 0xF:
        raise ValueError("opcode inválido")
    n = len(payload)
    first = (0x80 if fin else 0) | opcode
    if n < 126:
        head = struct.pack("!BB", first, 0x80 | n)
    elif n <= 0xFFFF:
        head = struct.pack("!BBH", first, 0x80 | 126, n)
    else:
        head = struct.pack("!BBQ", first, 0x80 | 127, n)
    return head + mask_key + _mask(payload, mask_key)


def _mask(data: bytes, key: bytes) -> bytes:
    n = len(data)
    if not n:
        return b""
    stream = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(n, "big")


class WsFrame(NamedTuple):
    """Mensagem completa (texto/binário, já remontada) ou quadro de controle."""

    opcode: int
    payload: bytes


class FrameParser:
    """Leitor incremental de quadros do SERVIDOR. ``feed(bytes)`` devolve a lista de ``WsFrame`` completos.

    Regras: quadro mascarado, bits RSV, opcode desconhecido, controle fragmentado ou > 125 bytes, continuação sem
    início, nova mensagem no meio de outra, mensagem > 65535 bytes e texto que não é UTF-8 estrito levantam
    ``WsProtocolError``. Fragmentos de dados são remontados.
    """

    def __init__(self, max_message: int = MAX_MESSAGE) -> None:
        self.max_message = max_message
        self._buf = bytearray()
        self._frag_op: int | None = None
        self._frag = bytearray()

    def feed(self, data: bytes) -> list[WsFrame]:
        self._buf += data
        out: list[WsFrame] = []
        while True:
            frame = self._next()
            if frame is None:
                return out
            fin, opcode, payload = frame
            msg = self._on_frame(fin, opcode, payload)
            if msg is not None:
                out.append(msg)

    def _next(self) -> tuple[bool, int, bytes] | None:
        buf = self._buf
        if len(buf) < 2:
            return None
        b0, b1 = buf[0], buf[1]
        if b0 & 0x70:
            raise WsProtocolError(1002, "bits reservados em uso")
        if b1 & 0x80:
            raise WsProtocolError(1002, "quadro do servidor mascarado")
        opcode = b0 & 0x0F
        if opcode not in _DATA_OPS and opcode not in _CONTROL_OPS and opcode != OP_CONT:
            raise WsProtocolError(1002, f"opcode inválido ({opcode})")
        fin = bool(b0 & 0x80)
        length = b1 & 0x7F
        pos = 2
        if length == 126:
            if len(buf) < 4:
                return None
            length = struct.unpack("!H", bytes(buf[2:4]))[0]
            pos = 4
        elif length == 127:
            if len(buf) < 10:
                return None
            length = struct.unpack("!Q", bytes(buf[2:10]))[0]
            pos = 10
        if opcode in _CONTROL_OPS and (length > 125 or not fin):
            raise WsProtocolError(1002, "quadro de controle inválido")
        if length > self.max_message:
            raise WsProtocolError(1009, "mensagem grande demais")
        if len(buf) < pos + length:
            return None
        payload = bytes(buf[pos:pos + length])
        del buf[:pos + length]
        return fin, opcode, payload

    def _on_frame(self, fin: bool, opcode: int, payload: bytes) -> WsFrame | None:
        if opcode in _CONTROL_OPS:
            return WsFrame(opcode, payload)
        if opcode == OP_CONT:
            if self._frag_op is None:
                raise WsProtocolError(1002, "continuação sem início de mensagem")
            self._frag += payload
            if len(self._frag) > self.max_message:
                raise WsProtocolError(1009, "mensagem grande demais")
            if not fin:
                return None
            op, data = self._frag_op, bytes(self._frag)
            self._frag_op, self._frag = None, bytearray()
            return self._finish(op, data)
        if self._frag_op is not None:
            raise WsProtocolError(1002, "nova mensagem antes de terminar a anterior")
        if fin:
            return self._finish(opcode, payload)
        self._frag_op, self._frag = opcode, bytearray(payload)
        return None

    @staticmethod
    def _finish(opcode: int, data: bytes) -> WsFrame:
        if opcode == OP_TEXT:
            try:
                data.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise WsProtocolError(1007, "texto não é UTF-8 válido") from exc
        return WsFrame(opcode, data)


# --------------------------------------------------------------------------- close
def encode_close(code: int = 1000, reason: str = "") -> bytes:
    """Payload do Close: código (2 bytes) + motivo UTF-8 (cortado para caber em 125 bytes)."""
    raw = reason.encode("utf-8")[:123]
    while raw:
        try:
            raw.decode("utf-8")
            break
        except UnicodeDecodeError:
            raw = raw[:-1]
    return struct.pack("!H", code) + raw


def parse_close(payload: bytes) -> tuple[int, str]:
    """(código, motivo). Payload vazio = 1005. Levanta ``WsProtocolError`` se inválido."""
    if not payload:
        return 1005, ""
    if len(payload) == 1:
        raise WsProtocolError(1002, "quadro Close inválido")
    code = struct.unpack("!H", payload[:2])[0]
    if code < 1000 or code in (1004, 1005, 1006) or 1015 <= code < 3000 or code >= 5000:
        raise WsProtocolError(1002, f"código Close inválido ({code})")
    try:
        reason = payload[2:].decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WsProtocolError(1007, "motivo do Close não é UTF-8 válido") from exc
    return code, reason
