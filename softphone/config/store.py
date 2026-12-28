"""Leitura e gravação de ``config.json`` (spec v2, §3.5).

- Versão 2. ``version`` maior que 2 falha na carga com mensagem clara.
- Escrita atômica (arquivo temporário no mesmo diretório + ``os.replace``).
- A senha (``Account.password``) NUNCA é serializada: vive em ``config.secrets``.
- Validação com ``validate_account`` / ``validate_app_settings``.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

from softphone.config.models import (
    CONFIG_VERSION,
    Account,
    AppSettings,
    VALID_FONTS,
    AudioSettings,
    new_account_id,
    validate_account,
    validate_app_settings,
)
from softphone.config.paths import config_path


class ConfigError(Exception):
    """Configuração ilegível ou inválida. ``errors`` traz as mensagens (pt-BR)."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = list(errors) if errors else [message]


class ConfigTooNewError(ConfigError):
    """``config.json`` foi gravado por uma versão mais nova do aplicativo."""

    def __init__(self, found: int, supported: int = CONFIG_VERSION) -> None:
        self.found = found
        self.supported = supported
        super().__init__(
            f"O config.json é da versão {found}, mas este aplicativo só entende até a "
            f"versão {supported}. Atualize o aplicativo."
        )


_ACCOUNT_FIELDS = [f.name for f in fields(Account) if f.name != "password"]
_AUDIO_FIELDS = [f.name for f in fields(AudioSettings)]
_ACCOUNT_DEFAULTS = Account()
_AUDIO_DEFAULTS = AudioSettings()


def account_to_dict(a: Account) -> dict[str, Any]:
    """Conta serializável: nunca contém ``password``."""
    data = asdict(a)
    data.pop("password", None)
    return data


def settings_to_dict(s: AppSettings) -> dict[str, Any]:
    return {
        "version": CONFIG_VERSION,
        "accounts": [account_to_dict(a) for a in s.accounts],
        "default_account_id": s.default_account_id,
        "audio": {**asdict(s.audio), "output_muted": False, "input_muted": False},  # mudo nunca persiste
        "max_calls": s.max_calls,
        "reject_code": s.reject_code,
        "sip_trace": s.sip_trace,
        "single_registration": s.single_registration,
        "theme": s.theme,
        "ui_font": s.ui_font,
        "digit_font": s.digit_font,
        "close_to_tray": s.close_to_tray,
    }


def _coerce(value: Any, default: Any, name: str) -> Any:
    """Aceita o valor só se tiver o mesmo tipo do padrão (ou ``None`` quando o padrão é ``None``)."""
    if value is None:
        return default if default is not None else None
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
    elif isinstance(default, int):
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    elif isinstance(default, str) or default is None:
        if isinstance(value, str):
            return value
    raise ConfigError(f"Valor inválido para '{name}' no config.json: {value!r}.")


def account_from_dict(data: Any) -> Account:
    if not isinstance(data, dict):
        raise ConfigError("Uma conta do config.json não é um objeto.")
    kwargs: dict[str, Any] = {}
    for name in _ACCOUNT_FIELDS:
        if name in data:
            kwargs[name] = _coerce(data[name], getattr(_ACCOUNT_DEFAULTS, name), name)
    acc = Account(**kwargs)  # 'password' é ignorada de propósito, mesmo se presente no arquivo
    if not acc.id:
        acc.id = new_account_id()
    return acc


def settings_from_dict(data: Any) -> AppSettings:
    if not isinstance(data, dict):
        raise ConfigError("O config.json não contém um objeto JSON.")
    version = data.get("version", CONFIG_VERSION)
    if not isinstance(version, int) or isinstance(version, bool):
        raise ConfigError("Campo 'version' inválido no config.json.")
    if version > CONFIG_VERSION:
        raise ConfigTooNewError(version)

    raw_accounts = data.get("accounts", [])
    if not isinstance(raw_accounts, list):
        raise ConfigError("Campo 'accounts' inválido no config.json.")
    accounts = [account_from_dict(item) for item in raw_accounts]

    raw_audio = data.get("audio", {})
    if not isinstance(raw_audio, dict):
        raise ConfigError("Campo 'audio' inválido no config.json.")
    audio_kwargs = {
        name: _coerce(raw_audio[name], getattr(_AUDIO_DEFAULTS, name), f"audio.{name}")
        for name in _AUDIO_FIELDS
        if name in raw_audio
    }

    for name in ("output_volume", "input_volume"):  # fora da faixa: limita
        if name in audio_kwargs:
            audio_kwargs[name] = max(0, min(100, audio_kwargs[name]))
    audio_kwargs["output_muted"] = False  # abre sempre com som, mesmo que o arquivo diga o contrário
    audio_kwargs["input_muted"] = False

    defaults = AppSettings()
    default_id = data.get("default_account_id")
    if default_id is not None and not isinstance(default_id, str):
        raise ConfigError("Campo 'default_account_id' inválido no config.json.")
    return AppSettings(
        accounts=accounts,
        default_account_id=default_id,
        audio=AudioSettings(**audio_kwargs),
        max_calls=_coerce(data.get("max_calls"), defaults.max_calls, "max_calls")
        if "max_calls" in data
        else defaults.max_calls,
        reject_code=_coerce(data.get("reject_code"), defaults.reject_code, "reject_code")
        if "reject_code" in data
        else defaults.reject_code,
        sip_trace=_coerce(data.get("sip_trace"), defaults.sip_trace, "sip_trace")
        if "sip_trace" in data
        else defaults.sip_trace,
        single_registration=_coerce(data.get("single_registration"), defaults.single_registration, "single_registration")
        if "single_registration" in data
        else defaults.single_registration,
        theme=data["theme"] if data.get("theme") in ("system", "light", "dark") else defaults.theme,
        ui_font=data["ui_font"] if data.get("ui_font") in VALID_FONTS else defaults.ui_font,
        digit_font=data["digit_font"] if data.get("digit_font") in VALID_FONTS else defaults.digit_font,
        close_to_tray=_coerce(data.get("close_to_tray"), defaults.close_to_tray, "close_to_tray")
        if "close_to_tray" in data
        else defaults.close_to_tray,
    )


def validate_settings(s: AppSettings) -> list[str]:
    """Todas as mensagens de validação (globais, por conta, ids únicos e conta padrão)."""
    errors = validate_app_settings(s)
    seen: set[str] = set()
    for acc in s.accounts:
        if acc.id and acc.id in seen:
            errors.append(f"Id de conta repetido: {acc.id}.")
        seen.add(acc.id)
        label = acc.label or f"{acc.username}@{acc.domain or acc.server}"
        for msg in validate_account(acc, [o for o in s.accounts if o is not acc]):
            errors.append(f"Conta {label}: {msg}")
    return errors


class ConfigStore:
    """Persistência de ``AppSettings`` em ``<home>/config.json``."""

    def __init__(self, home: Path | str | None = None) -> None:
        self.path = config_path(home)
        self._lock = threading.Lock()

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> AppSettings:
        """Carrega e valida. Arquivo ausente => configuração padrão (sem gravar).

        Levanta ``ConfigTooNewError`` (versão > 2) ou ``ConfigError`` (JSON inválido ou
        valores fora das regras). A conta padrão inexistente é normalizada para ``None``.
        """
        with self._lock:
            try:
                text = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return AppSettings()
            except OSError as exc:
                raise ConfigError(f"Não foi possível ler {self.path}: {exc}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"O arquivo {self.path} não é um JSON válido: {exc}") from exc
        settings = settings_from_dict(data)
        errors = validate_settings(settings)
        if errors:
            raise ConfigError(f"Configuração inválida em {self.path}: " + " ".join(errors), errors)
        ids = {a.id for a in settings.accounts}
        if settings.default_account_id not in ids:
            settings.default_account_id = None
        return settings

    def save(self, settings: AppSettings) -> None:
        """Valida e grava de forma atômica. Levanta ``ConfigError`` se inválida."""
        errors = validate_settings(settings)
        if errors:
            raise ConfigError("Configuração inválida: " + " ".join(errors), errors)
        payload = json.dumps(settings_to_dict(settings), ensure_ascii=False, indent=2) + "\n"
        with self._lock:
            self._write_atomic(payload)

    def _write_atomic(self, payload: str) -> None:
        directory = self.path.parent
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
