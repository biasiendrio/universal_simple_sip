"""Contrato público do núcleo (spec v2, §3.4). Nomes imutáveis.

A UI só conhece este protocolo e os eventos de ``core.events``.
Os comandos apenas enfileiram e retornam; nunca bloqueiam nem tocam socket.
"""

from __future__ import annotations

import queue
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from softphone.audio.base import AudioDevice
from softphone.config.models import Account, AppSettings, AudioSettings
from softphone.config.secrets import SecretStorageInfo
from softphone.core.events import AudioLevels, CallStateChanged
from softphone.domain.enums import RegState
from softphone.persistence.contacts_repo import ContactsRepository
from softphone.persistence.history_repo import HistoryRepository

__all__ = ["AccountError", "AccountStatus", "SecretStorageInfo", "SoftphoneAPI"]


class AccountError(ValueError):
    """Única exceção síncrona da API (validação / conta ocupada)."""


@dataclass(frozen=True)
class AccountStatus:
    account_id: str
    state: RegState
    code: int | None
    reason: str
    has_password: bool
    is_default: bool
    active_calls: int
    path: str = ""  # "", "ws" ou "sip"
    path_note: str = ""


class SoftphoneAPI(Protocol):
    events: queue.Queue
    history: HistoryRepository
    contacts: ContactsRepository

    def start(self) -> None: ...

    def stop(self) -> None:
        """Bloqueia no máximo ``stop_timeout``; idempotente."""

    # contas
    def list_accounts(self) -> list[Account]:
        """``password`` sempre ``None``."""

    def get_account(self, account_id: str) -> Account | None: ...

    def set_account(self, account: Account) -> str:
        """Upsert; devolve o id. Levanta ``AccountError``."""

    def remove_account(self, account_id: str) -> None: ...

    def set_default_account(self, account_id: str | None) -> None: ...

    def get_default_account_id(self) -> str | None: ...

    def get_account_statuses(self) -> list[AccountStatus]: ...

    def register(self, account_id: str | None = None) -> None:
        """``None`` = todas as habilitadas. Com ``AppSettings.single_registration`` (padrão): ``None`` registra só a
        conta ativa e ``register(id)`` desregistra as demais, grava ``default_account_id = id`` e registra ``id``."""

    def unregister(self, account_id: str | None = None) -> None: ...

    # chamadas
    def call(self, number: str, account_id: str | None = None) -> str:
        """Devolve o ``call_id`` (uuid4 hex opaco) na hora."""

    def answer(self, call_id: str) -> None: ...

    def reject(self, call_id: str, code: int | None = None) -> None: ...

    def hangup(self, call_id: str) -> None: ...

    def hangup_all(self) -> None: ...

    def set_mute(self, call_id: str, on: bool) -> None: ...

    def set_hold(self, call_id: str, on: bool) -> None: ...

    def switch_to(self, call_id: str) -> None: ...

    def send_dtmf(self, call_id: str, digit: str) -> None:
        """Dígito em ``0-9*#A-D``."""

    def transfer(self, call_id: str, target: str) -> None:
        """Transferência cega (REFER) da chamada conectada/em espera. Só enfileira; destino inválido ou falha
        chegam como ``TransferFailed`` e a chamada continua."""

    def list_calls(self) -> list[CallStateChanged]:
        """Último estado de cada chamada não ENDED."""

    # áudio, segredos, trace, configurações
    def get_audio_settings(self) -> AudioSettings: ...

    def set_audio_settings(self, s: AudioSettings) -> None: ...

    def get_audio_levels(self) -> AudioLevels:
        """Volume e mudo globais (instantâneo imutável)."""

    def set_volume(self, direction: str, percent: int, *, commit: bool = True) -> None:
        """``direction`` "output" (som) ou "input" (microfone); ``percent`` inteiro 0-100.
        ``commit=False`` (arrasto do slider) não grava em disco. Valor inválido: ``AccountError``."""

    def set_muted(self, direction: str, on: bool) -> None:
        """Mudo global de "output" ou "input"; não é gravado em disco. Valor inválido: ``AccountError``."""

    def list_audio_devices(self) -> tuple[list[AudioDevice], list[AudioDevice]]: ...

    def get_active_audio_backend(self) -> str:
        """Nome efetivo (ex.: "sounddevice")."""

    def get_app_settings(self) -> AppSettings: ...

    def set_app_settings(self, s: AppSettings) -> None:
        """max_calls (1 a 8), reject_code, sip_trace, single_registration, theme, ui_font, digit_font."""

    def get_secret_storage_info(self) -> SecretStorageInfo: ...

    def set_sip_trace(self, on: bool) -> None: ...

    def get_sip_trace_path(self) -> Path: ...

    def get_sip_trace_buffer(self) -> list[str]:
        """Últimas 500 linhas, já mascaradas."""
