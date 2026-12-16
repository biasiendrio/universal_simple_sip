"""Lista de contas (Treeview) com adicionar, editar, remover, padrão e registro."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from softphone.core.api import AccountError
from softphone.ui import theme
from softphone.ui.widgets import RoundButton
from softphone.ui.account_dialog import AccountDialog
from softphone.ui.viewmodel import AccountsViewModel


class AccountsDialog(tk.Toplevel):
    """Atualizado pelo app via ``refresh()`` em ``RegistrationChanged``/``AccountsChanged``."""

    def __init__(self, master: tk.Misc, api, vm: AccountsViewModel) -> None:
        super().__init__(master)
        self._api, self._vm = api, vm
        self.title("Contas")
        theme.window_style(self, master, resizable=True)
        px = theme.px
        self.geometry(f"{px(860)}x{px(400)}")
        self.minsize(px(640), px(420))

        body = ttk.Frame(self, padding=(px(20), px(18)))
        body.pack(fill="both", expand=True)
        bar = ttk.Frame(body)
        bar.pack(side="right", fill="y", padx=(px(16), 0))
        for text, cmd, style in (
            ("Adicionar...", self._add, "Accent.TButton"), ("Editar...", self._edit, "TButton"),
            ("Remover", self._remove, "DangerSoft.TButton"), ("Definir como padrão", self._default, "TButton"),
            ("Registrar", self._do_register, "TButton"), ("Cancelar registro", self._do_unregister, "TButton"),
        ):
            RoundButton(bar, text=text, style=style, command=cmd).pack(fill="x")
        RoundButton(bar, text="Fechar", command=self.destroy).pack(fill="x", side="bottom")
        table = ttk.Frame(body)
        table.pack(side="left", fill="both", expand=True)
        table.lower()  # a lista vem primeiro na ordem do Tab
        cols = ("label", "endpoint", "state", "default")
        self.tree = ttk.Treeview(table, columns=cols, show="headings", selectmode="browse", height=8)
        for col, text, width in (("label", "Conta", 140), ("endpoint", "Usuário@Servidor", 200), ("state", "Estado", 160), ("default", "Padrão", 70)):
            self.tree.heading(col, text=text, anchor="w")
            self.tree.column(col, width=px(width), anchor="w")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        theme.setup_tree(self.tree)
        self.tree.bind("<Double-1>", lambda _e: self._edit())
        self.tree.bind("<Return>", lambda _e: self._edit())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.refresh()
        theme.setup_dialog(self, master)

    def refresh(self) -> None:
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for row in self._vm.rows:
            self.tree.insert(
                "", "end", iid=row.account_id,
                values=(row.label, row.endpoint, row.state_text, "Sim" if row.is_default else ""),
            )
        theme.stripe(self.tree)
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])

    def _selected(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _add(self) -> None:
        self.wait_window(AccountDialog(self, self._api))

    def _edit(self) -> None:
        aid = self._selected()
        if aid:
            self.wait_window(AccountDialog(self, self._api, aid))

    def _remove(self) -> None:
        aid = self._selected()
        row = self._vm.get(aid) if aid else None
        if row is None:
            return
        if not messagebox.askyesno("Remover conta", f"Remover a conta {row.label}?\nO histórico é mantido.", parent=self):
            return
        try:
            self._api.remove_account(aid)
        except AccountError as exc:
            messagebox.showerror("Remover conta", str(exc), parent=self)

    def _default(self) -> None:
        aid = self._selected()
        if aid:
            try:
                self._api.set_default_account(aid)
            except AccountError as exc:
                messagebox.showerror("Conta padrão", str(exc), parent=self)

    def _do_register(self) -> None:
        aid = self._selected()
        if aid:
            self._api.register(aid)

    def _do_unregister(self) -> None:
        aid = self._selected()
        if aid:
            self._api.unregister(aid)
