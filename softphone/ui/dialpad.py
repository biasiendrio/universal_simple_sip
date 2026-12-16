"""Discador: campo do número, conta, teclado 3x4 (DTMF na ativa conectada) e Ligar.

Teclas, campo e botão Ligar são ``Canvas`` (``widgets.py``); a conta continua um ``ttk.Combobox``.
As regras do campo ficam em ``viewmodel.DialpadModel``.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from softphone.ui import theme
from softphone.ui.viewmodel import AccountRow, DialpadModel
from softphone.ui.widgets import CallButton, KeyButton, NumberField

AUTO_LABEL = "Automática (padrão)"
_KEYS = DialpadModel.KEYS
_MAX_WIDTH = 392  # largura máxima do bloco (px de design); em janela larga ele fica centralizado
_KEY_H_MAX, _KEY_H_MIN = 62, 44


class DialpadView(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        on_call: Callable[[str, str | None], None],
        on_dtmf: Callable[[str], bool],
    ) -> None:
        """``on_dtmf(digit)`` devolve ``True`` se enviou DTMF (ativa conectada); senão digita no campo."""
        px = theme.px
        super().__init__(master, padding=(0, px(18), 0, px(16)))
        self._on_call, self._on_dtmf = on_call, on_dtmf
        self._account_ids: list[str | None] = [None]
        self.number = tk.StringVar()
        self.account = tk.StringVar(value=AUTO_LABEL)
        gap = px(16)

        self._pad = ttk.Frame(self)
        self._pad.pack(fill="x", padx=px(24))
        pad = self._pad
        for col in range(3):
            pad.columnconfigure(col, weight=1, uniform="k")

        self.field = NumberField(pad, variable=self.number, on_backspace=self._backspace)
        self.field.grid(row=0, column=0, columnspan=3, sticky="ew")
        self.entry = self.field.entry
        self.backspace_button = self.field.backspace_button

        account_row = ttk.Frame(pad)
        account_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(gap, gap))
        ttk.Label(account_row, text="Conta", style="Section.TLabel").pack(side="left", padx=(px(4), px(10)))
        self.combo = ttk.Combobox(account_row, textvariable=self.account, state="readonly", values=[AUTO_LABEL])
        self.combo.pack(side="left", fill="x", expand=True)
        self._account_row = account_row

        self.keys: dict[str, KeyButton] = {}
        key_gap = px(10)
        for i, key in enumerate(_KEYS):
            btn = KeyButton(pad, text=key, command=lambda k=key: self._key(k))
            btn.grid(row=2 + i // 3, column=i % 3, padx=key_gap // 2, pady=key_gap // 2, sticky="nsew")
            btn.bind("<Key>", lambda e, k=key: self._key_typed(e), add="+")
            self.keys[key] = btn
        self.call_button = CallButton(pad, command=self._call)
        self.call_button.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(gap - key_gap // 2, 0))
        self.call_button.bind("<Key>", self._key_typed, add="+")

        self.entry.bind("<Return>", lambda _e: self._call())
        self.entry.bind("<KP_Enter>", lambda _e: self._call())
        self.number.trace_add("write", lambda *_a: self._sync_call_button())
        self._sync_call_button()
        self.bind("<Configure>", lambda _e: self.relayout())

    # ---- layout
    def relayout(self) -> None:
        """Centraliza o bloco em janelas largas e encolhe as teclas em janelas baixas (nunca abaixo do mínimo).

        Público: o app chama depois de trocar tema/fontes ao vivo (as alturas pedidas mudam)."""
        px = theme.px
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:  # ainda não mapeado
            return
        side = max(px(24), (width - px(_MAX_WIDTH)) // 2)
        if str(self._pad.pack_info().get("padx")) != str(side):
            self._pad.pack_configure(padx=side)
        gap, key_gap = px(16), px(10)
        fixed = (
            self.field.winfo_reqheight() + self._account_row.winfo_reqheight() + 2 * gap
            + (gap - key_gap // 2) + self.call_button.winfo_reqheight() + 4 * key_gap + px(18) + px(16)
        )
        key_h = (height - fixed) // 4
        key_h = max(px(_KEY_H_MIN), min(px(_KEY_H_MAX), key_h))
        for btn in self.keys.values():
            btn.set_height(key_h)

    def _sync_call_button(self) -> None:
        self.call_button.configure_state("normal" if DialpadModel.can_call(self.number.get()) else "disabled")

    # ---- contas
    def set_accounts(self, rows: list[AccountRow]) -> None:
        """Atualiza o combo com as contas habilitadas, preservando a escolha."""
        current = self.selected_account_id()
        enabled = [r for r in rows if r.account.enabled]
        self._account_ids = [None] + [r.account_id for r in enabled]
        self.combo.configure(values=[AUTO_LABEL] + [r.label for r in enabled])
        self.select_account(current)

    def selected_account_id(self) -> str | None:
        idx = self.combo.current()
        if 0 <= idx < len(self._account_ids):
            return self._account_ids[idx]
        return None

    def select_account(self, account_id: str | None) -> None:
        values = list(self.combo.cget("values"))
        idx = self._account_ids.index(account_id) if account_id in self._account_ids else 0
        self.combo.current(idx)
        if not values:
            self.account.set(AUTO_LABEL)

    # ---- número
    def set_number(self, number: str) -> None:
        self.number.set(DialpadModel.clamp(number))

    def focus_number(self) -> None:
        self.field.focus_number()

    def _key(self, key: str) -> None:
        if self._on_dtmf(key):
            return
        self.number.set(DialpadModel.press(self.number.get(), key))
        self.field.focus_number()

    def _key_typed(self, event: tk.Event) -> None:
        """Digitar 0-9 * # com uma tecla ou o Ligar em foco funciona como tocar a tecla."""
        if event.char and event.char in _KEYS:
            self._key(event.char)

    def _backspace(self) -> None:
        self.number.set(DialpadModel.backspace(self.number.get()))
        self.field.focus_number()

    def _call(self) -> None:
        number = self.number.get().strip()
        if DialpadModel.can_call(number):
            self._on_call(number, self.selected_account_id())
