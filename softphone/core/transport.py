"""Transporte UDP (spec v2, §4.2). Um ``Transport`` por conta.

Este módulo é um dos quatro lugares onde ``socket`` é permitido (com ``ws_transport.py``, ``media.py`` e
``rtp_ports.py``).
Também concentra a resolução de nomes e a descoberta do IP local, para que o resto do núcleo
não toque em socket (e para o ``FakeTransport`` poder substituí-las nos testes).
"""

from __future__ import annotations

import errno
import logging
import socket
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable

__all__ = ["Transport", "UdpTransport", "FakeTransport", "TransportError", "AddressInUse", "ResolveError",
           "resolve_ipv4", "local_ip_for", "DatagramHandler", "EventHandler", "Addr"]

log = logging.getLogger("softphone.transport")
Addr = tuple[str, int]
DatagramHandler = Callable[[bytes, Addr], None]


class TransportError(OSError):
    """Falha de transporte (envio, bind...)."""


class AddressInUse(TransportError):
    """A porta local já está em uso."""


class ResolveError(OSError):
    """Não foi possível resolver o servidor."""


def resolve_ipv4(host: str, port: int = 5060) -> Addr:
    """Resolve ``host`` para IPv4 via ``getaddrinfo`` (só A; sem SRV/NAPTR)."""
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise ResolveError(f"Não foi possível resolver o servidor {host!r}: {exc}") from exc
    if not infos:
        raise ResolveError(f"Não foi possível resolver o servidor {host!r}")
    return (infos[0][4][0], port)


def local_ip_for(remote: Addr) -> str:
    """IP local usado para alcançar ``remote`` (``connect`` UDP + ``getsockname``; não envia nada)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(remote)
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


EventHandler = Callable[[str, str], None]  # (kind, detail); kind: "connected" | "failed" | "closed"


class Transport(ABC):
    # Transporte confiável (WS/TCP) dispensa retransmissão de transações. Via/Contact seguem ``via_proto``.
    reliable: bool = False
    via_proto: str = "UDP"  # "UDP", "WS" ou "WSS"
    _event_handler: EventHandler | None = None

    def set_event_handler(self, handler: EventHandler | None) -> None:
        """Eventos de conexão (``connected``/``failed``/``closed``, ``detail`` em pt-BR). Pode ser chamado de
        qualquer thread: quem registra deve repassar ao reator. UDP nunca dispara."""
        self._event_handler = handler

    def _notify(self, kind: str, detail: str = "") -> None:
        handler = self._event_handler
        if handler is not None:
            try:
                handler(kind, detail)
            except Exception:
                log.exception("erro no tratador de eventos do transporte")

    @abstractmethod
    def start(self, on_datagram: DatagramHandler) -> None:
        """Abre o socket e começa a entregar datagramas (``on_datagram`` roda em qualquer thread)."""

    @abstractmethod
    def send(self, data: bytes, addr: Addr) -> None:
        """Envia um datagrama. Levanta ``TransportError`` em falha."""

    @abstractmethod
    def stop(self) -> None: ...

    @property
    @abstractmethod
    def local_addr(self) -> Addr: ...

    # DNS e IP local passam pelo transporte para serem substituíveis nos testes.
    def resolve(self, host: str, port: int) -> Addr:
        return resolve_ipv4(host, port)

    def local_ip_for(self, remote: Addr) -> str:
        return local_ip_for(remote)


class UdpTransport(Transport):
    def __init__(self, bind_ip: str = "0.0.0.0", port: int = 0) -> None:
        self._bind_ip = bind_ip
        self._port = port
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._on_datagram: DatagramHandler | None = None

    def start(self, on_datagram: DatagramHandler) -> None:
        if self._sock is not None:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((self._bind_ip, self._port))
        except OSError as exc:
            sock.close()
            if exc.errno == errno.EADDRINUSE:
                raise AddressInUse(f"porta {self._port} em uso") from exc
            raise TransportError(str(exc)) from exc
        sock.settimeout(0.2)
        self._sock = sock
        self._on_datagram = on_datagram
        self._stop.clear()
        self._thread = threading.Thread(target=self._recv_loop, args=(sock,), name=f"sip-recv-{sock.getsockname()[1]}", daemon=True)
        self._thread.start()

    def _recv_loop(self, sock: socket.socket) -> None:
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except ConnectionResetError:  # ICMP port unreachable em alguns SOs
                continue
            except OSError:
                if self._stop.is_set():
                    return
                self._stop.wait(0.05)
                continue
            handler = self._on_datagram
            if handler is not None and data:
                try:
                    handler(data, (addr[0], addr[1]))
                except Exception:  # nunca derruba a thread de recepção
                    log.exception("erro ao entregar datagrama")

    def send(self, data: bytes, addr: Addr) -> None:
        sock = self._sock
        if sock is None:
            raise TransportError("transporte fechado")
        try:
            sock.sendto(data, addr)
        except OSError as exc:
            raise TransportError(f"falha ao enviar para {addr[0]}:{addr[1]}: {exc}") from exc

    def stop(self) -> None:
        self._stop.set()
        sock, self._sock = self._sock, None
        thread, self._thread = self._thread, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._on_datagram = None

    @property
    def local_addr(self) -> Addr:
        if self._sock is not None:
            ip, port = self._sock.getsockname()
            return (ip, port)
        return (self._bind_ip, self._port)


class FakeTransport(Transport):
    """Transporte em memória para testes. Entrega síncrona via ``inject``; guarda o que foi enviado.

    - ``sent``: lista de ``(bytes, addr)``; ``take_sent()`` esvazia e devolve.
    - ``hosts``: ``{nome: ip}`` para ``resolve`` (nomes desconhecidos viram ``127.0.0.1``);
      ``fail_resolve=True`` simula DNS quebrado.
    - ``fail_send``: ``True`` faz ``send`` levantar ``TransportError`` (rede caída).
    - ``fail_start``: ``True`` faz ``start`` levantar ``AddressInUse``.
    - ``reliable`` / ``via_proto``: simulam um transporte confiável (ex.: ``reliable=True, via_proto="WS"``).
    - ``fire(kind, detail)``: dispara um evento de conexão (``connected``/``failed``/``closed``).
    """

    def __init__(self, local_ip: str = "127.0.0.1", port: int = 5060, *, hosts: dict[str, str] | None = None,
                 reliable: bool = False, via_proto: str = "UDP") -> None:
        self.reliable = reliable
        self.via_proto = via_proto
        self._local = (local_ip, port)
        self.hosts = dict(hosts or {})
        self.sent: list[tuple[bytes, Addr]] = []
        self.started = False
        self.stopped = False
        self.fail_send = False
        self.fail_start = False
        self.fail_resolve = False
        self._on_datagram: DatagramHandler | None = None
        self._lock = threading.Lock()
        self.on_send: Callable[[bytes, Addr], None] | None = None  # gancho opcional (ex.: auto-resposta)

    def start(self, on_datagram: DatagramHandler) -> None:
        if self.fail_start:
            raise AddressInUse("porta em uso")
        self._on_datagram = on_datagram
        self.started = True
        self.stopped = False

    def send(self, data: bytes, addr: Addr) -> None:
        if self.fail_send:
            raise TransportError("rede indisponível (simulada)")
        if self.stopped:
            raise TransportError("transporte fechado")
        with self._lock:
            self.sent.append((bytes(data), addr))
        if self.on_send is not None:
            self.on_send(bytes(data), addr)

    def stop(self) -> None:
        self.stopped = True
        self.started = False
        self._on_datagram = None

    @property
    def local_addr(self) -> Addr:
        return self._local

    def resolve(self, host: str, port: int) -> Addr:
        if self.fail_resolve:
            raise ResolveError(f"Não foi possível resolver o servidor {host!r}")
        if host in self.hosts:
            return (self.hosts[host], port)
        parts = host.split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            return (host, port)
        return ("127.0.0.1", port)

    def local_ip_for(self, remote: Addr) -> str:
        return self._local[0]

    def inject(self, data: bytes | str, addr: Addr = ("127.0.0.1", 5060)) -> None:
        """Simula a chegada de um datagrama."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        handler = self._on_datagram
        if handler is not None:
            handler(bytes(data), addr)

    def fire(self, kind: str, detail: str = "") -> None:
        """Simula um evento de conexão do transporte (mesma thread de quem chama)."""
        self._notify(kind, detail)

    def take_sent(self) -> list[tuple[bytes, Addr]]:
        with self._lock:
            out, self.sent = self.sent, []
        return out
