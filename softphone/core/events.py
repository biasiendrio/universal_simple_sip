"""Eventos publicados em ``api.events`` (spec v2, §3.3). Contrato imutável.

Todos são ``frozen``. Campos novos só com valor padrão.
"""

from dataclasses import dataclass

from softphone.domain.enums import CallState, Direction, EndReason, RegState


@dataclass(frozen=True)
class RegistrationChanged:
    account_id: str
    state: RegState
    code: int | None = None
    reason: str = ""
    path: str = ""  # "" (sem WebSocket configurado), "ws" ou "sip" (caiu para SIP/UDP pelo domínio)
    path_note: str = ""  # ex.: "WebSocket indisponível: certificado inválido"


@dataclass(frozen=True)
class AccountsChanged:
    """Lista, ordem, padrão ou habilitação mudaram (a UI relê list_accounts)."""


@dataclass(frozen=True)
class IncomingCall:
    account_id: str
    call_id: str
    remote_uri: str
    remote_name: str
    remote_number: str
    waiting: bool = False
    account_label: str = ""


@dataclass(frozen=True)
class CallStateChanged:
    account_id: str
    call_id: str
    state: CallState
    direction: Direction
    remote_number: str
    remote_name: str
    connected_at: float | None = None  # time.time() ao entrar em CONNECTED
    end_reason: EndReason | None = None
    code: int | None = None
    reason: str = ""
    muted: bool = False
    on_hold: bool = False
    remote_hold: bool = False
    is_active: bool = False  # chamada em foco (I1); autoritativo
    early_media: bool = False
    account_label: str = ""
    sip_call_id: str = ""
    transfer_state: str = ""  # "", "REQUESTED" (REFER enviado) ou "ACCEPTED" (2xx recebido)
    transfer_target: str = ""
    transfer_detail: str = ""  # último estado informado pelo destino (ex.: "180 Ringing")


@dataclass(frozen=True)
class TransferFailed:
    """A transferência não se completou; a chamada original continua."""

    call_id: str
    target: str = ""
    code: int | None = None
    reason: str = ""
    account_id: str = ""


@dataclass(frozen=True)
class DtmfReceived:
    call_id: str
    digit: str
    account_id: str = ""


@dataclass(frozen=True)
class HistoryChanged:
    pass


@dataclass(frozen=True)
class ContactsChanged:
    pass


@dataclass(frozen=True)
class AudioFailure:
    """Falha de áudio; nunca derruba a chamada."""

    message: str
    call_id: str | None = None


@dataclass(frozen=True)
class LogLine:
    text: str
    account_id: str = ""


@dataclass(frozen=True)
class AudioLevels:
    """Volume (0-100) e mudo globais de saída (som) e entrada (microfone)."""

    output_volume: int = 100
    input_volume: int = 100
    output_muted: bool = False
    input_muted: bool = False


@dataclass(frozen=True)
class AudioLevelsChanged:
    levels: AudioLevels
