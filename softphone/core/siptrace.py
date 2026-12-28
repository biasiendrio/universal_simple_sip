"""``SipTracer``: trace SIP com segredos mascarados (spec v2, §7).

- Buffer circular de 500 linhas, sempre ativo.
- Arquivo ``<home>/logs/sip-trace.log`` rotativo (1 MB x 5), diretório 0700 e arquivo 0600, só com o trace
  ligado (``set_stream(True)``): em uso normal nada é gravado em disco.
- ``LogLine`` no ``sink`` só quando ``set_stream(True)`` (``AppSettings.sip_trace``).
- Toda mensagem passa por ``mask_sip_message``; não existe caminho que grave a mensagem crua.
- Nunca levanta exceção para o chamador.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from softphone.core.events import LogLine
from softphone.domain.sip_mask import mask_sip_message

__all__ = ["SipTracer", "BUFFER_LINES", "TRACE_FILENAME"]

BUFFER_LINES = 500
TRACE_FILENAME = "sip-trace.log"
MAX_BYTES = 1_000_000
BACKUPS = 5


class _RotatingFile:
    def __init__(self, path: Path, max_bytes: int = MAX_BYTES, backups: int = BACKUPS) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self.backups = backups
        self._fh: TextIO | None = None
        self._size = 0

    def _open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self._fh = os.fdopen(fd, "a", encoding="utf-8")
        try:
            self._size = os.path.getsize(self.path)
        except OSError:
            self._size = 0

    def _rotate(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None
        for i in range(self.backups - 1, 0, -1):
            src = self.path.with_name(f"{self.path.name}.{i}")
            dst = self.path.with_name(f"{self.path.name}.{i + 1}")
            if src.exists():
                os.replace(src, dst)
        if self.path.exists():
            os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))

    def write(self, text: str) -> None:
        if self._fh is None:
            self._open()
        assert self._fh is not None
        data_len = len(text.encode("utf-8")) + 1
        if self._size + data_len > self.max_bytes and self._size > 0:
            self._rotate()
            self._open()
        self._fh.write(text + "\n")
        self._fh.flush()
        self._size += data_len

    def close(self) -> None:
        if self._fh:
            try:
                self._fh.close()
            finally:
                self._fh = None


def _fmt_addr(a: tuple[str, int] | None) -> str:
    return f"{a[0]}:{a[1]}" if a else "?"


class SipTracer:
    def __init__(self, home: Path | str, clock: Callable[[], float] = time.time,
                 sink: Callable[[LogLine], None] | None = None, *, max_bytes: int = MAX_BYTES, backups: int = BACKUPS) -> None:
        self.home = Path(home)
        self._clock = clock
        self._sink = sink
        self._lock = threading.Lock()
        self._buffer: deque[str] = deque(maxlen=BUFFER_LINES)
        self._stream = False
        self._stderr = False
        self._file: _RotatingFile | None = None
        self._extra: _RotatingFile | None = None
        self.path = self.home / "logs" / TRACE_FILENAME
        self._max_bytes = max_bytes
        self._backups = backups
        self._file_failed = False

    # ---- configuração
    def set_stream(self, on: bool) -> None:
        self._stream = bool(on)

    @property
    def streaming(self) -> bool:
        return self._stream

    def set_stderr(self, on: bool) -> None:
        self._stderr = bool(on)

    def set_extra_file(self, path: Path | str | None) -> None:
        with self._lock:
            if self._extra:
                self._extra.close()
            self._extra = _RotatingFile(Path(path), self._max_bytes, self._backups) if path else None

    def get_path(self) -> Path:
        return self.path

    def get_buffer(self) -> list[str]:
        with self._lock:
            return list(self._buffer)

    def close(self) -> None:
        with self._lock:
            for f in (self._file, self._extra):
                if f:
                    f.close()
            self._file = None

    # ---- registro
    def _ts(self) -> str:
        return datetime.fromtimestamp(self._clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def _emit(self, text: str, account_id: str) -> None:
        with self._lock:
            for line in text.splitlines() or [""]:
                self._buffer.append(line)
            self._write_files(text)
        if self._stderr:
            try:
                print(text, file=sys.stderr, flush=True)
            except Exception:
                pass
        if self._stream and self._sink is not None:
            try:
                self._sink(LogLine(text=text, account_id=account_id))
            except Exception:
                pass

    def _write_files(self, text: str) -> None:
        try:
            if self._stream and self._file is None and not self._file_failed:
                from softphone.config.paths import logs_dir

                logs_dir(self.home)  # cria logs/ com 0700
                self._file = _RotatingFile(self.path, self._max_bytes, self._backups)
            if self._stream and self._file is not None:
                self._file.write(text)
        except Exception:
            self._file_failed = True
        if self._extra is not None:
            try:
                self._extra.write(text)
            except Exception:
                pass

    def message(self, direction: str, account_id: str, local: tuple[str, int] | None,
                remote: tuple[str, int] | None, raw: bytes | str) -> None:
        try:
            masked = mask_sip_message(raw).rstrip("\r\n")
            size = len(raw)
            if direction == "SEND":
                path = f"{_fmt_addr(local)} -> {_fmt_addr(remote)}"
            else:
                path = f"{_fmt_addr(remote)} -> {_fmt_addr(local)}"
            acct = f" acct={account_id}" if account_id else ""
            head = f"{self._ts()} {direction}{acct} {path} ({size} bytes)"
            body = "\n".join(masked.splitlines())
            self._emit(f"{head}\n{body}\n----", account_id)
        except Exception:
            pass

    def event(self, text: str, account_id: str = "", call_id: str = "") -> None:
        try:
            acct = f" acct={account_id}" if account_id else ""
            call = f" call={call_id}" if call_id else ""
            self._emit(f"{self._ts()} INFO{acct}{call} {text}", account_id)
        except Exception:
            pass
