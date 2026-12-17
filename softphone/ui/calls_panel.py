"""CallsPanel / CallRow: uma linha por chamada não encerrada (a ativa primeiro).

Os botões de cada linha vêm de ``viewmodel.button_states``; a UI só chama a API.
"""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk
from typing import Callable

from softphone.ui import formatting, theme, viewmodel
from softphone.ui.transfer_dialog import TransferDialog
from softphone.ui.viewmodel import CallItem, CallsViewModel, ButtonSpec
from softphone.ui.widgets import ButtonRow, RoundButton

_BADGES = {"Active": "● ATIVA", "Wait": "RECEBENDO", "Held": "EM ESPERA"}


def _variant(item: CallItem) -> str:
    if item.is_active:
        return "Active"
    if item.state == viewmodel.CallState.INCOMING:
        return "Wait"
    if item.state == viewmodel.CallState.HELD:
        return "Held"
    return "Row"


def _button_style(spec: ButtonSpec) -> str:
    """Estilo semântico: verde atender, vermelho desligar/rejeitar, âmbar espera, azul retomar."""
    if spec.action in (viewmodel.ANSWER, viewmodel.ANSWER_HOLD):
        return "Success.TButton"
    if spec.action in (viewmodel.HANGUP, viewmodel.REJECT):
        return "Danger.TButton"
    if spec.action == viewmodel.HOLD:
        return "Warning.TButton"
    if spec.action == viewmodel.RESUME and spec.emphasized:
        return "Accent.TButton"
    return "TButton"


class CallRow(ttk.Frame):
    """Cartão de uma chamada: faixa colorida à esquerda, título, selo de estado, cronômetro e botões."""

    def __init__(self, master: tk.Misc, item: CallItem, actions: dict[str, Callable[[CallItem], None]]) -> None:
        super().__init__(master, style="RowCard.TFrame")
        self.call_id = item.call_id
        self._actions = actions
        self._item = item
        self._variant = ""
        self._buttons: dict[str, RoundButton] = {}
        self._signature: tuple = ()
        px = theme.px

        self.stripe = ttk.Frame(self, width=px(6), style="RowStripe.TFrame")
        self.stripe.grid(row=0, column=0, sticky="ns")
        self.body = ttk.Frame(self, padding=(px(14), px(10), px(14), px(12)), style="RowBody.TFrame")
        self.body.grid(row=0, column=1, sticky="nsew")
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)
        body = self.body
        self.title = ttk.Label(body, text="")
        self.title.grid(row=0, column=0, sticky="w")
        self.badge = ttk.Label(body, text="")
        self.badge.grid(row=0, column=1, sticky="w", padx=(px(10), 0))
        self.timer = ttk.Label(body, text="", width=8, anchor="e")
        self.timer.grid(row=0, column=2, sticky="e")
        self.detail = ttk.Label(body, text="")
        self.detail.grid(row=1, column=0, columnspan=3, sticky="w", pady=(px(2), 0))
        self.buttons = ButtonRow(body)  # quebra em 2 linhas quando não cabe (janela de 440 px)
        self.buttons.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(px(10), 0))
        body.columnconfigure(0, weight=1)
        self.update_item(item)

    def _restyle(self, variant: str) -> None:
        if variant == self._variant:
            return
        self._variant = variant
        self.configure(style=f"{variant}Card.TFrame")
        self.stripe.configure(style=f"{variant}Stripe.TFrame")
        self.body.configure(style=f"{variant}Body.TFrame")
        self.buttons.configure(style=f"{variant}Body.TFrame")
        self.title.configure(style=f"{variant}Title.TLabel")
        self.badge.configure(style=f"{variant}Badge.TLabel")
        self.timer.configure(style=f"{variant}Timer.TLabel")
        self.detail.configure(style=f"{variant}Muted.TLabel")
        for btn in self._buttons.values():  # as quinas do botão têm a cor do cartão (que muda com o estado)
            btn.restyle()

    def update_item(self, item: CallItem) -> None:
        self._item = item
        self._restyle(_variant(item))
        self.title.configure(text=item.title)
        self.badge.configure(text=_BADGES.get(self._variant, ""))
        if self._variant == "Row":
            self.badge.grid_remove()
        else:
            self.badge.grid()
        arrow = "Recebida" if item.direction.value == "IN" else "Realizada"
        account = f" · Conta: {item.account_label}" if item.account_label else ""
        extra = ""
        if item.muted:
            extra += " · Mudo"
        specs = viewmodel.button_states(item)
        hint = next((f" · {sp.hint}" for sp in specs if sp.hint), "")
        if item.transferring:
            extra += f" · {item.transfer_text}"
        self.detail.configure(text=f"{item.state_text}{extra} · {arrow}{account}{hint}")
        self.tick(time.time())
        self._rebuild_buttons(specs)

    def tick(self, now: float) -> None:
        item = self._item
        shown = item.state in (viewmodel.CallState.CONNECTED, viewmodel.CallState.HELD)
        self.timer.configure(text=formatting.elapsed_text(item.connected_at, now) if shown else "")

    def _rebuild_buttons(self, specs: list[ButtonSpec]) -> None:
        signature = tuple((s.action, s.label, s.enabled, s.emphasized) for s in specs)
        if signature == self._signature:
            return
        self._signature = signature
        for btn in self._buttons.values():
            btn.destroy()
        self._buttons = {}
        for spec in specs:
            btn = RoundButton(
                self.buttons,
                text=spec.label,
                style=_button_style(spec),
                size="compact",
                state="normal" if spec.enabled else "disabled",
                command=lambda a=spec.action: self._actions[a](self._item),
            )
            self.buttons.add(btn)
            self._buttons[spec.action] = btn

    @property
    def button_actions(self) -> list[tuple[str, bool]]:
        """(ação, habilitado) dos botões exibidos (para testes/smoke)."""
        return [(a, str(b.cget("state")) != "disabled") for a, b in self._buttons.items()]

    def invoke(self, action: str) -> None:
        self._buttons[action].invoke()


class CallsPanel(ttk.Frame):
    """Painel de chamadas. ``api`` é a ``SoftphoneAPI`` (só enfileira comandos)."""

    def __init__(self, master: tk.Misc, vm: CallsViewModel, api) -> None:
        super().__init__(master, padding=(theme.px(24), theme.px(14), theme.px(24), theme.px(0)))
        self._vm, self._api = vm, api
        self._rows: dict[str, CallRow] = {}
        self._banner_box = ttk.Frame(self, style="Banner.TFrame", padding=(theme.px(12), theme.px(9)))
        ttk.Label(self._banner_box, text="!", style="BannerIcon.TLabel").pack(side="left", padx=(0, theme.px(10)))
        self._banner = ttk.Label(self._banner_box, text="", style="Banner.TLabel", anchor="w")
        self._banner.pack(side="left", fill="x", expand=True)
        self._list = ttk.Frame(self)
        self._timer_job: str | None = None
        self._actions: dict[str, Callable[[CallItem], None]] = {
            viewmodel.ANSWER: lambda i: api.answer(i.call_id),
            viewmodel.ANSWER_HOLD: lambda i: api.answer(i.call_id),
            viewmodel.ANSWER_END: self._answer_and_end,
            viewmodel.REJECT: lambda i: api.reject(i.call_id),
            viewmodel.MUTE: lambda i: api.set_mute(i.call_id, not i.muted),
            viewmodel.HOLD: lambda i: api.set_hold(i.call_id, True),
            viewmodel.RESUME: lambda i: api.switch_to(i.call_id),
            viewmodel.HANGUP: lambda i: api.hangup(i.call_id),
            viewmodel.TRANSFER: self._open_transfer,
        }
        self._transfer_dialog: TransferDialog | None = None
        self._tick()

    def _open_transfer(self, item: CallItem) -> None:
        """Um diálogo de transferência por vez."""
        dlg = self._transfer_dialog
        if dlg is not None and dlg.winfo_exists():
            dlg.lift()
            dlg.focus_set()
            return
        self._transfer_dialog = TransferDialog(self.winfo_toplevel(), self._api, item)

    def _sync_transfer_dialog(self) -> None:
        dlg = self._transfer_dialog
        if dlg is None:
            return
        if not dlg.winfo_exists():
            self._transfer_dialog = None
        elif self._vm.get(dlg.call_id) is None:
            dlg.close_ended()
            self._transfer_dialog = None

    def _answer_and_end(self, item: CallItem) -> None:
        """Atender e encerrar a atual: ``hangup(atual)`` e depois ``answer(nova)`` (comandos ordenados)."""
        current = self._vm.active
        if current is not None:
            self._api.hangup(current.call_id)
        self._api.answer(item.call_id)

    def refresh(self) -> None:
        rows = self._vm.rows
        self._sync_transfer_dialog()
        wanted = [r.call_id for r in rows]
        for cid in list(self._rows):
            if cid not in wanted:
                self._rows.pop(cid).destroy()
        banner = self._vm.banner()
        if banner:
            self._banner.configure(text=banner)
        for item in rows:
            row = self._rows.get(item.call_id)
            if row is None:
                row = CallRow(self._list, item, self._actions)
                self._rows[item.call_id] = row
            else:
                row.update_item(item)
        # reordena (ativa primeiro) e reposiciona banner/lista
        for row in self._rows.values():
            row.pack_forget()
        for item in rows:
            self._rows[item.call_id].pack(fill="x", pady=theme.px(4))
        self._banner_box.pack_forget()
        self._list.pack_forget()
        if banner:
            self._banner_box.pack(fill="x", pady=(0, theme.px(8)))
        if rows:
            self._list.pack(fill="x")

    def rows(self) -> dict[str, CallRow]:
        return self._rows

    def _tick(self) -> None:
        now = time.time()
        for row in self._rows.values():
            row.tick(now)
        self._timer_job = self.after(1000, self._tick)

    def destroy(self) -> None:
        if self._transfer_dialog is not None and self._transfer_dialog.winfo_exists():
            self._transfer_dialog.close_ended()
        if self._timer_job is not None:
            try:
                self.after_cancel(self._timer_job)
            except tk.TclError:
                pass
            self._timer_job = None
        super().destroy()
