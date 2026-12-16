"""``MediaStream``: RTP de uma chamada (spec v2, §4.6). Um dos três módulos com ``socket``.

Uma thread por chamada com laço de 20 ms em agenda absoluta (``monotonic``). Modos:

- ``detached``: descarta o RTP recebido e não envia nada (espera local); mantém o socket;
- ``recvonly``: só toca o RTP recebido (early media / espera remota);
- ``attached``: laço completo (captura -> G.711 -> RTP; RTP -> PCM -> reprodução).

O ``AudioSession`` é aberto/fechado dentro da própria thread de mídia; falha de áudio vira
``on_failure(msg)`` e a chamada segue em silêncio (continua enviando RTP de silêncio).
O socket pertence ao ``RtpPortAllocator`` (quem fecha é ele).
"""

from __future__ import annotations

import logging
import random
import socket
import threading
import time
from array import array
from collections import deque
from collections.abc import Callable

from softphone.audio.base import FRAME_BYTES, FRAME_SAMPLES, SILENCE_FRAME, AudioBackend, AudioSession
from softphone.audio.gain import apply_gain, gain_for_percent
from softphone.core.events import AudioLevels
from softphone.domain import g711
from softphone.domain.rtp import RtpError, build_dtmf, build_rtp, digit_to_event, parse_dtmf, parse_rtp

__all__ = ["MediaStream", "mix_pcm", "MODE_DETACHED", "MODE_RECVONLY", "MODE_ATTACHED"]

log = logging.getLogger("softphone.media")

MODE_DETACHED = "detached"
MODE_RECVONLY = "recvonly"
MODE_ATTACHED = "attached"

TICK = 0.02
STATS_PERIOD = 5.0
JITTER_PREFILL = 2
JITTER_MAX = 6
DTMF_DEFAULT_MS = 160
MAX_TONE_BYTES = FRAME_BYTES * 100  # 2 s


def mix_pcm(a: bytes, b: bytes) -> bytes:
    """Soma duas amostras s16le (mesmo tamanho) com saturação."""
    n = min(len(a), len(b)) // 2 * 2
    xa = array("h")
    xa.frombytes(a[:n])
    xb = array("h")
    xb.frombytes(b[:n])
    out = array("h", [max(-32768, min(32767, x + y)) for x, y in zip(xa, xb)])
    return out.tobytes()


class MediaStream:
    def __init__(self, sock: socket.socket, backend: AudioBackend | None, input_id: str | None = None,
                 output_id: str | None = None, *, on_failure: Callable[[str], None] | None = None,
                 on_dtmf: Callable[[str], None] | None = None, on_log: Callable[[str], None] | None = None,
                 name: str = "", clock: Callable[[], float] = time.monotonic,
                 levels: Callable[[], AudioLevels] | None = None) -> None:
        self.sock = sock
        self.backend = backend
        self.input_id = input_id
        self.output_id = output_id
        self._on_failure = on_failure or (lambda m: None)
        self._on_dtmf = on_dtmf or (lambda d: None)
        self._log = on_log or (lambda t: None)
        self.name = name or "call"
        self._clock = clock
        self._levels_fn = levels
        self._lv = AudioLevels()  # snapshot lido uma vez por _tick (só a thread de mídia escreve)
        self._lv_failed = False  # registra a falha do getter de níveis só uma vez (o tick roda a cada 20 ms)
        self.local_port = sock.getsockname()[1]
        # negociado
        self.remote: tuple[str, int] | None = None
        self.payload_type = g711.PCMU
        self.dtmf_pt: int | None = None
        # estado compartilhado (lock)
        self._lock = threading.Lock()
        self._desired_mode = MODE_DETACHED
        self._tone = bytearray()
        self._dtmf_req: deque[tuple[int, int]] = deque()
        self.muted = False
        # thread
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        # estado só da thread
        self._mode = MODE_DETACHED
        self._session: AudioSession | None = None
        self._ssrc = random.getrandbits(32)
        self._seq = random.getrandbits(16)
        self._ts = random.getrandbits(32)
        self._marker = True
        self._jit: deque[bytes] = deque()
        self._pcm = bytearray()
        self._primed = False
        self._dtmf: dict | None = None
        self._last_dtmf_ts: int | None = None
        # estatísticas
        self.tx = 0
        self.rx = 0
        self.lost = 0
        self.sent_audio = 0  # pacotes de áudio (não DTMF) enviados
        self._last_seq: int | None = None
        self._first_rx = False
        self._last_stats = (0, 0, 0)
        self._send_error_logged = False

    # ------------------------------------------------------------------ controle (qualquer thread)
    def set_remote(self, ip: str, port: int, payload_type: int, dtmf_pt: int | None) -> None:
        with self._lock:
            self.remote = (ip, port)
            self.payload_type = payload_type if payload_type in (0, 8) else 0
            self.dtmf_pt = dtmf_pt

    def set_mode(self, mode: str) -> None:
        with self._lock:
            self._desired_mode = mode

    @property
    def mode(self) -> str:
        return self._desired_mode

    def set_mute(self, on: bool) -> None:
        self.muted = bool(on)
        s = self._session
        if s is not None:
            try:
                s.muted = self.muted
            except Exception:
                pass

    def inject_tone(self, pcm: bytes) -> None:
        """Mistura ``pcm`` (8 kHz s16le) no caminho de reprodução (bipe de espera)."""
        with self._lock:
            if len(self._tone) < MAX_TONE_BYTES:
                self._tone += pcm

    def send_dtmf(self, digit: str, duration_ms: int = DTMF_DEFAULT_MS) -> bool:
        if self.dtmf_pt is None:
            return False
        ev = digit_to_event(digit)
        with self._lock:
            self._dtmf_req.append((ev, int(duration_ms * 8)))
        return True

    def stats(self) -> dict[str, int]:
        return {"tx": self.tx, "rx": self.rx, "lost": self.lost, "audio_tx": self.sent_audio}

    @property
    def audio_open(self) -> bool:
        return self._session is not None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name=f"media-{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._close_session()
        self._log(f"RTP encerrado tx={self.tx} rx={self.rx} lost={self.lost}")

    @property
    def running(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    # ------------------------------------------------------------------ thread
    def _run(self) -> None:
        try:
            self.sock.setblocking(False)
        except OSError:
            return
        next_t = self._clock()
        next_stats = next_t + STATS_PERIOD
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # mídia nunca derruba o núcleo
                log.exception("erro no laço de mídia")
            now = self._clock()
            if now >= next_stats:
                self._emit_stats()
                next_stats = now + STATS_PERIOD
            next_t += TICK
            delay = next_t - self._clock()
            if delay > 0:
                if self._stop.wait(delay):
                    break
            elif delay < -0.2:
                next_t = self._clock()
        self._close_session()

    def _tick(self) -> None:
        self._refresh_levels()
        self._apply_mode()
        self._drain_rx()
        frame: bytes | None = None
        if self._mode == MODE_ATTACHED:
            frame = self._read_frame()
        self._ts = (self._ts + FRAME_SAMPLES) & 0xFFFFFFFF
        if self._mode == MODE_ATTACHED:
            self._start_dtmf_if_requested()
            if self._dtmf is not None:
                self._send_dtmf_tick()
            elif frame is not None:
                self._send_audio(frame)
        else:
            with self._lock:
                self._dtmf_req.clear()
            self._dtmf = None
            self._marker = True
        self._play()

    def _refresh_levels(self) -> None:
        fn = self._levels_fn
        if fn is None:
            return
        try:
            self._lv = fn()
            self._lv_failed = False
        except Exception:
            if not self._lv_failed:
                self._lv_failed = True
                log.exception("falha ao ler níveis de áudio (mantendo os últimos níveis; não repete até voltar a funcionar)")

    # --- modo / sessão de áudio
    def _apply_mode(self) -> None:
        with self._lock:
            want = self._desired_mode
        if want == self._mode:
            return
        old = self._mode
        self._mode = want
        if want == MODE_DETACHED:
            self._close_session()
            self._jit.clear()
            self._pcm.clear()
            self._primed = False
        elif old == MODE_DETACHED:
            self._open_session()
        if want == MODE_ATTACHED:
            self._marker = True

    def _open_session(self) -> None:
        if self.backend is None:
            return
        try:
            sess = self.backend.open_session(self.input_id, self.output_id)
            sess.muted = self.muted
            sess.start()
        except Exception as exc:
            self._session = None
            self._on_failure(f"Falha ao abrir o áudio ({getattr(self.backend, 'name', '?')}): {exc}")
            return
        self._session = sess
        self._log(f"áudio aberto (backend {getattr(self.backend, 'name', '?')})")

    def _close_session(self) -> None:
        sess, self._session = self._session, None
        if sess is not None:
            try:
                sess.stop()
            except Exception:
                log.exception("erro ao fechar sessão de áudio")
            self._log(f"áudio fechado (backend {getattr(self.backend, 'name', '?')})")

    def _read_frame(self) -> bytes:
        sess = self._session
        if sess is None:
            return SILENCE_FRAME
        try:
            frame = sess.read_frame()
        except Exception as exc:
            self._session = None
            self._on_failure(f"Falha na captura de áudio: {exc}")
            return SILENCE_FRAME
        lv = self._lv
        if self.muted or lv.input_muted:
            return SILENCE_FRAME
        if len(frame) != FRAME_BYTES:
            frame = (bytes(frame) + SILENCE_FRAME)[:FRAME_BYTES]
        if lv.input_volume < 100:
            frame = apply_gain(frame, gain_for_percent(lv.input_volume))
        return frame

    # --- envio
    def _send_packet(self, pt: int, payload: bytes, ts: int, marker: bool) -> None:
        remote = self.remote
        if remote is None or remote[0] == "0.0.0.0" or remote[1] == 0:
            return
        pkt = build_rtp(pt, self._seq, ts, self._ssrc, payload, marker)
        self._seq = (self._seq + 1) & 0xFFFF
        try:
            self.sock.sendto(pkt, remote)
            self.tx += 1
        except (BlockingIOError, InterruptedError):
            pass
        except OSError as exc:
            if not self._send_error_logged:
                self._send_error_logged = True
                self._log(f"erro ao enviar RTP para {remote[0]}:{remote[1]}: {exc}")

    def _send_audio(self, frame: bytes) -> None:
        payload = g711.encode(self.payload_type, frame)
        self._send_packet(self.payload_type, payload, self._ts, self._marker)
        self._marker = False
        self.sent_audio += 1

    def _start_dtmf_if_requested(self) -> None:
        if self._dtmf is not None:
            return
        with self._lock:
            req = self._dtmf_req.popleft() if self._dtmf_req else None
        if req is not None and self.dtmf_pt is not None:
            self._dtmf = {"event": req[0], "total": max(req[1], FRAME_SAMPLES), "ts": self._ts, "n": 0}

    def _send_dtmf_tick(self) -> None:
        st = self._dtmf
        assert st is not None and self.dtmf_pt is not None
        n = st["n"]
        dur = min((n + 1) * FRAME_SAMPLES, st["total"])
        last = dur >= st["total"]
        if n == 0:
            for i in range(3):
                self._send_packet(self.dtmf_pt, build_dtmf(st["event"], False, FRAME_SAMPLES), st["ts"], i == 0)
            if last:
                self._finish_dtmf(st)
        elif last:
            self._finish_dtmf(st)
        else:
            self._send_packet(self.dtmf_pt, build_dtmf(st["event"], False, dur), st["ts"], False)
        st["n"] = n + 1

    def _finish_dtmf(self, st: dict) -> None:
        assert self.dtmf_pt is not None
        for _ in range(3):
            self._send_packet(self.dtmf_pt, build_dtmf(st["event"], True, st["total"]), st["ts"], False)
        self._dtmf = None
        self._marker = True

    # --- recepção
    def _drain_rx(self) -> None:
        for _ in range(64):
            try:
                data, addr = self.sock.recvfrom(2048)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            try:
                pkt = parse_rtp(data)
            except RtpError:
                continue
            self.rx += 1
            if not self._first_rx:
                self._first_rx = True
                self._log(f"RTP first packet pt={pkt.payload_type} ssrc={pkt.ssrc:#x} from {addr[0]}:{addr[1]}")
            is_dtmf = (self.dtmf_pt is not None and pkt.payload_type == self.dtmf_pt) or (self.dtmf_pt is None and pkt.payload_type == 101)
            if is_dtmf:
                self._handle_rx_dtmf(pkt.timestamp, pkt.payload)
                continue
            if pkt.payload_type not in (0, 8):
                continue
            if self._last_seq is not None:
                gap = (pkt.seq - self._last_seq - 1) & 0xFFFF
                if 0 < gap < 1000:
                    self.lost += gap
            self._last_seq = pkt.seq
            if self._mode != MODE_DETACHED and pkt.payload:
                try:
                    self._jit.append(g711.decode(pkt.payload_type, pkt.payload))
                except ValueError:
                    continue
                while len(self._jit) > JITTER_MAX:
                    self._jit.popleft()

    def _handle_rx_dtmf(self, ts: int, payload: bytes) -> None:
        try:
            ev = parse_dtmf(payload)
        except RtpError:
            return
        if ev.digit is None or ts == self._last_dtmf_ts:
            return
        self._last_dtmf_ts = ts
        try:
            self._on_dtmf(ev.digit)
        except Exception:
            log.exception("callback de DTMF")

    # --- reprodução
    def _play(self) -> None:
        if self._mode == MODE_DETACHED:
            return
        sess = self._session
        if not self._primed and len(self._jit) >= JITTER_PREFILL:
            self._primed = True
        frame: bytes | None = None
        if self._primed or self._pcm:
            while len(self._pcm) < FRAME_BYTES and self._jit:
                self._pcm += self._jit.popleft()
            if len(self._pcm) >= FRAME_BYTES:
                frame = bytes(self._pcm[:FRAME_BYTES])
                del self._pcm[:FRAME_BYTES]
            else:
                self._primed = False
        with self._lock:
            tone = None
            if self._tone and self._mode == MODE_ATTACHED:
                tone = bytes(self._tone[:FRAME_BYTES])
                del self._tone[:FRAME_BYTES]
        if tone is not None:
            tone = (tone + SILENCE_FRAME)[:FRAME_BYTES]
            frame = mix_pcm(frame, tone) if frame is not None else tone
        if frame is not None:
            lv = self._lv
            if lv.output_muted:
                frame = SILENCE_FRAME
            elif lv.output_volume < 100:
                frame = apply_gain(frame, gain_for_percent(lv.output_volume))
        if frame is not None and sess is not None:
            try:
                sess.write_frame(frame)
            except Exception as exc:
                self._session = None
                self._on_failure(f"Falha na reprodução de áudio: {exc}")

    def _emit_stats(self) -> None:
        cur = (self.tx, self.rx, self.lost)
        if cur == self._last_stats and self._mode == MODE_DETACHED:
            return
        d = tuple(c - p for c, p in zip(cur, self._last_stats))
        self._last_stats = cur
        self._log(f"RTP tx={d[0]} rx={d[1]} lost={d[2]} (5 s) mode={self._mode}")
