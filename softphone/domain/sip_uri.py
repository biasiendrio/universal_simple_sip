"""URIs SIP e name-addr (RFC 3261 §19, §25). Puro."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote

__all__ = ["SipUri", "NameAddr", "SipUriError", "parse_uri", "parse_name_addr", "parse_name_addr_list",
           "format_uri", "user_part_for_dial", "dial_uri", "split_top_level"]


class SipUriError(ValueError):
    """URI ou name-addr inválido."""


@dataclass(frozen=True)
class SipUri:
    scheme: str = "sip"
    user: str = ""  # decodificado (sem %xx)
    host: str = ""
    port: int | None = None
    params: tuple[tuple[str, str | None], ...] = ()
    headers: str = ""

    def param(self, name: str) -> str | None:
        """Valor do parâmetro (``""`` para parâmetro sem valor, ``None`` se ausente)."""
        low = name.lower()
        for k, v in self.params:
            if k.lower() == low:
                return "" if v is None else v
        return None

    def has_param(self, name: str) -> bool:
        return self.param(name) is not None

    def __str__(self) -> str:
        return format_uri(self)

    @property
    def hostport(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}" if self.port else host

    @property
    def aor(self) -> str:
        """``user@host`` (sem porta nem parâmetros)."""
        return f"{self.user}@{self.host}" if self.user else self.host


def format_uri(u: SipUri) -> str:
    out = f"{u.scheme}:"
    if u.user:
        out += quote(u.user, safe="!$&'()*+,;=:-._~") + "@"
    out += u.hostport
    for k, v in u.params:
        out += f";{k}" if v is None else f";{k}={v}"
    if u.headers:
        out += "?" + u.headers
    return out


def parse_uri(text: str) -> SipUri:
    text = text.strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):(.*)$", text)
    if not m:
        raise SipUriError(f"URI sem esquema: {text!r}")
    scheme = m.group(1).lower()
    rest = m.group(2)
    headers = ""
    if "?" in rest:
        rest, headers = rest.split("?", 1)
    parts = rest.split(";")
    main = parts[0]
    params: list[tuple[str, str | None]] = []
    for p in parts[1:]:
        if not p:
            continue
        if "=" in p:
            k, v = p.split("=", 1)
            params.append((k, v))
        else:
            params.append((p, None))
    user = ""
    hostport = main
    if "@" in main:
        userinfo, hostport = main.rsplit("@", 1)
        user = unquote(userinfo.split(":", 1)[0])
    host, port = hostport, None
    if hostport.startswith("["):
        end = hostport.find("]")
        if end < 0:
            raise SipUriError(f"IPv6 sem fechamento: {text!r}")
        host = hostport[1:end]
        tail = hostport[end + 1 :]
        if tail.startswith(":") and tail[1:].isdigit():
            port = int(tail[1:])
    elif ":" in hostport:
        h, p = hostport.rsplit(":", 1)
        if p.isdigit():
            host, port = h, int(p)
        elif p == "":
            host = h
        else:
            raise SipUriError(f"Porta inválida: {text!r}")
    if not host:
        raise SipUriError(f"URI sem host: {text!r}")
    return SipUri(scheme=scheme, user=user, host=host, port=port, params=tuple(params), headers=headers)


@dataclass(frozen=True)
class NameAddr:
    display_name: str
    uri: SipUri
    params: tuple[tuple[str, str | None], ...] = field(default_factory=tuple)

    def param(self, name: str) -> str | None:
        low = name.lower()
        for k, v in self.params:
            if k.lower() == low:
                return "" if v is None else v
        return None

    @property
    def tag(self) -> str | None:
        return self.param("tag")

    def with_param(self, name: str, value: str | None = "") -> "NameAddr":
        params = tuple((k, v) for k, v in self.params if k.lower() != name.lower())
        return NameAddr(self.display_name, self.uri, params + ((name, value or None),))

    def __str__(self) -> str:
        return format_name_addr(self)


def _quote_display(name: str) -> str:
    if not name:
        return ""
    if re.fullmatch(r"[A-Za-z0-9\-.!%*_+`'~ ]+", name) and not name.startswith(" "):
        return name + " "
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '" '


def format_name_addr(n: NameAddr, *, always_brackets: bool = True) -> str:
    out = f"{_quote_display(n.display_name)}<{format_uri(n.uri)}>"
    for k, v in n.params:
        out += f";{k}" if v is None else f";{k}={v}"
    return out


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """Separa por ``sep`` fora de aspas e de ``<...>``."""
    parts: list[str] = []
    cur: list[str] = []
    in_q = False
    depth = 0
    i = 0
    while i < len(text):
        c = text[i]
        if in_q:
            cur.append(c)
            if c == "\\" and i + 1 < len(text):
                cur.append(text[i + 1])
                i += 1
            elif c == '"':
                in_q = False
        elif c == '"':
            in_q = True
            cur.append(c)
        elif c == "<":
            depth += 1
            cur.append(c)
        elif c == ">":
            depth = max(0, depth - 1)
            cur.append(c)
        elif c == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    tail = "".join(cur).strip()
    if tail or parts:
        parts.append(tail)
    return [p for p in parts if p]


def _parse_params(text: str) -> tuple[tuple[str, str | None], ...]:
    params: list[tuple[str, str | None]] = []
    for p in split_top_level(text, ";"):
        if "=" in p:
            k, v = p.split("=", 1)
            params.append((k.strip(), v.strip()))
        elif p:
            params.append((p.strip(), None))
    return tuple(params)


def parse_name_addr(text: str) -> NameAddr:
    """Interpreta ``"Nome" <sip:u@h>;tag=x`` ou o formato addr-spec (``sip:u@h;tag=x``)."""
    text = text.strip()
    lt = -1
    in_q = False
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\" and in_q:
            i += 2
            continue
        if c == '"':
            in_q = not in_q
        elif c == "<" and not in_q:
            lt = i
            break
        i += 1
    if lt >= 0:
        gt = text.find(">", lt)
        if gt < 0:
            raise SipUriError(f"name-addr sem '>': {text!r}")
        display = text[:lt].strip()
        if display.startswith('"') and display.endswith('"') and len(display) >= 2:
            display = re.sub(r"\\(.)", r"\1", display[1:-1])
        uri = parse_uri(text[lt + 1 : gt])
        tail = text[gt + 1 :].strip()
        params = _parse_params(tail.lstrip(";")) if tail.startswith(";") else ()
        return NameAddr(display, uri, params)
    # addr-spec: parâmetros após ';' pertencem ao cabeçalho
    head, _, tail = text.partition(";")
    uri = parse_uri(head)
    return NameAddr("", uri, _parse_params(tail) if tail else ())


def parse_name_addr_list(text: str) -> list[NameAddr]:
    return [parse_name_addr(p) for p in split_top_level(text, ",")]


def user_part_for_dial(number: str) -> str:
    """Normaliza o número digitado: remove espaços, hífens, pontos, sublinhados e parênteses.

    Endereços SIP (``sip:...`` ou com ``@``) só têm as pontas aparadas: o host é preservado.
    """
    raw = (number or "").strip()
    if "@" in raw or re.match(r"^sips?:", raw, re.IGNORECASE):
        return raw
    cleaned = re.sub(r"[\s\-()._]", "", raw)
    return cleaned if cleaned else raw


def dial_uri(user: str, domain: str) -> str:
    """URI de destino a partir do texto já normalizado por ``user_part_for_dial``.

    Com ``@`` (ou ``sip:``) o endereço é usado como veio; senão monta ``sip:user@domain``.
    """
    if "@" in user:
        return user if user.lower().startswith("sip:") else f"sip:{user}"
    return format_uri(SipUri(user=user, host=domain))
