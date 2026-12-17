"""Contatos: lista com busca, adicionar/editar/excluir, conta preferida e duplo clique para ligar."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from softphone.persistence.contacts_repo import Contact
from softphone.ui import theme
from softphone.ui.widgets import ButtonRow, RoundButton
from softphone.ui.clipboard import COPIED_NUMBER_MESSAGE, copy_text
from softphone.ui.viewmodel import AccountRow

NO_ACCOUNT = "(nenhuma)"


class ContactDialog(tk.Toplevel):
    """Cria/edita um contato. ``result`` fica com o ``Contact`` salvo (ou ``None``)."""

    def __init__(self, master: tk.Misc, api, accounts: list[AccountRow], contact: Contact | None = None) -> None:
        super().__init__(master)
        self.title("Contato" if contact else "Novo contato")
        self.transient(master.winfo_toplevel())
        self.resizable(False, False)
        self._api, self._contact = api, contact or Contact()
        self.result: Contact | None = None
        self._ids: list[str | None] = [None] + [r.account_id for r in accounts if r.account.enabled]
        names = [NO_ACCOUNT] + [r.label for r in accounts if r.account.enabled]

        px = theme.px
        body = ttk.Frame(self, padding=(px(24), px(20), px(24), px(20)))
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        self.name = tk.StringVar(value=self._contact.name)
        self.number = tk.StringVar(value=self._contact.number)
        self.note = tk.StringVar(value=self._contact.note)
        self.account = tk.StringVar()
        entries = []
        for r, (label, var) in enumerate((("Nome", self.name), ("Número", self.number), ("Observação", self.note))):
            ttk.Label(body, text=label).grid(row=r, column=0, sticky="w", pady=px(5), padx=(0, px(16)))
            e = ttk.Entry(body, textvariable=var, width=36)
            e.grid(row=r, column=1, sticky="ew", pady=px(5))
            entries.append(e)
        ttk.Label(body, text="Conta preferida").grid(row=3, column=0, sticky="w", pady=px(5), padx=(0, px(16)))
        combo = ttk.Combobox(body, textvariable=self.account, values=names, state="readonly")
        combo.grid(row=3, column=1, sticky="ew", pady=px(5))
        pref = self._contact.account_id
        combo.current(self._ids.index(pref) if pref in self._ids else 0)
        self.error = ttk.Label(body, text="", style="Error.TLabel", wraplength=px(360), justify="left")
        self.error.grid(row=4, column=0, columnspan=2, sticky="w", pady=(px(6), 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=5, column=0, columnspan=2, sticky="e", pady=(px(18), 0))
        RoundButton(buttons, text="Cancelar", command=self.destroy).pack(side="left", padx=(0, px(2)))
        RoundButton(buttons, text="Salvar", style="Accent.TButton", command=self._save).pack(side="left")
        self._combo = combo
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._save())
        theme.setup_dialog(self, master)
        entries[0].focus_set()
        self.grab_set()

    def _save(self) -> None:
        name, number = self.name.get().strip(), self.number.get().strip()
        if not name or not number:
            self.error.configure(text="Informe o nome e o número.")
            return
        c = Contact(
            id=self._contact.id, name=name, number=number, note=self.note.get().strip(),
            account_id=self._ids[max(0, self._combo.current())],
        )
        try:
            if c.id is None:
                c.id = self._api.contacts.add(c)
            else:
                self._api.contacts.update(c)
        except Exception as exc:  # número duplicado (UNIQUE) ou erro de banco
            self.error.configure(text=f"Não foi possível salvar (o número já existe?): {exc}")
            return
        self.result = c
        self.destroy()


class ContactsView(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        api,
        *,
        on_call: Callable[[str, str | None], None],
        get_accounts: Callable[[], list[AccountRow]],
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        px = theme.px
        super().__init__(master, padding=(px(16), px(14)))
        self._api, self._on_call, self._get_accounts = api, on_call, get_accounts
        self._on_status = on_status
        self._search = tk.StringVar()
        top = ttk.Frame(self)
        top.pack(fill="x")
        ttk.Label(top, text="Buscar", style="Section.TLabel").pack(side="left", padx=(0, px(10)))
        self.search_entry = ttk.Entry(top, textvariable=self._search)
        self.search_entry.pack(side="left", fill="x", expand=True)
        self._search.trace_add("write", lambda *_: self.refresh())

        table = ttk.Frame(self)
        table.pack(fill="both", expand=True, pady=(px(10), px(10)))
        cols = ("name", "number", "account", "note")
        self.tree = ttk.Treeview(table, columns=cols, show="headings", selectmode="browse", height=8)
        for col, text, width in (("name", "Nome", 160), ("number", "Número", 110), ("account", "Conta preferida", 130), ("note", "Observação", 160)):
            self.tree.heading(col, text=text, anchor="w")
            # largura inicial enxuta (as colunas esticam em janela larga): o Treeview pede a soma delas e não pode alargar a janela
            self.tree.column(col, width=px(width) * 3 // 5, anchor="w")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        theme.setup_tree(self.tree)

        bar = ButtonRow(self)  # quebra em 2 linhas quando não cabe (janela de 440 px)
        bar.pack(fill="x")
        bar.add(RoundButton(bar, text="Ligar", style="Success.TButton", command=self._call_selected))
        bar.add(RoundButton(bar, text="Novo", style="Accent.TButton", command=self._add))
        bar.add(RoundButton(bar, text="Editar", command=self._edit))
        self.copy_button = bar.add(RoundButton(bar, text="Copiar", command=self._copy_number, state="disabled", tooltip_text="Copiar número"))
        bar.add(RoundButton(bar, text="Excluir", style="DangerSoft.TButton", command=self._delete), "right")
        self.tree.bind("<Double-1>", lambda _e: self._call_selected())
        self.tree.bind("<Return>", lambda _e: self._call_selected())
        self.tree.bind("<Delete>", lambda _e: self._delete())
        self.tree.bind("<Control-c>", self._copy_key)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._sync_buttons())
        self.refresh()

    def _label_of(self, account_id: str | None) -> str:
        if not account_id:
            return ""
        for row in self._get_accounts():
            if row.account_id == account_id:
                return row.label
        return "(conta removida)"

    def refresh(self) -> None:
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for c in self._api.contacts.list(self._search.get().strip()):
            self.tree.insert("", "end", iid=str(c.id), values=(c.name, c.number, self._label_of(c.account_id), c.note))
        theme.stripe(self.tree)
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.copy_button.configure(state="normal" if self.tree.selection() else "disabled")

    def _copy_number(self) -> None:
        c = self._selected()
        if c is None or not c.number:
            return
        if copy_text(self, c.number) and self._on_status is not None:
            self._on_status(COPIED_NUMBER_MESSAGE)

    def _copy_key(self, _event: tk.Event) -> str:
        self._copy_number()
        return "break"

    def _selected(self) -> Contact | None:
        sel = self.tree.selection()
        return self._api.contacts.get(int(sel[0])) if sel else None

    def _call_selected(self) -> None:
        c = self._selected()
        if c is None:
            return
        ids = {r.account_id for r in self._get_accounts() if r.account.enabled}
        self._on_call(c.number, c.account_id if c.account_id in ids else None)

    def _add(self, number: str = "", name: str = "") -> None:
        dlg = ContactDialog(self, self._api, self._get_accounts(), Contact(name=name, number=number) if (number or name) else None)
        dlg.title("Novo contato")
        self.wait_window(dlg)
        self.refresh()

    def add_contact(self, number: str, name: str = "") -> None:
        """Abre o diálogo de novo contato já preenchido (usado pelo histórico)."""
        self._add(number=number, name=name)

    def _edit(self) -> None:
        c = self._selected()
        if c is None:
            return
        dlg = ContactDialog(self, self._api, self._get_accounts(), c)
        self.wait_window(dlg)
        self.refresh()

    def _delete(self) -> None:
        c = self._selected()
        if c is None:
            return
        if messagebox.askyesno("Excluir contato", f"Excluir {c.name} ({c.number})?", parent=self):
            self._api.contacts.delete(c.id)
            self.refresh()
