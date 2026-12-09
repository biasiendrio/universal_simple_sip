"""Discador: número, combo de conta, teclado 3x4 (DTMF na ativa conectada) e Ligar."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from softphone.ui import theme
from softphone.ui.viewmodel import AccountRow

AUTO_LABEL = "Automática (padrão)"
_KEYS = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#")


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
        super().__init__(master, padding=(px(16), px(18)))
        self._on_call, self._on_dtmf = on_call, on_dtmf
        self._account_ids: list[str | None] = [None]
        self.number = tk.StringVar()
        self.account = tk.StringVar(value=AUTO_LABEL)

        # bloco central de largura limitada (teclas grandes, campos alinhados à mesma grade de 3 colunas)
        pad = ttk.Frame(self)
        pad.pack(anchor="n")
        for col in range(3):
            pad.columnconfigure(col, weight=1, uniform="k", minsize=px(96))

        ttk.Label(pad, text="Número", style="Section.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        self.entry = ttk.Entry(pad, textvariable=self.number, font=theme.font("dial"), style="Number.TEntry", justify="center")
        self.entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(4), px(12)))
        self.backspace_button = ttk.Button(pad, text="Apagar", command=self._backspace)
        self.backspace_button.grid(row=1, column=2, sticky="nsew", padx=(px(8), 0), pady=(px(4), px(12)))
        ttk.Label(pad, text="Conta", style="Section.TLabel").grid(row=2, column=0, columnspan=3, sticky="w")
        self.combo = ttk.Combobox(pad, textvariable=self.account, state="readonly", values=[AUTO_LABEL])
        self.combo.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(px(4), px(16)))

        self.keys: dict[str, ttk.Button] = {}
        for i, key in enumerate(_KEYS):
            btn = ttk.Button(pad, text=key, width=4, style="Key.TButton", takefocus=False, command=lambda k=key: self._key(k))
            btn.grid(row=4 + i // 3, column=i % 3, padx=px(4), pady=px(4), sticky="nsew")
            self.keys[key] = btn
        self.call_button = ttk.Button(pad, text="Ligar", style="Big.TButton", command=self._call)
        self.call_button.grid(row=8, column=0, columnspan=3, sticky="ew", padx=px(4), pady=(px(14), 0))
        self.entry.bind("<Return>", lambda _e: self._call())
        self.entry.bind("<KP_Enter>", lambda _e: self._call())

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

    def set_number(self, number: str) -> None:
        self.number.set(number)

    def focus_number(self) -> None:
        self.entry.focus_set()
        self.entry.icursor("end")

    def _key(self, key: str) -> None:
        if self._on_dtmf(key):
            return
        self.entry.insert("end", key)
        self.entry.focus_set()

    def _backspace(self) -> None:
        self.number.set(self.number.get()[:-1])

    def _call(self) -> None:
        number = self.number.get().strip()
        if number:
            self._on_call(number, self.selected_account_id())
