"""Diálogo de transferência cega: pede o destino e chama ``api.transfer``."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from softphone.ui import theme
from softphone.ui.viewmodel import CallItem, TransferModel
from softphone.ui.widgets import RoundButton


class TransferDialog(tk.Toplevel):
    """Transferência cega da chamada ``call_id``. Fecha sozinho se a chamada terminar (``close_ended``)."""

    def __init__(self, master: tk.Misc, api, item: CallItem) -> None:
        super().__init__(master)
        self.title("Transferir chamada")
        self.transient(master.winfo_toplevel())
        self.resizable(False, False)
        self._api = api
        self.call_id = item.call_id
        self.submitted = False
        px = theme.px
        body = ttk.Frame(self, padding=(px(24), px(20), px(24), px(20)))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        ttk.Label(body, text=f"Transferir {item.title} para:").grid(row=0, column=0, sticky="w")
        self.target = tk.StringVar()
        self.entry = ttk.Entry(body, textvariable=self.target, width=36)
        self.entry.grid(row=1, column=0, sticky="ew", pady=(px(8), 0))
        ttk.Label(
            body, text="Número, ramal ou endereço SIP. A transferência é cega: o destino não é consultado antes.",
            style="Muted.TLabel", wraplength=px(360), justify="left",
        ).grid(row=2, column=0, sticky="w", pady=(px(6), 0))
        self.error = ttk.Label(body, text="", style="Error.TLabel", wraplength=px(360), justify="left")
        self.error.grid(row=3, column=0, sticky="w", pady=(px(6), 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=4, column=0, sticky="e", pady=(px(18), 0))
        RoundButton(buttons, text="Cancelar", command=self.destroy).pack(side="left", padx=(0, px(2)))
        self.ok_button = RoundButton(buttons, text="Transferir", style="Accent.TButton", command=self.submit)
        self.ok_button.pack(side="left")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self.submit())
        theme.setup_dialog(self, master)
        self.entry.focus_set()
        self.grab_set()

    def submit(self) -> None:
        text = self.target.get().strip()
        err = TransferModel.validate(text)
        if err:
            self.error.configure(text=err)
            return
        self.submitted = True
        self._api.transfer(self.call_id, text)
        self.destroy()

    def close_ended(self) -> None:
        """A chamada acabou: fecha o diálogo sem enviar nada."""
        try:
            self.destroy()
        except tk.TclError:
            pass
