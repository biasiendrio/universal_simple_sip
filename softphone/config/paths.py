"""Caminhos do aplicativo (spec v2, §3.5).

``app_home()`` respeita ``SOFTPHONE_HOME`` (padrão ``~/.config/softphone``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ENV_HOME = "SOFTPHONE_HOME"
CONFIG_FILENAME = "config.json"
SECRETS_FILENAME = "secrets.json"
DB_FILENAME = "softphone.db"
LOGS_DIRNAME = "logs"


def default_home() -> Path:
    """Diretório de dados padrão: ``%APPDATA%\\UniversalSimpleSIP`` no Windows, ``~/Library/Application Support/UniversalSimpleSIP`` no macOS, ``~/.config/softphone`` nos demais."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "UniversalSimpleSIP"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "UniversalSimpleSIP"
    return Path.home() / ".config" / "softphone"


def app_home(home: Path | str | None = None, *, create: bool = True) -> Path:
    """Diretório de dados. ``home`` explícito > ``SOFTPHONE_HOME`` > ``~/.config/softphone``.

    Com ``create=True`` o diretório existe ao retornar, com permissão 0700
    quando é criado agora (um diretório já existente não tem o modo alterado).
    """
    if home is not None:
        path = Path(home).expanduser()
    else:
        env = os.environ.get(ENV_HOME)
        path = Path(env).expanduser() if env else default_home()
    if create:
        ensure_private_dir(path)
    return path


def ensure_private_dir(path: Path) -> Path:
    """Cria ``path`` (e pais) com modo 0700 no diretório final, se ainda não existir."""
    if not path.is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            os.chmod(path, 0o700)  # o umask pode ter reduzido; não há como ampliar além de 0700
    return path


def config_path(home: Path | str | None = None) -> Path:
    return app_home(home) / CONFIG_FILENAME


def secrets_path(home: Path | str | None = None) -> Path:
    return app_home(home) / SECRETS_FILENAME


def db_path(home: Path | str | None = None) -> Path:
    return app_home(home) / DB_FILENAME


def logs_dir(home: Path | str | None = None) -> Path:
    """``<home>/logs`` com permissão 0700."""
    path = app_home(home) / LOGS_DIRNAME
    ensure_private_dir(path)
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, 0o700)
    except OSError:
        pass
    return path
