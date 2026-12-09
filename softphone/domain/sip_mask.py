"""Mascaramento de segredos em mensagens SIP para o trace (spec v2, §7.3). Puro.

Mascara ``response`` e ``cnonce`` (Authorization/Proxy-Authorization) e ``rspauth``
(Authentication-Info). Mantém username, realm, nonce, uri, algorithm, qop, nc, opaque.
Cabeçalhos de autenticação malformados são mascarados por inteiro.
"""

from __future__ import annotations

import re

__all__ = ["mask_sip_message", "mask_auth_value", "FULL_MASK"]

FULL_MASK = "<cabeçalho de autenticação mascarado por inteiro>"
_SECRET_PARAMS = {
    "authorization": {"response", "cnonce"},
    "proxy-authorization": {"response", "cnonce"},
    "authentication-info": {"rspauth"},
}
_HEADER_RE = re.compile(r"^(\s*)(authorization|proxy-authorization|authentication-info)(\s*):(.*)$", re.I | re.S)
_KEY_RE = re.compile(r"[A-Za-z0-9_\-.!%*+`'~]+")


def _parse_params(text: str) -> list[tuple[str, str, bool]] | None:
    """Lista ``(chave, valor, com_aspas)``; ``None`` se malformado."""
    out: list[tuple[str, str, bool]] = []
    i, n = 0, len(text)
    while i < n:
        while i < n and text[i] in " \t,":
            i += 1
        if i >= n:
            break
        m = _KEY_RE.match(text, i)
        if not m:
            return None
        key = m.group(0)
        i = m.end()
        while i < n and text[i] in " \t":
            i += 1
        if i >= n or text[i] != "=":
            return None
        i += 1
        while i < n and text[i] in " \t":
            i += 1
        if i < n and text[i] == '"':
            j = i + 1
            buf: list[str] = []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j : j + 2])
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            if j >= n:
                return None  # aspas sem fechamento
            out.append((key, "".join(buf), True))
            i = j + 1
        else:
            j = i
            while j < n and text[j] not in ",":
                j += 1
            out.append((key, text[i:j].strip(), False))
            i = j
        while i < n and text[i] in " \t":
            i += 1
        if i < n and text[i] != ",":
            return None
    return out


def mask_auth_value(header_name: str, value: str) -> str:
    secret = _SECRET_PARAMS[header_name.lower()]
    v = value.strip()
    scheme = ""
    rest = v
    if header_name.lower() != "authentication-info":
        m = re.match(r"^([A-Za-z][A-Za-z0-9\-]*)\s+(.*)$", v, re.S)
        if not m:
            return FULL_MASK
        scheme, rest = m.group(1), m.group(2)
    params = _parse_params(rest)
    if not params:
        return FULL_MASK
    parts = []
    for key, val, quoted in params:
        if key.lower() in secret:
            parts.append(f'{key}="***"' if quoted else f"{key}=***")
        else:
            parts.append(f'{key}="{val}"' if quoted else f"{key}={val}")
    body = ", ".join(parts)
    return f"{scheme} {body}" if scheme else body


def mask_sip_message(raw: bytes | str) -> str:
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else raw
    pieces = re.split(r"(\r\n|\n)", text)  # [linha, sep, linha, sep, ...]
    lines = pieces[0::2]
    seps = pieces[1::2] + [""]
    out: list[str] = []
    in_headers = True
    i = 0
    while i < len(lines):
        line = lines[i]
        sep = seps[i]
        if in_headers and i > 0 and line == "":
            in_headers = False
            out.append(line + sep)
            i += 1
            continue
        if in_headers and i > 0:
            m = _HEADER_RE.match(line)
            if m:
                # junta linhas de continuação (dobra)
                value = m.group(4)
                j = i + 1
                while j < len(lines) and lines[j][:1] in (" ", "\t") and lines[j] != "":
                    value += " " + lines[j].strip()
                    sep = seps[j]
                    j += 1
                name = m.group(2)
                masked = mask_auth_value(name, value)
                out.append(f"{m.group(1)}{name}{m.group(3)}: {masked}{sep}")
                i = j
                continue
        out.append(line + sep)
        i += 1
    return "".join(out)
