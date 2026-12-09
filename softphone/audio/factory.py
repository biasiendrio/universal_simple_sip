"""Seleção de backend de áudio (spec v2, §6.2).

``auto``: sounddevice -> subprocess -> null, sem exceção se o ``sounddevice`` faltar.
Cada recusa é registrada via ``log`` com o ``unavailable_reason`` do backend.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from softphone.audio.base import AudioBackend
from softphone.audio.loopback_backend import LoopbackBackend
from softphone.audio.null_backend import NullBackend

_log = logging.getLogger(__name__)
LogFn = Callable[[str], None]

AUTO_ORDER = ("sounddevice", "subprocess", "null")
_active: AudioBackend | None = None
_active_lock = threading.Lock()


def _build(name: str, sd_module: Any, log: LogFn) -> AudioBackend:
    if name == "sounddevice":
        from softphone.audio.sounddevice_backend import SoundDeviceBackend

        return SoundDeviceBackend(sd_module=sd_module, log=log)
    if name == "subprocess":
        from softphone.audio.subprocess_backend import SubprocessBackend

        return SubprocessBackend(log=log)
    if name == "loopback":
        return LoopbackBackend()
    return NullBackend()


def create_backend(name: str = "auto", *, sd_module: Any = None, log: LogFn | None = None) -> AudioBackend:
    """Cria o backend pedido; se indisponível, cai pela ordem ``sounddevice -> subprocess -> null``.

    Nunca levanta por indisponibilidade. Nome desconhecido é tratado como ``auto``.
    """
    log = log or _log.warning
    if name in AUTO_ORDER or name == "loopback":
        chain = list(AUTO_ORDER[AUTO_ORDER.index(name) :]) if name in AUTO_ORDER else [name]
    else:
        if name != "auto":
            log(f"Backend de áudio desconhecido '{name}'; usando 'auto'.")
        chain = list(AUTO_ORDER)
    chosen: AudioBackend | None = None
    for candidate in chain:
        try:
            backend = _build(candidate, sd_module, log)
            ok = backend.is_available()
        except Exception as exc:  # defesa: qualquer falha de detecção vira recusa
            log(f"Backend de áudio '{candidate}' indisponível: {exc}")
            continue
        if ok:
            chosen = backend
            break
        log(f"Backend de áudio '{candidate}' indisponível: {backend.unavailable_reason or 'motivo desconhecido'}")
    if chosen is None:  # inalcançável (null é sempre disponível), mas mantém o contrato
        chosen = NullBackend()
    if name in AUTO_ORDER and name != chosen.name:
        log(f"Backend de áudio '{name}' indisponível; usando '{chosen.name}'.")
    set_active_audio_backend(chosen)
    return chosen


def set_active_audio_backend(backend: AudioBackend | None) -> None:
    global _active
    with _active_lock:
        _active = backend


def get_active_audio_backend() -> AudioBackend | None:
    """Último backend criado por ``create_backend`` (mostrado em Configurações)."""
    with _active_lock:
        return _active
