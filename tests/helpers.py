"""Auxiliares de teste (spec v2, §11.1).

REGRA DE SEGURANÇA: todo teste que monta ``build_service``/``SoftphoneService``/
``create_secret_store`` usa ``keyring_module=False`` (ou um chaveiro falso injetado) e um
``home`` em diretório temporário. Nunca tocar o chaveiro real do usuário.
"""

from __future__ import annotations

import hashlib
import queue
import shutil
import socket
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from softphone.config.models import Account
from softphone.core.scheduler import SipTimers

__all__ = [
    "FakeClock", "FakeKeyring", "free_udp_port", "wait_until", "collect_events", "independent_digest",
    "make_account", "TmpHomeCase", "ServiceCase", "FAST_TIMERS", "drain", "app_threads",
]

FAST_TIMERS = SipTimers(t1=0.02, t2=0.08, t4=0.1)


class FakeClock:
    """Relógio manual para ``Scheduler`` (``advance`` / ``set``)."""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = float(start)

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += dt
        return self.t


class PasswordDeleteError(Exception):
    """Como ``keyring.errors.PasswordDeleteError`` (o núcleo compara pelo NOME do tipo)."""


class FakeKeyring:
    """Módulo ``keyring`` falso (DI). Guarda tudo em dicionário; nunca toca o chaveiro real."""

    class _Backend:
        pass

    def __init__(self, *, fail_set: bool = False, fail_get: bool = False) -> None:
        self.store: dict[tuple[str, str], str] = {}
        self.fail_set = fail_set
        self.fail_get = fail_get
        self.calls: list[tuple[str, str, str]] = []
        self.__name__ = "fake_keyring"

    def get_keyring(self):
        return self._Backend()

    def get_password(self, service: str, key: str):
        self.calls.append(("get", service, key))
        if self.fail_get:
            raise RuntimeError("keyring quebrado")
        return self.store.get((service, key))

    def set_password(self, service: str, key: str, value: str) -> None:
        self.calls.append(("set", service, key))
        if self.fail_set:
            raise RuntimeError("keyring quebrado")
        self.store[(service, key)] = value

    def delete_password(self, service: str, key: str) -> None:
        self.calls.append(("delete", service, key))
        if (service, key) not in self.store:
            raise PasswordDeleteError("não encontrado")
        del self.store[(service, key)]


def free_udp_port() -> int:
    """Porta UDP livre em 127.0.0.1 (efêmera do SO; fechada antes de devolver)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def wait_until(cond: Callable[[], Any], timeout: float = 3.0, interval: float = 0.005, msg: str = "") -> Any:
    """Espera ``cond()`` ficar verdadeiro (devolve o valor). Levanta ``AssertionError`` no timeout."""
    end = time.monotonic() + timeout
    while True:
        v = cond()
        if v:
            return v
        if time.monotonic() >= end:
            raise AssertionError(f"timeout ({timeout}s) esperando condição{': ' + msg if msg else ''}")
        time.sleep(interval)


def drain(q: "queue.Queue") -> list:
    out = []
    while True:
        try:
            out.append(q.get_nowait())
        except queue.Empty:
            return out


def collect_events(api_or_queue: Any, until: Callable[[list], Any] | None = None, timeout: float = 3.0,
                   acc: list | None = None) -> list:
    """Esvazia ``api.events`` até ``until(lista)`` ser verdadeiro. Devolve a lista acumulada.

    ``acc`` permite continuar acumulando entre chamadas (a lista é a mesma).
    """
    q = getattr(api_or_queue, "events", api_or_queue)
    events: list = acc if acc is not None else []
    end = time.monotonic() + timeout
    while True:
        try:
            events.append(q.get(timeout=0.02))
        except queue.Empty:
            pass
        if until is None:
            if q.empty():
                return events
        elif until(events):
            return events
        if time.monotonic() >= end:
            if until is not None:
                raise AssertionError(f"timeout esperando eventos; recebidos: {[type(e).__name__ for e in events][-15:]}")
            return events


def independent_digest(username: str, realm: str, password: str, method: str, uri: str, nonce: str,
                       nc: str = "00000001", cnonce: str = "", qop: str | None = "auth") -> str:
    """Resposta digest MD5 calculada só com ``hashlib`` (independente de ``domain.digest``)."""
    md5 = lambda s: hashlib.md5(s.encode()).hexdigest()  # noqa: E731
    ha1 = md5(f"{username}:{realm}:{password}")
    ha2 = md5(f"{method}:{uri}")
    if qop:
        return md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return md5(f"{ha1}:{nonce}:{ha2}")


def make_account(username: str = "1001", domain: str = "pbx.test", *, id: str = "", server: str = "127.0.0.1",
                 port: int = 5060, password: str | None = "pw", **kw: Any) -> Account:
    """Conta de teste. ``server`` padrão 127.0.0.1 (nunca resolve DNS de verdade)."""
    kw.setdefault("keepalive_s", 0)
    kw.setdefault("label", f"{username}@{domain}")
    return Account(id=id, username=username, domain=domain, server=server, port=port, password=password, **kw)


def app_threads() -> list[threading.Thread]:
    """Threads do app ainda vivas (reator, recepção SIP, mídia, toques)."""
    prefixes = ("softphone-reactor", "sip-recv", "media-", "ringtone-", "audio-")
    return [t for t in threading.enumerate() if t.is_alive() and t.name.startswith(prefixes)]


class TmpHomeCase(unittest.TestCase):
    """Cria ``self.home`` (Path) temporário removido ao final."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="softphone-qa-")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        self.home = Path(self._tmp) / "home"


class ServiceCase(TmpHomeCase):
    """Base dos E2E: monta ``build_service`` seguro (keyring desligado, home temporário, portas efêmeras)."""

    audio_backend_factory: Callable[[], Any] | None = None
    max_calls: int | None = None

    def build(self, *, home: Path | None = None, backend: Any = None, **kw: Any):
        from softphone.audio.loopback_backend import LoopbackBackend
        from softphone.core.factory import build_service

        backend = backend if backend is not None else (
            self.audio_backend_factory() if self.audio_backend_factory else LoopbackBackend())
        kw.setdefault("keyring_module", False)
        kw.setdefault("rtp_port_range", None)
        kw.setdefault("timers", FAST_TIMERS)
        svc = build_service(home or self.home, audio_backend=backend, **kw)
        svc.stop_timeout = 1.5
        self.addCleanup(svc.stop)
        self.backend = backend
        return svc
