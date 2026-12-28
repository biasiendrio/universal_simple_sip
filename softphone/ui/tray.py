"""Ícone na bandeja do sistema: estado, texto da dica e interface (sem Tk e sem ctypes neste módulo).

Só o Windows tem implementação real (``tray_win32.WinTray``); nos demais sistemas ``create_tray()`` devolve ``NullTray``
(``start`` falha e o app mantém o comportamento de sempre: X encerra). O estado de registro vai sempre em texto na dica.
"""

from __future__ import annotations

import enum
import sys
from typing import Any, Callable, Sequence

from softphone import APP_NAME
from softphone.domain.enums import RegState

TOOLTIP_MAX = 127  # NOTIFYICONDATAW.szTip tem 128 WCHAR, contando o terminador


class TrayState(enum.Enum):
    NONE = "none"  # nenhuma conta habilitada
    REGISTERING = "registering"
    REGISTERED = "registered"  # todas as habilitadas registradas
    PARTIAL = "partial"  # só algumas registradas
    UNREGISTERED = "unregistered"


def _enabled(rows: Sequence[Any]) -> list[Any]:
    return [r for r in rows if r.account.enabled]


def summarize(rows: Sequence[Any]) -> TrayState:
    """Resume as linhas de ``AccountRow`` (só contas habilitadas contam)."""
    enabled = _enabled(rows)
    if not enabled:
        return TrayState.NONE
    ok = sum(1 for r in enabled if r.state == RegState.REGISTERED)
    if ok == len(enabled):
        return TrayState.REGISTERED
    if ok:
        return TrayState.PARTIAL
    if any(r.state == RegState.REGISTERING for r in enabled):
        return TrayState.REGISTERING
    return TrayState.UNREGISTERED


def tooltip_text(state: TrayState, rows: Sequence[Any] = (), incoming: int = 0, in_call: int = 0) -> str:
    """Dica do ícone (<= 127 caracteres): nome do app e estado de registro; chamadas ao final."""
    enabled = _enabled(rows)
    if state is TrayState.NONE:
        body = "Nenhuma conta ativa"
    elif state is TrayState.REGISTERING:
        body = "Registrando..."
    elif state is TrayState.REGISTERED:
        body = f"Registrada ({enabled[0].endpoint})" if len(enabled) == 1 else f"{len(enabled)} contas registradas"
    elif state is TrayState.PARTIAL:
        ok = sum(1 for r in enabled if r.state == RegState.REGISTERED)
        body = f"{ok} de {len(enabled)} contas registradas"
    else:
        failed = any(r.state == RegState.FAILED for r in enabled)
        body = "Falha no registro" if failed else "Não registrada"
    text = f"{APP_NAME} - {body}"
    if incoming > 0:
        text += " - chamada recebida"
    elif in_call > 0:
        text += " - em chamada"
    if len(text) > TOOLTIP_MAX:
        text = text[: TOOLTIP_MAX - 3] + "..."
    return text


class TrayIcon:
    """Interface do ícone. ``active`` só é verdadeiro depois de um ``start`` bem-sucedido e antes do ``stop``."""

    active: bool = False

    def start(
        self,
        root: Any,
        *,
        on_show: Callable[[], None],
        on_quit: Callable[[], None],
        tooltip: str,
        icon_state: TrayState = TrayState.NONE,
    ) -> bool:
        raise NotImplementedError

    def set_status(self, tooltip: str, state: TrayState = TrayState.NONE) -> None:
        raise NotImplementedError

    def balloon(self, title: str, text: str) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError


class NullTray(TrayIcon):
    """Sem bandeja (Linux, macOS ou falha no Windows): tudo é no-op e ``start`` devolve ``False``."""

    active = False

    def start(self, root, *, on_show, on_quit, tooltip, icon_state=TrayState.NONE) -> bool:
        return False

    def set_status(self, tooltip: str, state: TrayState = TrayState.NONE) -> None:
        pass

    def balloon(self, title: str, text: str) -> None:
        pass

    def stop(self) -> None:
        pass


def create_tray() -> TrayIcon:
    """``WinTray`` no Windows; ``NullTray`` nos demais. Nada de ctypes é importado fora do Windows."""
    if sys.platform == "win32":
        try:
            from softphone.ui.tray_win32 import WinTray

            return WinTray()
        except Exception:  # bandeja é opcional: sem ela o app segue como antes
            return NullTray()
    return NullTray()
