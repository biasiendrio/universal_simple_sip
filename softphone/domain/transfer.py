"""Transferência cega (RFC 3515): validação do destino e análise de NOTIFY ``refer``. Python puro."""

from __future__ import annotations

import re

from softphone.domain.sip_uri import SipUriError, dial_uri, parse_uri, user_part_for_dial

__all__ = ["TransferTargetError", "normalize_refer_target", "parse_sipfrag", "parse_subscription_state",
           "is_refer_event", "MAX_TARGET_LEN"]

MAX_TARGET_LEN = 256
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_FORBIDDEN = re.compile(r'[<>"\s]')
_STATUS_LINE = re.compile(r"^SIP/2\.0\s+(\d{3})(?:\s+(.*))?$", re.IGNORECASE)


class TransferTargetError(ValueError):
    """Destino de transferência inválido (mensagem em português, pronta para a UI)."""


def normalize_refer_target(text: str, default_domain: str) -> str:
    """Devolve a URI para o ``Refer-To`` (sem ``<>``) ou levanta ``TransferTargetError``."""
    raw = text if isinstance(text, str) else ""
    if not raw.strip():
        raise TransferTargetError("Informe o destino da transferência")
    if len(raw) > MAX_TARGET_LEN:
        raise TransferTargetError("Destino longo demais")
    if _CONTROL.search(raw.strip()):
        raise TransferTargetError("O destino contém caracteres inválidos")
    user = user_part_for_dial(raw)
    if _FORBIDDEN.search(user):
        raise TransferTargetError("O destino contém caracteres inválidos")
    if not user or user.lower() in ("sip:", "sips:"):
        raise TransferTargetError("Informe o destino da transferência")
    uri = dial_uri(user, default_domain)
    if len(uri) > MAX_TARGET_LEN:
        raise TransferTargetError("Destino longo demais")
    try:
        parse_uri(uri)
    except SipUriError:
        raise TransferTargetError("Destino inválido") from None
    return uri


def parse_sipfrag(body: bytes | str | None) -> tuple[int, str] | None:
    """Primeira linha de um ``message/sipfrag`` (``SIP/2.0 180 Ringing``) -> (código, razão)."""
    if body is None:
        return None
    text = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = _STATUS_LINE.match(line)
        if m is None:
            return None
        return int(m.group(1)), (m.group(2) or "").strip()
    return None


def parse_subscription_state(value: str | None) -> tuple[str, str]:
    """``terminated;reason=noresource`` -> (``terminated``, ``noresource``). Estado em minúsculas."""
    parts = [p.strip() for p in (value or "").split(";")]
    state = parts[0].lower() if parts and parts[0] else ""
    reason = ""
    for p in parts[1:]:
        k, _, v = p.partition("=")
        if k.strip().lower() == "reason":
            reason = v.strip().strip('"').lower()
    return state, reason


def is_refer_event(value: str | None) -> bool:
    """``Event: refer`` (com ou sem ``;id=``)."""
    return (value or "").split(";")[0].strip().lower() == "refer"
