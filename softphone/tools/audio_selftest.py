"""Teste manual de áudio (spec v2, §6.4).

    python -m softphone.tools.audio_selftest --seconds 5

Lista os dispositivos, toca o toque por 1 s e depois leva o microfone ao alto-falante
(laço) pelo tempo pedido, mostrando o nível de sinal capturado. Use FONE DE OUVIDO: o
laço com alto-falante gera eco/microfonia.
"""

from __future__ import annotations

import argparse
import sys
import time
from array import array

from softphone.audio.base import FRAME_BYTES, AudioBackend, AudioError
from softphone.audio.factory import create_backend


def _peak(frame: bytes) -> int:
    samples = array("h")
    samples.frombytes(frame[: len(frame) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return max((abs(s) for s in samples), default=0)


def _print_devices(backend: AudioBackend) -> None:
    for title, devices in (("Entradas", backend.list_inputs()), ("Saídas", backend.list_outputs())):
        print(f"{title}:")
        for d in devices or []:
            mark = " (padrão)" if d.is_default else ""
            print(f"  [{d.id}] {d.name}{mark}")
        if not devices:
            print("  (nenhuma)")


def run_loop(backend: AudioBackend, seconds: float, input_id: str | None, output_id: str | None) -> dict:
    session = backend.open_session(input_id, output_id)
    session.start()
    frames = silent = peak = 0
    started = time.monotonic()
    try:
        while time.monotonic() - started < seconds:
            frame = session.read_frame()
            if len(frame) != FRAME_BYTES:
                raise AudioError(f"frame de captura com {len(frame)} bytes (esperado {FRAME_BYTES})")
            level = _peak(frame)
            peak = max(peak, level)
            silent += level == 0
            session.write_frame(frame)
            frames += 1
    finally:
        session.stop()
    return {"frames": frames, "silent": silent, "peak": peak, "elapsed": time.monotonic() - started}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m softphone.tools.audio_selftest", description=__doc__.split("\n\n")[0])
    parser.add_argument("--seconds", type=float, default=5.0, help="duração do laço (padrão: 5)")
    parser.add_argument("--backend", default="auto", choices=["auto", "sounddevice", "subprocess", "null"])
    parser.add_argument("--input", dest="input_id", default=None, help="id (nome) do microfone")
    parser.add_argument("--output", dest="output_id", default=None, help="id (nome) do alto-falante")
    parser.add_argument("--list", action="store_true", help="só lista os dispositivos")
    parser.add_argument("--no-ring", action="store_true", help="não toca o toque inicial")
    args = parser.parse_args(argv)

    messages: list[str] = []
    backend = create_backend(args.backend, log=messages.append)
    for msg in messages:
        print(f"[aviso] {msg}")
    print(f"Backend efetivo: {backend.name}")
    _print_devices(backend)
    if args.list:
        return 0

    if not args.no_ring:
        print("Tocando o toque por 1 s...")
        backend.start_ringtone(args.output_id, "ring")
        time.sleep(1.0)
        backend.stop_ringtone()

    print(f"Laço microfone -> alto-falante por {args.seconds:g} s (fale; use fone de ouvido)...")
    try:
        result = run_loop(backend, args.seconds, args.input_id, args.output_id)
    except AudioError as exc:
        print(f"FALHOU: {exc}")
        return 1
    print(
        f"Frames: {result['frames']} em {result['elapsed']:.2f} s | "
        f"silenciosos: {result['silent']} | pico: {result['peak']}/32767"
    )
    if backend.name == "null":
        print("Backend nulo: não há áudio real (instale sounddevice, ver README).")
    elif result["peak"] == 0:
        print("ATENÇÃO: nenhum sinal capturado (microfone mudo, errado ou sem permissão).")
    else:
        print("OK: sinal capturado e enviado ao alto-falante.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
