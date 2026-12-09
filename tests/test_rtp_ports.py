"""RtpPortAllocator (spec v2, §4.4 e §11.3). Sem portas fixas: a faixa de teste é sondada no loopback."""

from __future__ import annotations

import socket
import unittest

from softphone.core.rtp_ports import PortExhausted, RtpPortAllocator
from tests.helpers import free_udp_port

LO = "127.0.0.1"


def probe_even_range(width: int = 6) -> tuple[int, int]:
    """Procura uma faixa [p, p+width] (p par) totalmente livre, partindo de uma porta efêmera do SO."""
    for _ in range(200):
        base = free_udp_port()
        base -= base % 2
        if base + width > 65000 or base < 20000:
            continue
        socks = []
        try:
            for p in range(base, base + width + 1):
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                socks.append(s)
                s.bind((LO, p))
            return base, base + width
        except OSError:
            continue
        finally:
            for s in socks:
                s.close()
    raise unittest.SkipTest("não achei faixa livre de portas UDP")


class EphemeralTest(unittest.TestCase):
    def setUp(self):
        self.a = RtpPortAllocator(None, bind_ip=LO)
        self.addCleanup(self.a.close_all)

    def test_distinct_ports_and_tracking(self):
        socks = [self.a.acquire() for _ in range(5)]
        ports = [s.getsockname()[1] for s in socks]
        self.assertEqual(len(set(ports)), 5)
        self.assertEqual(self.a.in_use, sorted(ports))
        self.assertTrue(all(s.getsockname()[0] == LO for s in socks))

    def test_release_frees_and_closes(self):
        s = self.a.acquire()
        port = s.getsockname()[1]
        self.a.release(s)
        self.assertEqual(self.a.in_use, [])
        self.assertEqual(s.fileno(), -1)
        again = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(again.close)
        again.bind((LO, port))  # a porta voltou ao SO

    def test_release_idempotent_none_and_closed_socket(self):
        s = self.a.acquire()
        self.a.release(None)
        self.a.release(s)
        self.a.release(s)  # já fechado
        self.assertEqual(self.a.in_use, [])

    def test_release_of_externally_closed_socket_cleans_registry(self):
        s = self.a.acquire()
        s.close()
        self.a.release(s)
        self.assertEqual(self.a.in_use, [])

    def test_close_all(self):
        socks = [self.a.acquire() for _ in range(3)]
        self.a.close_all()
        self.assertEqual(self.a.in_use, [])
        self.assertTrue(all(s.fileno() == -1 for s in socks))
        self.a.close_all()

    def test_socket_is_usable_for_udp(self):
        s = self.a.acquire()
        peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(peer.close)
        peer.sendto(b"oi", (LO, s.getsockname()[1]))
        s.settimeout(1)
        self.assertEqual(s.recvfrom(10)[0], b"oi")

    def test_invalid_bind_ip_raises_port_exhausted(self):
        a = RtpPortAllocator(None, bind_ip="203.0.113.77")  # endereço que não é da máquina
        with self.assertRaises(PortExhausted):
            a.acquire()
        self.assertEqual(a.in_use, [])


class RangeTest(unittest.TestCase):
    def setUp(self):
        self.lo, self.hi = probe_even_range(6)
        self.a = RtpPortAllocator((self.lo, self.hi), bind_ip=LO)
        self.addCleanup(self.a.close_all)

    def test_only_even_ports_in_range(self):
        ports = []
        for _ in range(4):
            ports.append(self.a.acquire().getsockname()[1])
        self.assertTrue(all(p % 2 == 0 and self.lo <= p <= self.hi for p in ports), ports)
        self.assertEqual(len(set(ports)), 4)

    def test_exhaustion_then_release_reuses(self):
        socks = [self.a.acquire() for _ in range(4)]  # lo, lo+2, lo+4, lo+6
        with self.assertRaises(PortExhausted) as cm:
            self.a.acquire()
        self.assertIsInstance(cm.exception, OSError)
        self.assertIn(f"{self.lo}-{self.hi}", str(cm.exception))
        port = socks[1].getsockname()[1]
        self.a.release(socks[1])
        again = self.a.acquire()
        self.assertEqual(again.getsockname()[1], port)

    def test_odd_lower_bound_starts_at_next_even(self):
        a = RtpPortAllocator((self.lo + 1, self.hi), bind_ip=LO)
        self.addCleanup(a.close_all)
        got = {a.acquire().getsockname()[1] for _ in range(3)}
        self.assertEqual(got, {self.lo + 2, self.lo + 4, self.lo + 6})
        with self.assertRaises(PortExhausted):
            a.acquire()

    def test_busy_port_is_skipped(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(blocker.close)
        blocker.bind((LO, self.lo))
        got = {self.a.acquire().getsockname()[1] for _ in range(3)}
        self.assertEqual(got, {self.lo + 2, self.lo + 4, self.lo + 6})
        with self.assertRaises(PortExhausted):
            self.a.acquire()

    def test_allocation_order_is_not_sequential_always(self):
        firsts = set()
        for _ in range(40):
            a = RtpPortAllocator((self.lo, self.hi), bind_ip=LO)
            s = a.acquire()
            firsts.add(s.getsockname()[1])
            a.close_all()
        self.assertGreater(len(firsts), 1)

    def test_range_with_single_odd_port_is_empty(self):
        a = RtpPortAllocator((self.lo + 1, self.lo + 1), bind_ip=LO)
        with self.assertRaises(PortExhausted):
            a.acquire()

    def test_thread_safety_no_duplicates(self):
        import threading

        a = RtpPortAllocator(None, bind_ip=LO)
        self.addCleanup(a.close_all)
        got, lock = [], threading.Lock()

        def work():
            for _ in range(20):
                s = a.acquire()
                with lock:
                    got.append(s.getsockname()[1])

        ts = [threading.Thread(target=work) for _ in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(got), 100)
        self.assertEqual(len(set(got)), 100)
        self.assertEqual(len(a.in_use), 100)


class DefaultsTest(unittest.TestCase):
    def test_default_range_and_bind(self):
        a = RtpPortAllocator()
        self.assertEqual((a.port_range, a.bind_ip), ((40000, 40199), "0.0.0.0"))


if __name__ == "__main__":
    unittest.main()
