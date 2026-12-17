"""Histórico: lista com filtro por conta; duplo clique liga pela mesma conta da entrada; Ctrl+C copia o número."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk
from typing import Callable

from softphone.persistence.history_repo import HistoryEntry
from softphone.ui import formatting, theme
from softphone.ui.widgets import ButtonRow, RoundButton
from softphone.ui.clipboard import COPIED_NUMBER_MESSAGE, copy_text
from softphone.ui.viewmodel import AccountRow

ALL_ACCOUNTS = "Todas as contas"
OLD_ACCOUNT = "(conta anterior)"


class HistoryView(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        api,
        *,
        on_call: Callable[[str, str | None], None],
        on_add_contact: Callable[[str, str], None],
        get_accounts: Callable[[], list[AccountRow]],
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        px = theme.px
        super().__init__(master, padding=(px(16), px(14)))
        self._api, self._on_call, self._on_add_contact = api, on_call, on_add_contact
        self._get_accounts = get_accounts
        self._on_status = on_status
        self._entries: dict[str, HistoryEntry] = {}
        self._filter_ids: list[str | None] = [None]
        self._filter = tk.StringVar(value=ALL_ACCOUNTS)

        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text="Conta", style="Section.TLabel").pack(side="left", padx=(0, px(10)))
        self._combo = ttk.Combobox(top, textvariable=self._filter, state="readonly", values=[ALL_ACCOUNTS], width=28)
        self._combo.pack(side="left")
        self._combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh())

        table = ttk.Frame(self)
        table.pack(fill="both", expand=True, pady=(px(10), px(10)))
        cols = ("dir", "who", "account", "date", "dur", "result")
        self.tree = ttk.Treeview(table, columns=cols, show="headings", selectmode="browse", height=8)
        for col, text, width in (
            ("dir", "Tipo", 62), ("who", "Nome / número", 76), ("account", "Conta", 48),
            ("date", "Data", 74), ("dur", "Tempo", 38), ("result", "Resultado", 84),
        ):
            self.tree.heading(col, text=text, anchor="w")
            # larguras para a janela de 440 px (soma 382; a janela não pode alargar); "who" e "result" esticam em janela larga
            self.tree.column(col, width=px(width), minwidth=px(36), anchor="w", stretch=col in ("who", "result"))
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        theme.setup_tree(self.tree)  # inclui a tag "missed" (texto vermelho; o tipo também diz "Perdida")

        bar = ButtonRow(self)  # textos curtos para caber em 1 linha na janela de 440 px; se não couber, quebra
        bar.pack(fill="x")
        bar.add(RoundButton(bar, text="Ligar", style="Success.TButton", command=self._call_selected))
        bar.add(RoundButton(bar, text="Novo contato", command=self._add_contact, tooltip_text="Adicionar contato com este número"))
        self.copy_button = bar.add(RoundButton(bar, text="Copiar", command=self._copy_number, state="disabled", tooltip_text="Copiar número"))
        bar.add(RoundButton(bar, text="Apagar", style="DangerSoft.TButton", command=self._delete), "right")

        self._menu = tk.Menu(self, tearoff=False)
        self._menu.add_command(label="Ligar", command=self._call_selected)
        self._menu.add_command(label="Copiar número", command=self._copy_number, accelerator="Ctrl+C")
        self._menu.add_command(label="Adicionar contato...", command=self._add_contact)
        self._menu.add_separator()
        self._menu.add_command(label="Apagar", command=self._delete)
        self.tree.bind("<Double-1>", lambda _e: self._call_selected())
        self.tree.bind("<Return>", lambda _e: self._call_selected())
        self.tree.bind("<Delete>", lambda _e: self._delete())
        if sys.platform == "darwin":  # botão direito = Button-2 (ou Ctrl+clique); o menu nativo do Aqua abre no press
            for seq in ("<Button-2>", "<Control-Button-1>"):
                self.tree.bind(seq, self._popup)
        else:
            self.tree.bind("<Button-3>", self._select_under_pointer)
            self.tree.bind("<ButtonRelease-3>", self._popup)  # ao soltar: abrir no press fazia o release acionar "Ligar"
        self.tree.bind("<Control-c>", self._copy_key)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._sync_buttons())
        self.refresh_accounts()

    def refresh_accounts(self) -> None:
        rows = self._get_accounts()
        current = self._filter_ids[max(0, self._combo.current())] if self._combo.current() >= 0 else None
        self._filter_ids = [None] + [r.account_id for r in rows]
        self._combo.configure(values=[ALL_ACCOUNTS] + [r.label for r in rows])
        self._combo.current(self._filter_ids.index(current) if current in self._filter_ids else 0)
        self.refresh()

    def refresh(self) -> None:
        idx = self._combo.current()
        account_id = self._filter_ids[idx] if 0 <= idx < len(self._filter_ids) else None
        self.tree.delete(*self.tree.get_children())
        self._entries.clear()
        for e in self._api.history.list(limit=200, account_id=account_id):
            iid = str(e.id)
            self._entries[iid] = e
            self.tree.insert(
                "", "end", iid=iid, tags=("missed",) if e.direction == "missed" else (),
                values=(
                    formatting.history_direction_text(e.direction),
                    formatting.display_name(e.remote_name, e.remote_number),
                    e.account_label or OLD_ACCOUNT,
                    formatting.format_started_at(e.started_at, short=True),
                    formatting.format_duration(e.duration_s),
                    formatting.history_result_text(e.direction, e.end_reason, e.code),
                ),
            )
        theme.stripe(self.tree)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.copy_button.configure(state="normal" if self.tree.selection() else "disabled")

    def _selected(self) -> HistoryEntry | None:
        sel = self.tree.selection()
        return self._entries.get(sel[0]) if sel else None

    def _call_selected(self) -> None:
        e = self._selected()
        if e is None:
            return
        # mesma conta da entrada; "Automática" se a conta foi removida/desabilitada
        usable = {r.account_id for r in self._get_accounts() if r.account.enabled}
        self._on_call(e.remote_number, e.account_id if e.account_id in usable else None)

    def _copy_number(self) -> None:
        """Copia o número da linha selecionada (como está na entrada, sem formatação) e avisa na barra de status."""
        e = self._selected()
        if e is None or not e.remote_number:
            return
        if copy_text(self, e.remote_number) and self._on_status is not None:
            self._on_status(COPIED_NUMBER_MESSAGE)

    def _copy_key(self, _event: tk.Event) -> str:
        self._copy_number()
        return "break"

    def _add_contact(self) -> None:
        e = self._selected()
        if e is not None:
            self._on_add_contact(e.remote_number, e.remote_name)

    def _delete(self) -> None:
        e = self._selected()
        if e is not None and e.id is not None:
            self._api.history.delete(e.id)
            self.refresh()

    def _select_under_pointer(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)

    def _popup(self, event: tk.Event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        self.tree.selection_set(row)
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()
