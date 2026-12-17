"""Ponto único de construção do serviço (spec v2, §4.7).

Usado por ``__main__``, E2E, smoke e ``tools/interop_cli``. Importa os módulos pesados dentro da função.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from softphone.config.models import Account

if TYPE_CHECKING:
    from softphone.audio.base import AudioBackend
    from softphone.core.scheduler import SipTimers
    from softphone.core.softphone import SoftphoneService
    from softphone.core.transport import Transport

DEFAULT_RTP_PORT_RANGE: tuple[int, int] = (40000, 40199)


def build_service(
    home: Path | None = None,
    *,
    audio_backend: AudioBackend | None = None,
    transport_factory: Callable[[Account], Transport] | None = None,
    timers: SipTimers | None = None,
    clock: Callable[[], float] | None = None,
    rtp_port_range: tuple[int, int] | None = DEFAULT_RTP_PORT_RANGE,
    sd_module: Any = None,
    keyring_module: Any = None,
    ws_transport_factory: Callable[[Account], Transport] | None = None,
) -> SoftphoneService:
    """Monta o ``SoftphoneService`` (ainda não iniciado: chame ``start()``).

    ``rtp_port_range=None`` = portas efêmeras (testes). ``audio_backend`` injetado nunca é trocado por
    ``set_audio_settings``; sem ele, o backend vem de ``audio.factory.create_backend`` (``sd_module``
    injeta um sounddevice falso). Levanta ``ConfigError``/``ConfigTooNewError``/``DbTooNewError``
    se a configuração ou o banco não puderem ser abertos. A assinatura é congelada (contrato); ajustes
    extras ficam no objeto: ``service.stop_timeout``, ``service.tracer.set_stderr(True)`` (``--sip-trace``)
    e ``service.tracer.set_extra_file(path)`` (``--sip-trace-file``).
    """
    import time

    from softphone.audio.factory import create_backend
    from softphone.config.paths import app_home
    from softphone.core.scheduler import SipTimers as _Timers
    from softphone.core.softphone import SoftphoneService

    settings_dir = app_home(home)
    service = SoftphoneService(
        settings_dir=settings_dir,
        transport_factory=transport_factory,
        ws_transport_factory=ws_transport_factory,
        audio_backend=audio_backend,
        clock=clock or time.monotonic,
        timers=timers or _Timers(),
        rtp_port_range=rtp_port_range,
        keyring_module=keyring_module,
        backend_factory=lambda name, log: create_backend(name, sd_module=sd_module, log=log),
    )
    return service
