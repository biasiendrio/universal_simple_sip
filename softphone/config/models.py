"""Modelos de configuração (spec v2, §3.5). Puro: sem I/O."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from softphone.domain.websocket import WsUrlError, parse_ws_url

CONFIG_VERSION = 2

MIN_MAX_CALLS = 1  # decisão do usuário: mínimo 1 (sem espera nem call waiting)
MAX_MAX_CALLS = 8
DEFAULT_MAX_CALLS = 4
VALID_REJECT_CODES = (486, 603)


@dataclass
class Account:
    id: str = ""  # vazio => set_account gera "acc-" + uuid4().hex[:8]; imutável; nunca reutilizado
    label: str = ""  # nome amigável (padrão: "usuario@dominio")
    display_name: str = ""
    username: str = ""
    password: str | None = None  # transitório; NUNCA serializado
    domain: str = ""
    server: str = ""  # vazio => domain
    port: int = 5060
    transport: str = "UDP"
    register_expires: int = 300
    auth_user: str | None = None
    enabled: bool = True
    local_port: int = 0  # 0 = efêmera
    keepalive_s: int = 30  # 0 = desligado (OPTIONS)
    ws_url: str = ""  # ws:// ou wss:// (SIP sobre WebSocket); vazio = só SIP/UDP pelo domínio


@dataclass
class AudioSettings:
    backend: str = "auto"  # auto | sounddevice | subprocess | null
    input_id: str | None = None
    output_id: str | None = None
    ringtone: bool = True
    output_volume: int = 100  # 0-100 (som); só persiste o volume
    input_volume: int = 100  # 0-100 (microfone)
    output_muted: bool = False  # nunca gravado como True: abre sempre com som
    input_muted: bool = False


@dataclass
class AppSettings:
    accounts: list[Account] = field(default_factory=list)
    default_account_id: str | None = None
    audio: AudioSettings = field(default_factory=AudioSettings)
    max_calls: int = DEFAULT_MAX_CALLS
    reject_code: int = 486
    sip_trace: bool = False
    # True: só a conta ativa (``default_account_id`` ou a primeira habilitada) fica registrada.
    single_registration: bool = True
    # "system" (segue o sistema), "light" ou "dark". Aplicado na abertura do app.
    theme: str = "system"
    # Fonte da interface e fonte do número/dígitos: um valor de ``VALID_FONTS``.
    ui_font: str = "inter"
    digit_font: str = "jetbrains_mono"
    # Windows: o X da janela envia o app para a bandeja (segue registrado). Ignorado fora do Windows.
    close_to_tray: bool = True


# Campos cuja mudança exige reabrir o socket/registro (bloqueados com chamadas ativas).
NETWORK_FIELDS = (
    "username",
    "auth_user",
    "domain",
    "server",
    "port",
    "transport",
    "local_port",
    "enabled",
    "ws_url",
)


VALID_THEMES = ("system", "light", "dark")
VALID_FONTS = ("system", "inter", "jetbrains_mono", "ubuntu_mono")
# Nome da família de cada fonte embutida ("system" não tem família própria).
FONT_FAMILIES = {"inter": "Inter", "jetbrains_mono": "JetBrains Mono", "ubuntu_mono": "Ubuntu Mono"}


def new_account_id() -> str:
    return "acc-" + uuid.uuid4().hex[:8]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_account(a: Account, others: list[Account]) -> list[str]:
    """Valida uma conta. Devolve mensagens em pt-BR; lista vazia = válida.

    ``others`` são as demais contas; se a própria conta (mesmo ``id`` não vazio)
    estiver na lista, ela é ignorada.
    """
    errors: list[str] = []
    peers = [o for o in others if not (a.id and o.id == a.id)]

    username = (a.username or "").strip()
    domain = (a.domain or "").strip()
    server = (a.server or "").strip()

    if not username:
        errors.append("Informe o usuário.")
    if not domain and not server:
        errors.append("Informe o domínio ou o servidor.")

    if not _is_int(a.port) or not 1 <= a.port <= 65535:
        errors.append("A porta deve estar entre 1 e 65535.")

    if not _is_int(a.register_expires) or not 30 <= a.register_expires <= 3600:
        errors.append("O tempo de registro deve estar entre 30 e 3600 segundos.")

    if not _is_int(a.local_port) or not (a.local_port == 0 or 1024 <= a.local_port <= 65535):
        errors.append("A porta local deve ser 0 (automática) ou estar entre 1024 e 65535.")
    elif a.local_port != 0 and any(o.local_port == a.local_port for o in peers):
        errors.append(f"A porta local {a.local_port} já é usada por outra conta.")

    if a.transport != "UDP":
        errors.append('Somente o transporte "UDP" é suportado.')

    ws_url = (a.ws_url or "").strip() if isinstance(a.ws_url, str) else a.ws_url
    if ws_url != "":
        try:
            parse_ws_url(ws_url)  # type: ignore[arg-type]
        except WsUrlError as exc:
            errors.append(str(exc))

    if username:
        key = (username.lower(), (domain or server).lower())
        for o in peers:
            other_key = ((o.username or "").strip().lower(), ((o.domain or "").strip() or (o.server or "").strip()).lower())
            if other_key == key:
                errors.append(f"Já existe uma conta {username}@{domain or server}.")
                break

    return errors


def account_warnings(a: Account) -> list[str]:
    """Avisos que não bloqueiam o salvamento (ex.: ``ws://`` sem criptografia)."""
    url = (a.ws_url or "").strip() if isinstance(a.ws_url, str) else ""
    if url[:5].lower() == "ws://":
        return ["ws:// não é criptografado. Prefira wss://."]
    return []


def validate_app_settings(s: AppSettings) -> list[str]:
    """Valida as configurações globais (max_calls 1..8, reject_code 486/603, single_registration bool)."""
    errors: list[str] = []
    if not isinstance(s.single_registration, bool):
        errors.append("Registrar apenas uma conta por vez deve ser verdadeiro ou falso.")
    if s.theme not in VALID_THEMES:
        errors.append("O tema deve ser system, light ou dark.")
    if s.ui_font not in VALID_FONTS:
        errors.append("A fonte da interface deve ser system, inter, jetbrains_mono ou ubuntu_mono.")
    if s.digit_font not in VALID_FONTS:
        errors.append("A fonte do número deve ser system, inter, jetbrains_mono ou ubuntu_mono.")
    if not _is_int(s.max_calls) or not MIN_MAX_CALLS <= s.max_calls <= MAX_MAX_CALLS:
        errors.append(f"O máximo de chamadas deve estar entre {MIN_MAX_CALLS} e {MAX_MAX_CALLS}.")
    if s.reject_code not in VALID_REJECT_CODES:
        errors.append("O código de rejeição deve ser 486 ou 603.")
    if s.audio.backend not in ("auto", "sounddevice", "subprocess", "null"):
        errors.append("Backend de áudio inválido.")
    for name, label in (("output_volume", "do som"), ("input_volume", "do microfone")):
        v = getattr(s.audio, name)
        if not _is_int(v) or not 0 <= v <= 100:
            errors.append(f"O volume {label} deve ser um inteiro entre 0 e 100.")
    for name, label in (("output_muted", "do som"), ("input_muted", "do microfone")):
        if not isinstance(getattr(s.audio, name), bool):
            errors.append(f"O mudo {label} deve ser verdadeiro ou falso.")
    return errors
