"""Formatação de textos da UI (puro: sem Tk). Textos em pt-BR."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from enum import Enum

from softphone.domain.enums import CallState, RegState

CALL_STATE_TEXT: dict[CallState, str] = {
    CallState.IDLE: "Livre",
    CallState.DIALING: "Discando...",
    CallState.RINGING: "Chamando...",
    CallState.INCOMING: "Recebendo chamada",
    CallState.ANSWERING: "Atendendo...",
    CallState.CONNECTED: "Em chamada",
    CallState.HELD: "Em espera",
    CallState.TERMINATING: "Encerrando...",
    CallState.CANCELLING: "Cancelando...",
    CallState.ENDED: "Encerrada",
}

REG_STATE_TEXT: dict[RegState, str] = {
    RegState.UNREGISTERED: "Não registrada",
    RegState.REGISTERING: "Registrando...",
    RegState.REGISTERED: "Registrada",
    RegState.FAILED: "Falhou",
    RegState.UNREGISTERING: "Cancelando registro...",
}

END_REASON_TEXT: dict[str, str] = {
    "LOCAL_HANGUP": "Encerrada por você",
    "REMOTE_HANGUP": "Encerrada pelo outro lado",
    "CANCELLED": "Cancelada",
    "REJECTED_LOCAL": "Rejeitada por você",
    "REJECTED_REMOTE": "Rejeitada pelo destino",
    "BUSY": "Ocupado",
    "MISSED": "Não atendida",
    "TIMEOUT": "Sem resposta",
    "NETWORK_ERROR": "Erro de rede",
    "FAILED": "Falhou",
    "TRANSFERRED": "Transferida",
}

DIRECTION_TEXT: dict[str, str] = {"in": "Recebida", "out": "Realizada", "missed": "Perdida"}

# Chave de cor do chip de registro -> campo da paleta (``theme.chip_color`` resolve a cor). O texto do estado sempre acompanha a cor.
CHIP_COLORS: dict[str, str] = {
    "gray": "dot_gray",
    "yellow": "dot_yellow",
    "green": "dot_green",
    "red": "dot_red",
}


def format_duration(seconds: float | int | None) -> str:
    """``mm:ss`` (ou ``h:mm:ss`` a partir de 1 hora)."""
    total = max(0, int(seconds or 0))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def elapsed_text(connected_at: float | None, now: float) -> str:
    """Cronômetro a partir de ``connected_at`` (``time.time()``); vazio se não conectou."""
    if connected_at is None:
        return ""
    return format_duration(now - connected_at)


def display_name(remote_name: str, remote_number: str) -> str:
    name = (remote_name or "").strip()
    number = (remote_number or "").strip()
    if name and number and name != number:
        return f"{name} ({number})"
    return name or number or "Desconhecido"


def call_state_text(
    state: CallState,
    *,
    waiting: bool = False,
    early_media: bool = False,
    remote_hold: bool = False,
    reason: str = "",
) -> str:
    if state == CallState.INCOMING and waiting:
        return "Chamada em espera (toque)"
    if state == CallState.RINGING and early_media:
        return "Chamando (áudio do servidor)"
    if state == CallState.CONNECTED and remote_hold:
        return "Em chamada (outro lado em espera)"
    text = CALL_STATE_TEXT.get(state, str(state))
    if state == CallState.ENDED and reason:
        text = f"{text}: {reason}"
    return text


def transfer_status_text(state: str, target: str = "", detail: str = "") -> str:
    """Texto da transferência em andamento (vazio se não há)."""
    if not state:
        return ""
    who = (target or "").strip()
    text = f"Transferindo para {who}" if who else "Transferindo"
    if state == "ACCEPTED" and detail:
        return f"{text}: {detail}"
    return f"{text}..."


def reg_state_text(state: RegState) -> str:
    return REG_STATE_TEXT.get(state, str(state))


def reg_path_text(path: str, fallback: bool = False) -> str:
    """Caminho do registro para a interface (sem ':'; o chip da barra corta o texto no primeiro ':')."""
    if path == "ws":
        return "WebSocket"
    if path == "sip":
        return "SIP (WebSocket falhou)" if fallback else "SIP"
    return ""


def reg_chip_color(state: RegState, enabled: bool = True) -> str:
    """Chave da cor do chip: cinza, amarelo, verde ou vermelho."""
    if not enabled:
        return "gray"
    if state == RegState.REGISTERED:
        return "green"
    if state in (RegState.REGISTERING, RegState.UNREGISTERING):
        return "yellow"
    if state == RegState.FAILED:
        return "red"
    return "gray"


def _enum_text(value: object) -> str:
    if value is None:
        return ""
    return value.value if isinstance(value, Enum) else str(value)


def end_reason_text(reason: object, code: int | None = None) -> str:
    key = _enum_text(reason)
    text = END_REASON_TEXT.get(key, key)
    if code and text:
        return f"{text} ({code})"
    return text


def history_direction_text(direction: object) -> str:
    key = _enum_text(direction)
    return DIRECTION_TEXT.get(key, key)


def history_result_text(direction: object, end_reason: object, code: int | None = None) -> str:
    key = _enum_text(end_reason)
    if not key:
        return "Perdida" if _enum_text(direction) == "missed" else "Concluída"
    return end_reason_text(key, code)


def format_started_at(iso: str, tz: timezone | None = None, *, short: bool = False) -> str:
    """ISO-8601 UTC -> ``dd/mm/aaaa HH:MM`` no fuso local (ou ``tz``); ``short=True`` -> ``dd/mm HH:MM`` (tabelas estreitas)."""
    if not iso:
        return ""
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(tz).strftime("%d/%m %H:%M" if short else "%d/%m/%Y %H:%M")


def account_endpoint(username: str, domain: str, server: str = "") -> str:
    host = (domain or server or "").strip()
    return f"{username}@{host}" if host else username


def account_label_of(label: str, username: str, domain: str, server: str = "") -> str:
    return (label or "").strip() or account_endpoint(username, domain, server)


def waiting_banner(remote_name: str, remote_number: str, account_label: str) -> str:
    who = display_name(remote_name, remote_number)
    if account_label:
        return f"Chamada em espera de {who} na conta {account_label}"
    return f"Chamada em espera de {who}"


def secret_warning(kind: str, location: str) -> tuple[str, str]:
    """Texto do aviso de senha (spec §3.5): (linha de armazenamento, linha de rede)."""
    if kind == "keyring":
        first = f"A senha é guardada no chaveiro do sistema ({location})."
    elif sys.platform == "win32":
        first = (
            f"A senha é guardada em texto claro em {location} (pasta do seu perfil do Windows). "
            "Não é criptografada. Instale keyring para usar o Gerenciador de Credenciais."
        )
    else:
        first = (
            f"A senha é guardada em texto claro em {location} (permissão 0600: só o seu "
            "usuário lê). Não é criptografada. Instale keyring para usar o chaveiro do sistema."
        )
    return first, "A autenticação SIP (digest MD5) trafega sem criptografia em UDP."
