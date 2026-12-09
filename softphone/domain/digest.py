"""HTTP Digest (RFC 2617 / RFC 2069) para SIP, apenas MD5. Puro."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass

__all__ = ["Challenge", "DigestError", "UnsupportedAlgorithm", "parse_challenge", "compute_response",
           "build_authorization", "parse_auth_params", "new_cnonce"]


class DigestError(ValueError):
    pass


class UnsupportedAlgorithm(DigestError):
    def __init__(self, algorithm: str) -> None:
        self.algorithm = algorithm
        super().__init__(f"algoritmo {algorithm} não suportado")


@dataclass(frozen=True)
class Challenge:
    realm: str
    nonce: str
    opaque: str | None = None
    algorithm: str = "MD5"
    qop: tuple[str, ...] = ()
    stale: bool = False
    domain: str | None = None


_PARAM_RE = re.compile(r'\s*([A-Za-z0-9_\-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^,\s]*))\s*(?:,|$)')


def parse_auth_params(text: str) -> dict[str, str]:
    """``Digest a=b, c="d"`` -> ``{"a": "b", "c": "d"}`` (chaves em minúsculas)."""
    body = text.strip()
    m = re.match(r"^[A-Za-z]+\s+(.*)$", body, re.S)
    if m:
        body = m.group(1)
    out: dict[str, str] = {}
    pos = 0
    while pos < len(body):
        m = _PARAM_RE.match(body, pos)
        if not m:
            break
        key = m.group(1).lower()
        val = m.group(2) if m.group(2) is not None else m.group(3)
        if m.group(2) is not None:
            val = re.sub(r"\\(.)", r"\1", val)
        out[key] = val
        pos = m.end()
    return out


def parse_challenge(header: str) -> Challenge:
    if not header.strip().lower().startswith("digest"):
        raise DigestError(f"esquema de autenticação não suportado: {header.split()[0] if header.split() else ''}")
    p = parse_auth_params(header)
    if "realm" not in p or "nonce" not in p:
        raise DigestError("desafio sem realm/nonce")
    algorithm = p.get("algorithm", "MD5").strip()
    qops = tuple(q.strip().lower() for q in p.get("qop", "").split(",") if q.strip())
    return Challenge(
        realm=p["realm"], nonce=p["nonce"], opaque=p.get("opaque"), algorithm=algorithm, qop=qops,
        stale=p.get("stale", "").lower() == "true", domain=p.get("domain"),
    )


def _md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8"), usedforsecurity=False).hexdigest()  # noqa: S324 - exigido pelo SIP


def new_cnonce() -> str:
    return secrets.token_hex(8)


def compute_response(*, username: str, realm: str, password: str, method: str, uri: str, nonce: str,
                     qop: str | None = None, nc: str = "00000001", cnonce: str = "", algorithm: str = "MD5") -> str:
    algo = algorithm.upper()
    if algo not in ("MD5", "MD5-SESS"):
        raise UnsupportedAlgorithm(algorithm)
    ha1 = _md5(f"{username}:{realm}:{password}")
    if algo == "MD5-SESS":
        ha1 = _md5(f"{ha1}:{nonce}:{cnonce}")
    ha2 = _md5(f"{method}:{uri}")
    if qop in ("auth", "auth-int"):
        if qop == "auth-int":
            raise UnsupportedAlgorithm("qop=auth-int")
        return _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return _md5(f"{ha1}:{nonce}:{ha2}")  # RFC 2069


def build_authorization(ch: Challenge, *, username: str, password: str, method: str, uri: str,
                        nc: int = 1, cnonce: str | None = None) -> str:
    """Valor do cabeçalho Authorization/Proxy-Authorization. Levanta ``UnsupportedAlgorithm``."""
    algo = (ch.algorithm or "MD5").upper()
    if algo not in ("MD5", "MD5-SESS"):
        raise UnsupportedAlgorithm(ch.algorithm)
    qop = "auth" if "auth" in ch.qop else None
    if ch.qop and qop is None:
        raise UnsupportedAlgorithm("qop=" + ",".join(ch.qop))
    nc_s = f"{nc:08x}"
    cn = (cnonce or new_cnonce()) if (qop or algo == "MD5-SESS") else ""
    resp = compute_response(username=username, realm=ch.realm, password=password, method=method, uri=uri,
                            nonce=ch.nonce, qop=qop, nc=nc_s, cnonce=cn, algorithm=algo)
    parts = [f'username="{username}"', f'realm="{ch.realm}"', f'nonce="{ch.nonce}"', f'uri="{uri}"',
             f'response="{resp}"', f"algorithm={ch.algorithm or 'MD5'}"]
    if qop:
        parts += [f"qop={qop}", f"nc={nc_s}", f'cnonce="{cn}"']
    elif algo == "MD5-SESS":
        parts.append(f'cnonce="{cn}"')
    if ch.opaque is not None:
        parts.append(f'opaque="{ch.opaque}"')
    return "Digest " + ", ".join(parts)
