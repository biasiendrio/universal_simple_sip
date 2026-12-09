"""Base dos E2E (spec v2, §11.2): ``SoftphoneService`` REAL + ``FakeSipServer`` em UDP no loopback.

Segurança: ``keyring_module=False``, ``home`` em tempfile, ``rtp_port_range=None`` (portas efêmeras), timers
rápidos (t1=0.02), nenhum áudio real (LoopbackBackend), nenhuma rede externa.
"""

from __future__ import annotations

import dataclasses
import queue
import threading
import time
from typing import Any, Callable

from softphone.core.events import CallStateChanged, IncomingCall, RegistrationChanged
from softphone.domain.enums import CallState, RegState
from tests.fake_uas import FakeSipServer
from tests.helpers import ServiceCase, app_threads, make_account, wait_until


class E2ECase(ServiceCase):
    # Os E2E herdados assumem várias contas registradas; o registro único tem testes próprios (test_single_registration).
    single_registration = False

    def setUp(self) -> None:
        super().setUp()
        self.servers: list[FakeSipServer] = []
        self.events: list[Any] = []
        self._ev_lock = threading.Lock()
        self._collector_stop = threading.Event()
        self._collector: threading.Thread | None = None
        self.svc = None
        self.addCleanup(self._stop_collector)

    # ------------------------------------------------------------------ servidores e serviço
    def server(self, **kw: Any) -> FakeSipServer:
        kw.setdefault("name", chr(ord("A") + len(self.servers)))
        s = FakeSipServer(**kw).start()
        self.servers.append(s)
        self.addCleanup(s.stop)
        return s

    def start_service(self, **kw: Any):
        svc = self.build(**kw)
        if svc.get_app_settings().single_registration != self.single_registration:
            svc.set_app_settings(dataclasses.replace(svc.get_app_settings(), single_registration=self.single_registration))
        self.svc = svc
        self._start_collector(svc.events)
        svc.start()
        return svc

    def add_account(self, srv: FakeSipServer, user: str = "1001", password: str = "pw", *, wait: bool = True, **kw: Any) -> str:
        acc = make_account(user, "pbx.test", server="127.0.0.1", port=srv.addr[1], password=password, **kw)
        aid = self.svc.set_account(acc)
        if wait:
            self.wait_reg(aid, RegState.REGISTERED)
        return aid

    def one_account(self, **kw: Any) -> tuple[FakeSipServer, str]:
        srv = self.server()
        self.start_service()
        return srv, self.add_account(srv, **kw)

    def two_accounts(self, **svc_kw: Any) -> tuple[FakeSipServer, FakeSipServer, str, str]:
        a, b = self.server(), self.server(users={"1002": "pw2"})
        self.start_service(**svc_kw)
        ida = self.add_account(a, "1001", "pw")
        idb = self.add_account(b, "1002", "pw2")
        return a, b, ida, idb

    # ------------------------------------------------------------------ eventos
    def _start_collector(self, q: "queue.Queue") -> None:
        def run() -> None:
            while not self._collector_stop.is_set():
                try:
                    ev = q.get(timeout=0.02)
                except queue.Empty:
                    continue
                with self._ev_lock:
                    self.events.append(ev)

        self._collector = threading.Thread(target=run, daemon=True, name="e2e-collector")
        self._collector.start()

    def _stop_collector(self) -> None:
        self._collector_stop.set()
        if self._collector is not None:
            self._collector.join(1)

    def evs(self, typ: type | None = None) -> list:
        with self._ev_lock:
            return [e for e in self.events if typ is None or isinstance(e, typ)]

    def wait_event(self, pred: Callable[[Any], bool], timeout: float = 3.0, msg: str = "") -> Any:
        return wait_until(lambda: next((e for e in self.evs() if pred(e)), None), timeout, msg=msg or "evento esperado")

    def wait_reg(self, account_id: str, state: RegState, timeout: float = 3.0) -> RegistrationChanged:
        return self.wait_event(lambda e: isinstance(e, RegistrationChanged) and e.account_id == account_id and e.state is state,
                               timeout, msg=f"registro {state.name} de {account_id}")

    def wait_call_state(self, call_id: str, state: CallState, timeout: float = 3.0) -> CallStateChanged:
        return self.wait_event(lambda e: isinstance(e, CallStateChanged) and e.call_id == call_id and e.state is state,
                               timeout, msg=f"chamada {call_id[:6]} em {state.name}")

    def last_state(self, call_id: str) -> CallStateChanged | None:
        ss = [e for e in self.evs(CallStateChanged) if e.call_id == call_id]
        return ss[-1] if ss else None

    def states(self, call_id: str) -> list[CallState]:
        return [e.state for e in self.evs(CallStateChanged) if e.call_id == call_id]

    def wait_incoming(self, n: int = 1, timeout: float = 3.0) -> IncomingCall:
        wait_until(lambda: len(self.evs(IncomingCall)) >= n, timeout, msg="IncomingCall")
        return self.evs(IncomingCall)[n - 1]

    def active_ids(self) -> list[str]:
        return [c.call_id for c in self.svc.list_calls() if c.is_active]

    def client_addr(self, srv: FakeSipServer, user: str = "1001") -> tuple[str, int]:
        return srv.wait_registered(user)[0]

    def assert_clean_shutdown(self) -> None:
        self.svc.stop()
        wait_until(lambda: not app_threads(), 2.0, msg=f"threads vivas: {[t.name for t in app_threads()]}")
        self.assertEqual(self.svc.allocator.in_use, [])
