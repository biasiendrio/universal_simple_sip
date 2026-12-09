"""MediaStream: RTP por chamada (spec v2, §4.6 e §11.3). Sockets UDP no loopback com portas efêmeras."""

from __future__ import annotations

import socket
import struct
import threading
import time
import unittest
from array import array

from softphone.audio.base import FRAME_BYTES, SILENCE_FRAME, AudioBackend, AudioDevice, AudioError, AudioSession
from softphone.audio.loopback_backend import LoopbackBackend
from softphone.core.media import MODE_ATTACHED, MODE_DETACHED, MODE_RECVONLY, MediaStream, mix_pcm
from softphone.core.rtp_ports import RtpPortAllocator
from softphone.domain import g711
from softphone.domain.rtp import build_dtmf, build_rtp, parse_dtmf, parse_rtp
from tests.helpers import wait_until

LO = "127.0.0.1"


def pcm(*samples: int) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


def unpcm(data: bytes) -> list[int]:
    return list(struct.unpack(f"<{len(data) // 2}h", data))


def const_frame(v: int) -> bytes:
    return pcm(*([v] * 160))


class ConstSession(AudioSession):
    def __init__(self, frame: bytes) -> None:
        self.muted = False
        self.frame = frame
        self.written: list[bytes] = []
        self.started = self.stopped = False
        self._ev = threading.Event()

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def read_frame(self):
        self._ev.wait(0.015)
        return SILENCE_FRAME if self.muted else self.frame

    def write_frame(self, p):
        self.written.append(p)


class ConstBackend(AudioBackend):
    name = "const"

    def __init__(self, frame: bytes = b"") -> None:
        self.frame = frame or const_frame(3000)
        self.sessions: list[ConstSession] = []
        self.fail_open = False
        self.opened_with: list[tuple] = []

    def is_available(self):
        return True

    def list_inputs(self):
        return [AudioDevice("x", "x")]

    def list_outputs(self):
        return [AudioDevice("x", "x")]

    def open_session(self, input_id, output_id):
        self.opened_with.append((input_id, output_id))
        if self.fail_open:
            raise AudioError("sem dispositivo")
        s = ConstSession(self.frame)
        self.sessions.append(s)
        return s


class MediaCase(unittest.TestCase):
    def setUp(self):
        self.alloc = RtpPortAllocator(None, bind_ip=LO)
        self.addCleanup(self.alloc.close_all)
        self.peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.peer.bind((LO, 0))
        self.peer.settimeout(0.05)
        self.addCleanup(self.peer.close)
        self.received: list = []
        self.failures: list[str] = []
        self.dtmf: list[str] = []
        self.logs: list[str] = []
        self._stop_rx = threading.Event()
        self._rx = threading.Thread(target=self._rx_loop, daemon=True)
        self._rx.start()
        self.addCleanup(self._cleanup_rx)
        self.streams: list[MediaStream] = []

    def _cleanup_rx(self):
        self._stop_rx.set()
        self._rx.join(1)
        for s in self.streams:
            s.stop()

    def _rx_loop(self):
        while not self._stop_rx.is_set():
            try:
                data, addr = self.peer.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                self.received.append((time.monotonic(), parse_rtp(data), addr))
            except Exception:
                pass

    def make(self, backend=None, *, pt=0, dtmf=101, mode=MODE_ATTACHED, remote=True, start=True) -> MediaStream:
        sock = self.alloc.acquire()
        ms = MediaStream(sock, backend, "in-dev", "out-dev", on_failure=self.failures.append, on_dtmf=self.dtmf.append,
                         on_log=self.logs.append, name="t")
        if remote:
            ms.set_remote(LO, self.peer.getsockname()[1], pt, dtmf)
        ms.set_mode(mode)
        if start:
            ms.start()
        self.streams.append(ms)
        return ms

    def audio_pkts(self):
        return [p for _, p, _ in list(self.received) if p.payload_type in (0, 8)]

    def dtmf_pkts(self):
        return [p for _, p, _ in list(self.received) if p.payload_type == 101]

    def to_media(self, ms: MediaStream, data: bytes):
        self.peer.sendto(data, (LO, ms.local_port))


class MixTest(unittest.TestCase):
    def test_sum_and_saturation(self):
        out = unpcm(mix_pcm(pcm(1000, -1000, 30000, -30000, 32767), pcm(500, -500, 30000, -30000, 1)))
        self.assertEqual(out, [1500, -1500, 32767, -32768, 32767])

    def test_length_is_min_even(self):
        self.assertEqual(len(mix_pcm(bytes(10), bytes(6))), 6)
        self.assertEqual(len(mix_pcm(bytes(7), bytes(7))), 6)

    def test_silence_is_identity(self):
        a = const_frame(1234)
        self.assertEqual(mix_pcm(a, SILENCE_FRAME), a)

    def test_commutative(self):
        a, b = const_frame(100), const_frame(-300)
        self.assertEqual(mix_pcm(a, b), mix_pcm(b, a))


class SendTest(MediaCase):
    def test_attached_sends_paced_g711_with_sane_header(self):
        ms = self.make(ConstBackend())
        wait_until(lambda: len(self.audio_pkts()) >= 8)
        ms.stop()
        pk = self.audio_pkts()
        self.assertTrue(all(p.payload_type == 0 and len(p.payload) == 160 for p in pk))
        self.assertEqual(len({p.ssrc for p in pk}), 1)
        self.assertTrue(pk[0].marker)
        self.assertFalse(any(p.marker for p in pk[1:]))
        for a, b in zip(pk, pk[1:]):
            self.assertEqual((b.seq - a.seq) & 0xFFFF, 1)
            self.assertEqual((b.timestamp - a.timestamp) & 0xFFFFFFFF, 160)
        self.assertEqual(g711.decode(0, pk[3].payload)[:2], g711.decode(0, g711.encode(0, const_frame(3000)))[:2])
        # ritmo ~ 20 ms
        times = [t for t, p, _ in self.received if p.payload_type == 0]
        span = times[-1] - times[0]
        self.assertGreater(span, 0.02 * (len(times) - 1) * 0.5)
        self.assertLess(span, 0.02 * (len(times) - 1) * 3)

    def test_packets_come_from_the_rtp_socket_port(self):
        ms = self.make(ConstBackend())
        wait_until(lambda: self.received)
        self.assertEqual(self.received[0][2][1], ms.local_port)

    def test_random_ssrc_seq_ts_per_stream(self):
        a = self.make(ConstBackend(), start=False)
        b = self.make(ConstBackend(), start=False)
        self.assertNotEqual((a._ssrc, a._seq, a._ts), (b._ssrc, b._seq, b._ts))

    def test_pcma(self):
        self.make(ConstBackend(), pt=8)
        wait_until(lambda: len(self.audio_pkts()) >= 3)
        self.assertTrue(all(p.payload_type == 8 for p in self.audio_pkts()))
        self.assertEqual(g711.decode(8, self.audio_pkts()[2].payload)[:2], g711.decode(8, g711.encode(8, const_frame(3000)))[:2])

    def test_detached_sends_nothing_but_keeps_socket(self):
        ms = self.make(ConstBackend(), mode=MODE_DETACHED)
        time.sleep(0.25)
        self.assertEqual(self.received, [])
        self.assertEqual(ms.tx, 0)
        self.assertEqual(ms.sock.getsockname()[1], ms.local_port)
        self.assertFalse(ms.audio_open)

    def test_recvonly_sends_nothing(self):
        ms = self.make(ConstBackend(), mode=MODE_RECVONLY)
        time.sleep(0.25)
        self.assertEqual(self.received, [])

    def test_no_remote_no_send_and_no_crash(self):
        ms = self.make(ConstBackend(), remote=False)
        time.sleep(0.2)
        self.assertEqual(ms.tx, 0)
        self.assertTrue(ms.running)

    def test_remote_zero_address_not_used(self):
        ms = self.make(ConstBackend(), remote=False)
        ms.set_remote("0.0.0.0", 4000, 0, None)
        time.sleep(0.2)
        self.assertEqual(ms.tx, 0)

    def test_mute_sends_silence_but_keeps_flowing(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: len(self.audio_pkts()) >= 3)
        ms.set_mute(True)
        n = len(self.audio_pkts())
        wait_until(lambda: len(self.audio_pkts()) >= n + 6)
        last = self.audio_pkts()[-3:]
        self.assertTrue(all(p.payload == bytes([0xFF]) * 160 for p in last))
        self.assertTrue(be.sessions[0].muted)
        ms.set_mute(False)
        n = len(self.audio_pkts())
        wait_until(lambda: len(self.audio_pkts()) >= n + 6)
        self.assertNotEqual(self.audio_pkts()[-1].payload, bytes([0xFF]) * 160)

    def test_sessions_open_with_device_ids(self):
        be = ConstBackend()
        self.make(be)
        wait_until(lambda: be.opened_with)
        self.assertEqual(be.opened_with[0], ("in-dev", "out-dev"))


class ModeSwitchTest(MediaCase):
    def test_detach_closes_session_and_stops_sending_reattach_opens_new(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: len(self.audio_pkts()) >= 3)
        ms.set_mode(MODE_DETACHED)
        wait_until(lambda: be.sessions[0].stopped)
        time.sleep(0.1)
        n = len(self.audio_pkts())
        time.sleep(0.15)
        self.assertEqual(len(self.audio_pkts()), n)
        self.assertFalse(ms.audio_open)
        ms.set_mode(MODE_ATTACHED)
        wait_until(lambda: len(be.sessions) == 2)
        wait_until(lambda: len(self.audio_pkts()) > n)
        # marker volta a 1 no 1º pacote após a retomada
        self.assertTrue(any(p.marker for p in self.audio_pkts()[n:n + 2]))
        self.assertTrue(ms.audio_open)

    def test_audio_not_opened_while_detached(self):
        be = ConstBackend()
        ms = self.make(be, mode=MODE_DETACHED)
        time.sleep(0.15)
        self.assertEqual(be.sessions, [])
        ms.set_mode(MODE_ATTACHED)
        wait_until(lambda: len(be.sessions) == 1)

    def test_recvonly_opens_session_for_playback(self):
        # early media / espera remota: o áudio local é aberto (para tocar), mas nada é enviado
        be = ConstBackend()
        ms = self.make(be, mode=MODE_DETACHED)
        ms.set_mode(MODE_RECVONLY)
        wait_until(lambda: len(be.sessions) == 1)
        for i in range(6):
            self.to_media(ms, build_rtp(0, i, 160 * i, 7, g711.encode(0, const_frame(2000))))
        wait_until(lambda: be.sessions[0].written)
        self.assertEqual(self.received, [])

    def test_stop_closes_session_and_thread(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: be.sessions)
        ms.stop()
        self.assertTrue(be.sessions[0].stopped)
        self.assertFalse(ms.running)
        ms.stop()  # idempotente
        n = len(self.received)
        time.sleep(0.1)
        self.assertLessEqual(len(self.received) - n, 1)

    def test_no_thread_leak_after_stop(self):
        ms = self.make(ConstBackend())
        wait_until(lambda: ms.running)
        ms.stop()
        self.assertEqual([t for t in threading.enumerate() if t.name.startswith("media-t")], [])


class ReceiveTest(MediaCase):
    def feed(self, ms, n, pt=0, start_seq=0, value=2000):
        for i in range(n):
            self.to_media(ms, build_rtp(pt, start_seq + i, 160 * (start_seq + i), 99, g711.encode(pt, const_frame(value))))

    def test_received_audio_reaches_session_decoded(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: be.sessions)
        self.feed(ms, 10)
        wait_until(lambda: len(be.sessions[0].written) >= 5)
        frame = be.sessions[0].written[0]
        self.assertEqual(len(frame), FRAME_BYTES)
        self.assertTrue(all(abs(x - 2000) < 150 for x in unpcm(frame)))
        self.assertGreaterEqual(ms.rx, 5)

    def test_pcma_decode(self):
        be = ConstBackend()
        ms = self.make(be, pt=8)
        wait_until(lambda: be.sessions)
        self.feed(ms, 10, pt=8, value=-1500)
        wait_until(lambda: len(be.sessions[0].written) >= 5)
        self.assertTrue(all(abs(x + 1500) < 150 for x in unpcm(be.sessions[0].written[0])))

    def test_detached_discards_received(self):
        be = ConstBackend()
        ms = self.make(be, mode=MODE_DETACHED)
        self.feed(ms, 10)
        wait_until(lambda: ms.rx >= 10)
        time.sleep(0.1)
        self.assertEqual(be.sessions, [])
        ms.set_mode(MODE_ATTACHED)
        wait_until(lambda: be.sessions)
        time.sleep(0.15)
        self.assertEqual(be.sessions[0].written, [])  # nada acumulado durante a espera

    def test_loss_counted_from_sequence_gaps(self):
        ms = self.make(ConstBackend())
        self.feed(ms, 3, start_seq=0)
        self.feed(ms, 3, start_seq=8)  # perde 5
        wait_until(lambda: ms.rx >= 6)
        self.assertEqual(ms.lost, 5)
        self.assertEqual(ms.stats()["lost"], 5)

    def test_garbage_and_unknown_pt_ignored(self):
        be = ConstBackend()
        ms = self.make(be)
        self.to_media(ms, b"\x00\x01garbage")
        self.to_media(ms, build_rtp(18, 1, 160, 1, bytes(20)))
        time.sleep(0.15)
        self.assertEqual(ms.rx, 1)  # só o pacote RTP válido conta; o PT 18 é descartado
        self.assertTrue(ms.running)

    def test_first_packet_logged_once_with_origin(self):
        ms = self.make(ConstBackend())
        self.feed(ms, 5)
        wait_until(lambda: ms.rx >= 5)
        first = [l for l in self.logs if "first packet" in l]
        self.assertEqual(len(first), 1)
        self.assertIn("pt=0", first[0])
        self.assertIn(f"{LO}:{self.peer.getsockname()[1]}", first[0])

    def test_trace_is_summary_not_per_packet(self):
        ms = self.make(ConstBackend())
        self.feed(ms, 30)
        wait_until(lambda: ms.rx >= 30)
        self.assertLess(len([l for l in self.logs if "RTP" in l]), 5)


class ToneTest(MediaCase):
    def stream(self, ms, value, seconds=2.0):
        """Fluxo RTP contínuo (20 ms) em outra thread, para o tom ser misturado a áudio já tocando."""
        stop = threading.Event()

        def run():
            i = 0
            end = time.monotonic() + seconds
            while not stop.is_set() and time.monotonic() < end:
                self.to_media(ms, build_rtp(0, i, 160 * i, 5, g711.encode(0, const_frame(value))))
                i += 1
                time.sleep(0.02)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(lambda: (stop.set(), t.join(1)))

    def test_inject_tone_mixes_with_received_audio(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: be.sessions)
        self.stream(ms, 1000)
        wait_until(lambda: len(be.sessions[0].written) >= 4)
        ms.inject_tone(const_frame(5000) * 5)
        wait_until(lambda: any(abs(unpcm(f)[0] - 6000) < 400 for f in be.sessions[0].written))

    def test_inject_tone_alone_is_played(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: be.sessions)
        ms.inject_tone(const_frame(4000) * 2)
        wait_until(lambda: any(unpcm(f)[0] == 4000 for f in be.sessions[0].written))

    def test_tone_saturates(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: be.sessions)
        self.stream(ms, 30000)
        wait_until(lambda: len(be.sessions[0].written) >= 4)
        ms.inject_tone(const_frame(32000) * 5)
        wait_until(lambda: any(unpcm(f)[0] == 32767 for f in be.sessions[0].written))

    def test_tone_ignored_when_not_attached(self):
        be = ConstBackend()
        ms = self.make(be, mode=MODE_RECVONLY)
        wait_until(lambda: be.sessions)
        ms.inject_tone(const_frame(4000))
        for i in range(8):
            self.to_media(ms, build_rtp(0, i, 160 * i, 5, g711.encode(0, const_frame(100))))
        wait_until(lambda: be.sessions[0].written)
        self.assertFalse(any(abs(unpcm(f)[0] - 4000) < 300 for f in be.sessions[0].written))

    def test_tone_buffer_is_bounded(self):
        ms = self.make(ConstBackend(), start=False)
        for _ in range(50):
            ms.inject_tone(bytes(FRAME_BYTES * 50))
        self.assertLessEqual(len(ms._tone), FRAME_BYTES * 100 + FRAME_BYTES * 50)


class DtmfTest(MediaCase):
    def collect_digit(self, ms, digit="5"):
        self.assertTrue(ms.send_dtmf(digit))
        wait_until(lambda: sum(1 for p in self.dtmf_pkts() if parse_dtmf(p.payload).end) >= 3, timeout=3)
        time.sleep(0.05)
        return self.dtmf_pkts()

    def test_rfc2833_sequence(self):
        ms = self.make(ConstBackend())
        wait_until(lambda: self.audio_pkts())
        pk = self.collect_digit(ms, "5")
        evs = [parse_dtmf(p.payload) for p in pk]
        self.assertTrue(all(e.event == 5 for e in evs))
        ts = {p.timestamp for p in pk}
        self.assertEqual(len(ts), 1, "todos os pacotes de um dígito têm o mesmo timestamp")
        self.assertTrue(pk[0].marker)
        self.assertFalse(any(p.marker for p in pk[1:]))
        ends = [e for e in evs if e.end]
        starts = [e for e in evs if not e.end]
        self.assertEqual(len(ends), 3)
        self.assertGreaterEqual(len(starts), 3)
        self.assertTrue(all(e.duration == 1280 for e in ends))  # 160 ms a 8 kHz
        durs = [e.duration for e in starts]
        self.assertEqual(durs, sorted(durs))
        self.assertEqual(durs[0], 160)
        self.assertTrue(all(p.payload_type == 101 for p in pk))
        # fins são os 3 últimos
        self.assertEqual([e.end for e in evs[-3:]], [True] * 3)
        seqs = [p.seq for p in pk]
        self.assertEqual(seqs, list(range(seqs[0], seqs[0] + len(seqs))))

    def test_all_digits_map(self):
        ms = self.make(ConstBackend())
        for d, ev in (("0", 0), ("9", 9), ("*", 10), ("#", 11), ("A", 12), ("d", 15)):
            self.received.clear()
            pk = self.collect_digit(ms, d)
            self.assertEqual(parse_dtmf(pk[0].payload).event, ev, d)

    def test_pause_audio_during_dtmf_then_resume(self):
        ms = self.make(ConstBackend())
        wait_until(lambda: len(self.audio_pkts()) >= 3)
        self.collect_digit(ms)
        n = len(self.audio_pkts())
        wait_until(lambda: len(self.audio_pkts()) > n + 3)

    def test_custom_payload_type(self):
        ms = self.make(ConstBackend(), dtmf=96)
        ms.send_dtmf("1")
        wait_until(lambda: [p for _, p, _ in self.received if p.payload_type == 96])

    def test_without_telephone_event_returns_false(self):
        ms = self.make(ConstBackend(), dtmf=None)
        self.assertFalse(ms.send_dtmf("1"))
        time.sleep(0.1)
        self.assertEqual([p for _, p, _ in self.received if p.payload_type != 0], [])

    def test_invalid_digit_raises(self):
        ms = self.make(ConstBackend())
        with self.assertRaises(ValueError):
            ms.send_dtmf("x")

    def test_dtmf_not_sent_when_detached(self):
        ms = self.make(ConstBackend(), mode=MODE_DETACHED)
        ms.send_dtmf("5")
        time.sleep(0.2)
        self.assertEqual(self.received, [])

    def test_receive_dtmf_reported_once_per_digit(self):
        ms = self.make(ConstBackend())
        ts = 5000
        for i in range(3):  # pacotes do mesmo evento
            self.to_media(ms, build_rtp(101, 10 + i, ts, 5, build_dtmf(7, False, 160 * (i + 1))))
        for i in range(3):  # fim repetido 3x
            self.to_media(ms, build_rtp(101, 13 + i, ts, 5, build_dtmf(7, True, 800)))
        wait_until(lambda: self.dtmf)
        time.sleep(0.1)
        self.assertEqual(self.dtmf, ["7"])
        self.to_media(ms, build_rtp(101, 20, ts + 1600, 5, build_dtmf(11, True, 800)))
        wait_until(lambda: len(self.dtmf) == 2)
        self.assertEqual(self.dtmf, ["7", "#"])

    def test_received_dtmf_not_played_as_audio(self):
        be = ConstBackend()
        ms = self.make(be)
        wait_until(lambda: be.sessions)
        for i in range(5):
            self.to_media(ms, build_rtp(101, i, 100, 5, build_dtmf(3, i == 4, 160)))
        wait_until(lambda: self.dtmf)
        time.sleep(0.1)
        self.assertEqual(be.sessions[0].written, [])

    def test_unknown_event_code_ignored(self):
        ms = self.make(ConstBackend())
        self.to_media(ms, build_rtp(101, 1, 100, 5, build_dtmf(40, True, 160)))
        time.sleep(0.1)
        self.assertEqual(self.dtmf, [])


class AudioFailureTest(MediaCase):
    def test_open_failure_reports_and_call_continues_in_silence(self):
        be = ConstBackend()
        be.fail_open = True
        ms = self.make(be)
        wait_until(lambda: self.failures)
        self.assertIn("Falha ao abrir o áudio", self.failures[0])
        self.assertIn("sem dispositivo", self.failures[0])
        wait_until(lambda: len(self.audio_pkts()) >= 5)  # RTP de silêncio continua
        self.assertTrue(all(p.payload == bytes([0xFF]) * 160 for p in self.audio_pkts()[:5]))
        self.assertTrue(ms.running)

    def test_no_backend_is_silence(self):
        ms = self.make(None)
        wait_until(lambda: len(self.audio_pkts()) >= 3)
        self.assertEqual(self.failures, [])

    def test_read_failure_reported_once_and_stream_continues(self):
        class Bad(ConstSession):
            def read_frame(self):
                time.sleep(0.01)
                raise AudioError("microfone sumiu")

        class BadBackend(ConstBackend):
            def open_session(self, i, o):
                s = Bad(b"")
                self.sessions.append(s)
                return s

        ms = self.make(BadBackend())
        wait_until(lambda: self.failures)
        wait_until(lambda: len(self.audio_pkts()) >= 5)
        self.assertEqual(len([f for f in self.failures if "captura" in f]), 1)

    def test_write_failure_reported(self):
        class BadW(ConstSession):
            def write_frame(self, p):
                raise AudioError("alto-falante sumiu")

        class BadBackend(ConstBackend):
            def open_session(self, i, o):
                s = BadW(const_frame(100))
                self.sessions.append(s)
                return s

        ms = self.make(BadBackend())
        for i in range(8):
            self.to_media(ms, build_rtp(0, i, 160 * i, 5, g711.encode(0, const_frame(1000))))
            time.sleep(0.01)
        wait_until(lambda: any("reprodução" in f for f in self.failures))

    def test_start_failure_of_session_reported(self):
        class BadStart(ConstSession):
            def start(self):
                raise AudioError("não abriu")

        class B(ConstBackend):
            def open_session(self, i, o):
                return BadStart(b"")

        self.make(B())
        wait_until(lambda: self.failures)


class LoopbackIntegrationTest(MediaCase):
    def test_loopback_backend_roundtrip(self):
        be = LoopbackBackend()
        ms = self.make(be)
        wait_until(lambda: be.sessions)
        sess = be.sessions[0]
        for i in range(10):
            sess.write_frame(const_frame(500))  # o que "toca" volta como captura
        wait_until(lambda: any(g711.decode(0, p.payload)[:2] == g711.decode(0, g711.encode(0, const_frame(500)))[:2] for p in self.audio_pkts()))


if __name__ == "__main__":
    unittest.main()
