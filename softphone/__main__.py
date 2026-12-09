"""Ponto de entrada: ``python -m softphone [--demo] [--home DIR] [--sip-trace] ...``."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from softphone import APP_NAME


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="softphone", description=f"{APP_NAME} (Tkinter)")
    p.add_argument("--demo", action="store_true", help="usa o serviço de demonstração (sem rede nem áudio)")
    p.add_argument("--demo-speed", type=float, default=1.0, help="acelera o roteiro do --demo (padrão 1.0)")
    p.add_argument("--home", type=Path, default=None, help="diretório de dados (padrão: SOFTPHONE_HOME ou ~/.config/softphone)")
    p.add_argument("--sip-trace", action="store_true", help="liga o SIP trace e o ecoa em stderr")
    p.add_argument("--sip-trace-file", type=Path, default=None, metavar="CAMINHO", help="grava também as linhas de trace neste arquivo")
    p.add_argument("--log-level", default="WARNING", choices=["DEBUG", "INFO", "WARNING", "ERROR"], help="nível do logging Python")
    return p


def _ensure_std_streams() -> None:
    """Executável Windows sem console (PyInstaller --windowed) tem stdout/stderr = None."""
    import os

    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    _ensure_std_streams()
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from softphone.ui import app as ui_app

    trace_on = args.sip_trace or args.sip_trace_file is not None
    # serviço real: o próprio tracer escreve em stderr/arquivo (evita duplicar); no --demo não há tracer
    sink = ui_app.LogSink(to_stderr=args.sip_trace, path=args.sip_trace_file) if trace_on and args.demo else None

    if args.demo:
        from softphone.ui.dev_fake import FakeSoftphoneService

        api = FakeSoftphoneService(speed=args.demo_speed)
    else:
        try:
            from softphone.core.factory import build_service  # importação tardia (backend em paralelo)

            api = build_service(args.home)
        except Exception as exc:  # backend ausente, banco novo demais, etc.
            msg = f"Não foi possível iniciar o serviço: {type(exc).__name__}: {exc}"
            print(msg, file=sys.stderr)
            ui_app.show_fatal(APP_NAME, msg)
            return 1

    tracer = getattr(api, "tracer", None)  # só o serviço real tem (o --demo não)
    if tracer is not None:
        if args.sip_trace:
            tracer.set_stderr(True)
        if args.sip_trace_file is not None:
            tracer.set_extra_file(args.sip_trace_file)
    api.start()
    if trace_on:
        api.set_sip_trace(True)
    return ui_app.run(api, demo=args.demo, log_sink=sink)


if __name__ == "__main__":
    sys.exit(main())
