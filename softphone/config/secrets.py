"""Armazenamento de segredos (spec v2, §3.5).

Chave de cada senha: ``account/<account_id>/password`` (ver ``password_key``).

- ``FileSecretStore`` (padrão): ``<home>/secrets.json`` em TEXTO CLARO. Diretório 0700,
  arquivo 0600 (criado com ``os.open(..., 0o600)``), escrita atômica e permissões
  corrigidas na carga.
- ``KeyringSecretStore``: usa o chaveiro do sistema (serviço ``softphone-py``) quando o
  módulo ``keyring`` existe e o backend não é o ``fail``/``null``; mantém o arquivo como
  reserva (``get`` consulta o keyring e depois o arquivo; ``set`` cai no arquivo se o
  keyring falhar).
- ``create_secret_store`` escolhe automaticamente. ``keyring_module``: ``None`` = tenta
  importar o ``keyring`` real; ``False`` = desabilita o keyring (também a variável de
  ambiente ``SOFTPHONE_NO_KEYRING=1``); outro objeto = módulo injetado (testes).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from softphone.config.paths import SECRETS_FILENAME, app_home

KEYRING_SERVICE = "softphone-py"
ENV_NO_KEYRING = "SOFTPHONE_NO_KEYRING"

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SecretStorageInfo:
    kind: str  # "file" | "keyring"
    location: str  # caminho do arquivo ou nome do backend do chaveiro
    encrypted: bool  # False para file


def password_key(account_id: str) -> str:
    return f"account/{account_id}/password"


class SecretStore(ABC):
    @abstractmethod
    def get(self, key: str) -> str | None: ...

    @abstractmethod
    def set(self, key: str, value: str) -> None: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def info(self) -> SecretStorageInfo: ...


LogFn = Callable[[str], None]


class FileSecretStore(SecretStore):
    """Segredos em ``<home>/secrets.json`` (texto claro, permissão 0600)."""

    FILE_VERSION = 1

    def __init__(self, home: Path | str | None = None, *, log: LogFn | None = None) -> None:
        self._home = app_home(home)
        self.path = self._home / SECRETS_FILENAME
        self._log = log or _log.warning
        self._lock = threading.RLock()

    # --- API ---------------------------------------------------------------
    def get(self, key: str) -> str | None:
        with self._lock:
            value = self._load().get(key)
        return value if isinstance(value, str) else None

    def set(self, key: str, value: str) -> None:
        with self._lock:
            data = self._load()
            data[key] = value
            self._save(data)

    def delete(self, key: str) -> None:
        with self._lock:
            data = self._load()
            if key in data:
                del data[key]
                self._save(data)

    def info(self) -> SecretStorageInfo:
        return SecretStorageInfo(kind="file", location=str(self.path), encrypted=False)

    # --- interno -----------------------------------------------------------
    def _fix_permissions(self) -> None:
        try:
            if self._home.stat().st_mode & 0o077:
                os.chmod(self._home, 0o700)
                self._log(f"Permissão de {self._home} corrigida para 0700.")
        except OSError:
            pass
        try:
            if self.path.stat().st_mode & 0o077:
                os.chmod(self.path, 0o600)
                self._log(f"Permissão de {self.path} corrigida para 0600.")
        except OSError:
            pass

    def _load(self) -> dict[str, str]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            self._log(f"Não foi possível ler {self.path}: {exc}")
            return {}
        self._fix_permissions()
        try:
            raw = json.loads(text)
            secrets = raw["secrets"]
            if not isinstance(secrets, dict):
                raise TypeError("'secrets' não é um objeto")
        except (ValueError, KeyError, TypeError) as exc:
            backup = self.path.with_name(self.path.name + ".corrupt")
            try:
                os.replace(self.path, backup)
                self._log(f"{self.path} ilegível ({exc}); movido para {backup}.")
            except OSError:
                self._log(f"{self.path} ilegível ({exc}).")
            return {}
        return {k: v for k, v in secrets.items() if isinstance(k, str) and isinstance(v, str)}

    def _save(self, secrets: dict[str, str]) -> None:
        payload = json.dumps({"version": self.FILE_VERSION, "secrets": secrets}, ensure_ascii=False, indent=2)
        app_home(self._home)  # garante o diretório (0700 se criado agora)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def _backend_name(kr: Any) -> str:
    cls = type(kr)
    return f"{cls.__module__}.{cls.__name__}"


def _unusable_backend(kr: Any) -> bool:
    module = type(kr).__module__
    return module.startswith(("keyring.backends.fail", "keyring.backends.null"))


def load_keyring(keyring_module: Any = None) -> tuple[Any | None, str]:
    """Devolve ``(modulo_utilizavel | None, motivo)``. Nunca levanta."""
    if keyring_module is False or os.environ.get(ENV_NO_KEYRING):
        return None, "keyring desabilitado"
    module = keyring_module
    if module is None:
        try:
            import keyring as module  # type: ignore[no-redef]  # import tardio e opcional
        except Exception as exc:  # ImportError ou erro de inicialização de backend
            return None, f"keyring indisponível: {exc}"
    try:
        if hasattr(module, "get_keyring"):
            backend = module.get_keyring()
            if _unusable_backend(backend):
                return None, f"nenhum chaveiro do sistema disponível ({_backend_name(backend)})"
    except Exception as exc:
        return None, f"keyring indisponível: {exc}"
    for attr in ("get_password", "set_password", "delete_password"):
        if not hasattr(module, attr):
            return None, f"módulo keyring sem '{attr}'"
    return module, ""


class KeyringSecretStore(SecretStore):
    """Chaveiro do sistema com o arquivo como reserva."""

    def __init__(
        self,
        keyring_module: Any,
        home: Path | str | None = None,
        *,
        log: LogFn | None = None,
        file_store: FileSecretStore | None = None,
    ) -> None:
        self._kr = keyring_module
        self._log = log or _log.warning
        self._file = file_store or FileSecretStore(home, log=self._log)
        self._fell_back = False
        try:
            self._backend = _backend_name(keyring_module.get_keyring())
        except Exception:
            self._backend = getattr(keyring_module, "__name__", "keyring")

    def get(self, key: str) -> str | None:
        try:
            value = self._kr.get_password(KEYRING_SERVICE, key)
        except Exception as exc:
            self._log(f"Falha ao ler do chaveiro ({exc}); usando o arquivo.")
            value = None
        if value is not None:
            return value
        return self._file.get(key)

    def set(self, key: str, value: str) -> None:
        try:
            self._kr.set_password(KEYRING_SERVICE, key, value)
        except Exception as exc:
            self._fell_back = True
            self._log(f"Falha ao gravar no chaveiro ({exc}); a senha foi gravada em texto claro em {self._file.path}.")
            self._file.set(key, value)
            return
        self._file.delete(key)  # não deixa cópia em texto claro de um segredo já no chaveiro

    def delete(self, key: str) -> None:
        try:
            self._kr.delete_password(KEYRING_SERVICE, key)
        except Exception as exc:
            # PasswordDeleteError (inexistente) é esperado; outras falhas só vão ao log.
            if type(exc).__name__ != "PasswordDeleteError":
                self._log(f"Falha ao remover do chaveiro ({exc}).")
        self._file.delete(key)

    def info(self) -> SecretStorageInfo:
        if self._fell_back:
            return self._file.info()
        return SecretStorageInfo(kind="keyring", location=self._backend, encrypted=True)


def create_secret_store(
    home: Path | str | None = None,
    *,
    keyring_module: Any = None,
    log: LogFn | None = None,
) -> SecretStore:
    """Escolha automática: keyring utilizável, senão arquivo 0600."""
    log = log or _log.warning
    module, reason = load_keyring(keyring_module)
    if module is not None:
        return KeyringSecretStore(module, home, log=log)
    if keyring_module is None and reason and "indispon" in reason:
        _log.info(reason)
    return FileSecretStore(home, log=log)
