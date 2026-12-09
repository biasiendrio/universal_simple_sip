"""Backend preferido: ``sounddevice`` (PortAudio) (spec v2, §6.3).

- ``import sounddevice`` é tardio e protegido (``ImportError``/``OSError`` => indisponível,
  com ``unavailable_reason``). ``SoundDeviceBackend(sd_module=...)`` permite injetar um
  módulo falso nos testes.
- ``AudioDevice.id`` é o NOME do dispositivo (índices mudam); na abertura resolve-se o
  nome para o índice e, se sumiu, cai no padrão (com log).
- Tenta 8000 Hz mono; em falha tenta a taxa padrão do dispositivo (com ``Resampler``) e,
  se mono falhar, 2 canais com mixagem.
- Filas limitadas: no máximo 5 frames (100 ms) na reprodução, descartando o mais antigo.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from softphone.audio._pacing import ByteFifo, fit_frame
from softphone.audio.base import (
    FRAME_BYTES,
    SAMPLE_RATE,
    SILENCE_FRAME,
    AudioBackend,
    AudioDevice,
    AudioError,
    AudioSession,
)
from softphone.audio.resample import Resampler, expand_from_mono, mix_to_mono
from softphone.audio.ringtone import RingtonePlayer

MAX_QUEUE_FRAMES = 5  # 100 ms
READ_TIMEOUT = 0.04  # read_frame espera até 40 ms e devolve silêncio

_log = logging.getLogger(__name__)
LogFn = Callable[[str], None]


def _idx(value: Any) -> int | None:
    try:
        i = int(value)
    except (TypeError, ValueError):
        return None
    return i if i >= 0 else None


class _Stream:
    """Base de um fluxo de entrada ou saída com a tentativa de configurações."""

    kind = ""  # "input" | "output"

    def __init__(self, sd: Any, device: int | None, log: LogFn) -> None:
        self._sd = sd
        self._device = device
        self._log = log
        self._stream: Any = None
        self.rate = SAMPLE_RATE
        self.channels = 1

    def _native_rate(self) -> int | None:
        try:
            info = self._sd.query_devices(self._device, self.kind)
            rate = int(float(info["default_samplerate"]))
            return rate if rate > 0 else None
        except Exception:
            return None

    def _candidates(self) -> list[tuple[int, int]]:
        rates = [SAMPLE_RATE]
        native = self._native_rate()
        if native and native != SAMPLE_RATE:
            rates.append(native)
        return [(rate, ch) for ch in (1, 2) for rate in rates]

    def _make_stream(self, rate: int, channels: int, blocksize: int, callback: Callable) -> Any:
        raise NotImplementedError

    def _open(self, callback_factory: Callable[[int, int], Callable]) -> None:
        errors: list[str] = []
        for rate, channels in self._candidates():
            blocksize = rate * 20 // 1000
            callback = callback_factory(rate, channels)
            stream = None
            try:
                stream = self._make_stream(rate, channels, blocksize, callback)
                stream.start()
            except Exception as exc:
                errors.append(f"{rate} Hz/{channels} canal(is): {exc}")
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
                continue
            self._stream = stream
            self.rate, self.channels = rate, channels
            if (rate, channels) != (SAMPLE_RATE, 1):
                self._log(f"Áudio ({self.kind}): usando {rate} Hz com {channels} canal(is) e reamostragem.")
            return
        raise AudioError(f"Não foi possível abrir o dispositivo de {self.kind}: " + "; ".join(errors))

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        for action in ("stop", "close"):
            try:
                getattr(stream, action)()
            except Exception:
                pass


class _InputStream(_Stream):
    kind = "input"

    def __init__(self, sd: Any, device: int | None, log: LogFn) -> None:
        super().__init__(sd, device, log)
        self._fifo = ByteFifo(MAX_QUEUE_FRAMES * FRAME_BYTES)

    def _make_stream(self, rate: int, channels: int, blocksize: int, callback: Callable) -> Any:
        return self._sd.RawInputStream(
            samplerate=rate,
            blocksize=blocksize,
            device=self._device,
            channels=channels,
            dtype="int16",
            latency="low",
            callback=callback,
        )

    def open(self) -> None:
        def factory(rate: int, channels: int) -> Callable:
            resampler = Resampler(rate, SAMPLE_RATE) if rate != SAMPLE_RATE else None

            def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                raw = bytes(indata)
                if channels > 1:
                    raw = mix_to_mono(raw, channels)
                if resampler is not None:
                    raw = resampler.process(raw)
                self._fifo.push(raw)

            return callback

        self._open(factory)

    def read(self) -> bytes:
        frame = self._fifo.take_exact(FRAME_BYTES, READ_TIMEOUT)
        return frame if frame is not None else SILENCE_FRAME

    def close(self) -> None:
        super().close()
        self._fifo.close()


class _OutputStream(_Stream):
    kind = "output"

    def __init__(self, sd: Any, device: int | None, log: LogFn) -> None:
        super().__init__(sd, device, log)
        self._fifo: ByteFifo | None = None
        self._resampler: Resampler | None = None

    def _make_stream(self, rate: int, channels: int, blocksize: int, callback: Callable) -> Any:
        return self._sd.RawOutputStream(
            samplerate=rate,
            blocksize=blocksize,
            device=self._device,
            channels=channels,
            dtype="int16",
            latency="low",
            callback=callback,
        )

    def open(self) -> None:
        def factory(rate: int, channels: int) -> Callable:
            self._fifo = ByteFifo(MAX_QUEUE_FRAMES * (rate * 20 // 1000) * 2 * channels)
            self._resampler = Resampler(SAMPLE_RATE, rate) if rate != SAMPLE_RATE else None
            fifo = self._fifo

            def callback(outdata: Any, frames: int, time_info: Any, status: Any) -> None:
                n = len(outdata)
                chunk = fifo.take_upto(n)
                if len(chunk) < n:
                    chunk += bytes(n - len(chunk))  # fila vazia: toca silêncio
                outdata[:] = chunk

            return callback

        self._open(factory)

    def write(self, pcm: bytes) -> None:
        fifo = self._fifo
        if fifo is None:
            return
        data = fit_frame(pcm)
        if self._resampler is not None:
            data = self._resampler.process(data)
        if self.channels > 1:
            data = expand_from_mono(data, self.channels)
        fifo.push(data)

    def close(self) -> None:
        super().close()
        if self._fifo is not None:
            self._fifo.close()


class SoundDeviceSession(AudioSession):
    def __init__(self, sd: Any, input_dev: int | None, output_dev: int | None, log: LogFn) -> None:
        self.muted = False
        self._input = _InputStream(sd, input_dev, log)
        self._output = _OutputStream(sd, output_dev, log)
        self._started = False
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            try:
                self._output.open()
                self._input.open()
            except Exception:
                self._output.close()
                self._input.close()
                raise
            self._started = True

    def stop(self) -> None:
        with self._lock:
            self._started = False
        self._input.close()
        self._output.close()

    def read_frame(self) -> bytes:
        frame = self._input.read()
        return SILENCE_FRAME if self.muted else frame

    def write_frame(self, pcm: bytes) -> None:
        self._output.write(pcm)


class SoundDeviceBackend(AudioBackend):
    name = "sounddevice"

    def __init__(self, sd_module: Any = None, log: LogFn | None = None) -> None:
        self._sd = sd_module
        self._loaded = sd_module is not None
        self._log = log or _log.warning
        self._ring: RingtonePlayer | None = None
        self._lock = threading.Lock()
        self.unavailable_reason = ""

    def _load(self) -> Any | None:
        if self._loaded:
            return self._sd
        self._loaded = True
        try:
            import sounddevice as sd  # import tardio: PortAudio pode faltar
        except ImportError as exc:
            self.unavailable_reason = f"sounddevice não instalado ({exc}). Use: pip install sounddevice"
        except OSError as exc:
            self.unavailable_reason = f"PortAudio não encontrado ({exc}). Use: sudo apt install libportaudio2"
        except Exception as exc:
            self.unavailable_reason = f"falha ao carregar sounddevice: {exc}"
        else:
            self._sd = sd
        return self._sd

    def is_available(self) -> bool:
        sd = self._load()
        if sd is None:
            return False
        try:
            devices = list(sd.query_devices())
        except Exception as exc:
            self.unavailable_reason = f"PortAudio não listou dispositivos: {exc}"
            return False
        if not devices:
            self.unavailable_reason = "nenhum dispositivo de áudio encontrado"
            return False
        self.unavailable_reason = ""
        return True

    # --- dispositivos ------------------------------------------------------
    def _devices(self) -> list[dict]:
        sd = self._load()
        if sd is None:
            return []
        try:
            return [dict(d) for d in sd.query_devices()]
        except Exception as exc:
            self._log(f"Falha ao listar dispositivos de áudio: {exc}")
            return []

    def _default_indexes(self) -> tuple[int | None, int | None]:
        try:
            pair = self._sd.default.device
            return _idx(pair[0]), _idx(pair[1])
        except Exception:
            return None, None

    def _list(self, channels_key: str, default_index: int | None) -> list[AudioDevice]:
        out: list[AudioDevice] = []
        seen: set[str] = set()
        for index, dev in enumerate(self._devices()):
            name = str(dev.get("name", ""))
            if not name or dev.get(channels_key, 0) <= 0 or name in seen:
                continue
            seen.add(name)
            out.append(AudioDevice(id=name, name=name, is_default=index == default_index))
        return out

    def list_inputs(self) -> list[AudioDevice]:
        return self._list("max_input_channels", self._default_indexes()[0])

    def list_outputs(self) -> list[AudioDevice]:
        return self._list("max_output_channels", self._default_indexes()[1])

    def _resolve(self, name: str | None, channels_key: str) -> int | None:
        """Nome => índice. ``None`` (padrão) ou nome ausente => ``None`` (padrão do PortAudio)."""
        if not name:
            return None
        for index, dev in enumerate(self._devices()):
            if dev.get("name") == name and dev.get(channels_key, 0) > 0:
                return index
        self._log(f"Dispositivo de áudio '{name}' não encontrado; usando o padrão.")
        return None

    # --- sessões e toques --------------------------------------------------
    def open_session(self, input_id: str | None, output_id: str | None) -> SoundDeviceSession:
        sd = self._load()
        if sd is None:
            raise AudioError(self.unavailable_reason or "sounddevice indisponível")
        return SoundDeviceSession(
            sd,
            self._resolve(input_id, "max_input_channels"),
            self._resolve(output_id, "max_output_channels"),
            self._log,
        )

    def start_ringtone(self, output_id: str | None = None, kind: str = "ring") -> None:
        sd = self._load()
        if sd is None:
            return
        self.stop_ringtone()
        out = _OutputStream(sd, self._resolve(output_id, "max_output_channels"), self._log)
        try:
            out.open()
            player = RingtonePlayer(kind, out.write, on_stop=out.close)
        except Exception as exc:  # toque nunca derruba o fluxo; só registra
            out.close()
            self._log(f"Não foi possível tocar o toque '{kind}': {exc}")
            return
        with self._lock:
            self._ring = player
        player.start()

    def stop_ringtone(self) -> None:
        with self._lock:
            player, self._ring = self._ring, None
        if player is not None:
            player.stop()
