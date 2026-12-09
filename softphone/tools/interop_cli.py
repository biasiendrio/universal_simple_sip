"""Interoperabilidade sem UI (spec v2, §10.5).

    python -m softphone.tools.interop_cli --home DIR --account acc-id --call 600 --seconds 10 [--wav arquivo.wav]

Usa ``build_service`` (sem Tkinter), registra a conta, liga para o número (se pedido), espera e imprime
um relatório: estado de cada conta, chamadas, contadores RTP e backend de áudio. A conta e a senha vêm do
``--home`` informado (a senha, do cofre/keyring ou do arquivo de segredos desse home). Saída 0 (OK) ou 1 (falha).
"""

from __future__ import annotations

import argparse
import queue
import sys
import time
from pathlib import Path
from typing import Any

from softphone.core.events import CallStateChanged, RegistrationChanged
from softphone.domain.enums import CallState, RegState


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="interop_cli", description="Registra e liga sem UI; imprime um relatório.")
    p.add_argument("--home", type=Path, default=None, help="diretório de dados (padrão: SOFTPHONE_HOME ou ~/.config/softphone)")
    p.add_argument("--account", required=True, metavar="ACC_ID", help="id da conta já cadastrada no home")
    p.add_argument("--call", default=None, metavar="NUMERO", help="número a discar após registrar (omitido: só registra)")
    p.add_argument("--seconds", type=float, default=10.0, help="tempo de chamada conectada antes de desligar (padrão 10)")
    p.add_argument("--register-timeout", type=float, default=10.0, help="espera máxima pelo registro (padrão 10 s)")
    p.add_argument("--connect-timeout", type=float, default=30.0, help="espera máxima pelo atendimento (padrão 30 s)")
    p.add_argument("--wav", type=Path, default=None, help="usa este WAV como microfone (backend de arquivo; saída em HOME/interop_rx.wav)")
    p.add_argument("--sip-trace", action="store_true", help="ecoa o SIP trace em stderr")
    return p


def _drain(svc: Any, state: dict) -> None:
    while True:
        try:
            ev = svc.events.get_nowait()
        except queue.Empty:
            return
        if isinstance(ev, RegistrationChanged):
            state["reg"][ev.account_id] = ev
        elif isinstance(ev, CallStateChanged):
            state["calls"][ev.call_id] = ev


def _poll_rtp(svc: Any, state: dict) -> None:
    for s in list(svc.manager.sessions.values()):
        media = getattr(s, "media", None)
        if media is not None:
            try:
                state["rtp"][s.call_id] = media.stats()
            except Exception:
                pass


def _wait(svc: Any, state: dict, cond, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        _drain(svc, state)
        _poll_rtp(svc, state)
        if cond():
            return True
        time.sleep(0.05)
    _drain(svc, state)
    return cond()


def run(args: argparse.Namespace, *, service_kwargs: dict | None = None) -> int:
    from softphone.core.factory import build_service

    kwargs: dict[str, Any] = dict(service_kwargs or {})
    if args.wav is not None:
        from softphone.audio.wav_backend import WavFileBackend
        from softphone.config.paths import app_home

        kwargs["audio_backend"] = WavFileBackend(args.wav, app_home(args.home) / "interop_rx.wav", paced=True)
    try:
        svc = build_service(args.home, **kwargs)
    except Exception as exc:
        print(f"FALHOU: não foi possível iniciar o serviço: {type(exc).__name__}: {exc}")
        return 1
    state: dict = {"reg": {}, "calls": {}, "rtp": {}}
    problems: list[str] = []
    try:
        if args.sip_trace:
            svc.tracer.set_stderr(True)
            svc.set_sip_trace(True)
        acct = svc.get_account(args.account)
        if acct is None:
            print(f"FALHOU: conta {args.account!r} não existe no home informado.")
            return 1
        svc.start()
        svc.register(args.account)
        registered = _wait(svc, state, lambda: (e := state["reg"].get(args.account)) is not None and e.state in (RegState.REGISTERED, RegState.FAILED), args.register_timeout)
        reg = state["reg"].get(args.account)
        if not registered or reg is None or reg.state is not RegState.REGISTERED:
            problems.append(f"registro não concluído: {reg.state.value + ' ' + reg.reason if reg else 'sem resposta'}".strip())
        elif args.call:
            cid = svc.call(args.call, args.account)
            term = (CallState.ENDED,)
            ok = _wait(svc, state, lambda: (c := state["calls"].get(cid)) is not None and (c.state is CallState.CONNECTED or c.state in term), args.connect_timeout)
            c = state["calls"].get(cid)
            if not ok or c is None or c.state is not CallState.CONNECTED:
                problems.append(f"chamada não conectou: {c.state.value + ' ' + (c.reason or '') if c else 'sem eventos'}".strip())
                svc.hangup(cid)
            else:
                _wait(svc, state, lambda: state["calls"][cid].state in term, args.seconds)  # termina antes? (BYE remoto)
                if state["calls"][cid].state is CallState.CONNECTED:
                    svc.hangup(cid)
                if not _wait(svc, state, lambda: state["calls"][cid].state in term, 5.0):
                    problems.append("a chamada não encerrou em 5 s após o BYE")
        _poll_rtp(svc, state)
        statuses = svc.get_account_statuses()
        print("=== Relatório de interoperabilidade ===")
        print(f"Backend de áudio: {svc.get_active_audio_backend()}")
        for st in statuses:
            print(f"Conta {st.account_id}: {st.state.value} code={st.code} {st.reason}".rstrip())
        for cid, c in state["calls"].items():
            print(f"Chamada {cid}: {c.state.value} -> {c.remote_number} end={c.end_reason.value if c.end_reason else '-'} code={c.code} {c.reason}".rstrip())
            if cid in state["rtp"]:
                r = state["rtp"][cid]
                print(f"  RTP: tx={r['tx']} rx={r['rx']} perdidos={r['lost']} áudio_tx={r['audio_tx']}")
                if args.call and r["rx"] == 0 and state["calls"][cid].end_reason is not None:
                    problems.append("nenhum pacote RTP recebido")
        print("RESULTADO: " + ("FALHOU - " + "; ".join(problems) if problems else "OK"))
        return 1 if problems else 0
    finally:
        svc.stop()


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
