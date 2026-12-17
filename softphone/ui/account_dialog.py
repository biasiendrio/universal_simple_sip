"""Edição de uma conta SIP, com o aviso de senha em texto claro (spec §3.5 / §9)."""

from __future__ import annotations

import dataclasses
import tkinter as tk
from tkinter import ttk

from softphone.config.models import Account, account_warnings, validate_account
from softphone.core.api import AccountError
from softphone.ui import formatting, theme
from softphone.ui.widgets import RoundButton


class AccountDialog(tk.Toplevel):
    """Modal. ``saved_id`` recebe o id devolvido por ``api.set_account`` (ou ``None``)."""

    def __init__(self, master: tk.Misc, api, account_id: str | None = None) -> None:
        super().__init__(master)
        self._api = api
        self._existing: Account | None = api.get_account(account_id) if account_id else None
        self._has_password = False
        if self._existing is not None:
            self._has_password = any(s.account_id == account_id and s.has_password for s in api.get_account_statuses())
        self.saved_id: str | None = None
        self.title("Editar conta" if self._existing else "Nova conta")
        self.transient(master.winfo_toplevel())
        self.resizable(False, False)

        a = self._existing or Account()
        px = theme.px
        body = ttk.Frame(self, padding=(px(24), px(20), px(24), px(20)))
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        self.vars: dict[str, tk.Variable] = {
            "label": tk.StringVar(value=a.label),
            "display_name": tk.StringVar(value=a.display_name),
            "username": tk.StringVar(value=a.username),
            "password": tk.StringVar(),
            "domain": tk.StringVar(value=a.domain),
            "server": tk.StringVar(value=a.server),
            "ws_url": tk.StringVar(value=a.ws_url),
            "port": tk.StringVar(value=str(a.port)),
            "auth_user": tk.StringVar(value=a.auth_user or ""),
            "register_expires": tk.StringVar(value=str(a.register_expires)),
            "local_port": tk.StringVar(value=str(a.local_port)),
            "keepalive_s": tk.StringVar(value=str(a.keepalive_s)),
            "enabled": tk.BooleanVar(value=a.enabled),
            "clear_password": tk.BooleanVar(value=False),
        }
        sections = (
            ("Identificação", (
                ("Nome da conta", "label", "padrão: usuário@domínio"),
                ("Nome de exibição", "display_name", ""),
            )),
            ("Acesso", (
                ("Usuário", "username", ""),
                ("Senha", "password", "(mantida)" if self._has_password else ""),
                ("Domínio", "domain", ""),
                ("Servidor", "server", "vazio = usar o domínio"),
                ("WebSocket (WebRTC)", "ws_url", "opcional: wss://servidor:porta/ws"),
                ("Porta", "port", ""),
                ("Usuário de autenticação", "auth_user", "vazio = igual ao usuário"),
            )),
            ("Avançado", (
                ("Expiração do registro (s)", "register_expires", "30 a 3600"),
                ("Porta local", "local_port", "0 = automática"),
                ("Keep-alive (s)", "keepalive_s", "0 = desligado"),
            )),
        )
        self.entries: dict[str, ttk.Entry] = {}
        row = 0
        for n, (heading, fields) in enumerate(sections):
            ttk.Label(body, text=heading.upper(), style="Section.TLabel").grid(
                row=row, column=0, columnspan=3, sticky="w", pady=(0 if n == 0 else px(14), px(2))
            )
            row += 1
            for text, key, hint in fields:
                ttk.Label(body, text=text).grid(row=row, column=0, sticky="w", pady=px(4), padx=(0, px(16)))
                entry = ttk.Entry(body, textvariable=self.vars[key], width=30, show="*" if key == "password" else "")
                entry.grid(row=row, column=1, sticky="ew", pady=px(4))
                self.entries[key] = entry
                if hint:
                    ttk.Label(body, text=hint, style="Small.TLabel").grid(row=row, column=2, sticky="w", padx=(px(12), 0))
                row += 1
        self.ws_warning = ttk.Label(body, text="", style="Error.TLabel", wraplength=px(520), justify="left")
        self.ws_warning.grid(row=row, column=1, columnspan=2, sticky="w")
        row += 1
        ttk.Label(
            body,
            text=("Com WebSocket preenchido, o registro tenta primeiro por ele e, se falhar, usa o SIP pelo domínio. "
                  "Só a sinalização usa WebSocket; o áudio segue RTP com G.711 (sem DTLS-SRTP)."),
            style="Small.TLabel", wraplength=px(520), justify="left",
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(px(4), 0))
        row += 1
        self.vars["ws_url"].trace_add("write", lambda *_a: self._update_ws_warning())
        self._update_ws_warning()
        ttk.Checkbutton(body, text="Conta habilitada", variable=self.vars["enabled"]).grid(row=row, column=1, sticky="w", pady=(px(10), 0))
        row += 1
        if self._has_password:
            ttk.Checkbutton(body, text="Remover a senha salva", variable=self.vars["clear_password"]).grid(row=row, column=1, sticky="w")
            row += 1

        # aviso de senha em texto claro (destacado: moldura âmbar, ícone e título, não só cor)
        info = api.get_secret_storage_info()
        first, second = formatting.secret_warning(info.kind, info.location)
        box = tk.Frame(body, highlightthickness=1)
        box.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(px(16), px(4)))
        self._warn_box = box
        self._warn_title = tk.Label(box, text="Atenção: segurança da senha", anchor="w")
        self._warn_title.pack(fill="x", padx=px(12), pady=(px(8), 0))
        self.warning_label = tk.Label(box, text=f"{first}\n{second}", justify="left", anchor="w", wraplength=px(520))
        self.warning_label.pack(fill="x", padx=px(12), pady=(px(2), px(8)))
        self._restyle_warning()
        box.bind("<<ThemeChanged>>", lambda _e: self._restyle_warning(), add="+")
        row += 1

        self.error = ttk.Label(body, text="", style="Error.TLabel", wraplength=px(520), justify="left")
        self.error.grid(row=row, column=0, columnspan=3, sticky="w", pady=(px(4), 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=row + 1, column=0, columnspan=3, sticky="e", pady=(px(16), 0))
        RoundButton(buttons, text="Cancelar", command=self.destroy).pack(side="left", padx=(0, px(2)))
        RoundButton(buttons, text="Salvar", style="Accent.TButton", command=self._save).pack(side="left")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._save())
        theme.setup_dialog(self, master)
        self.entries["label"].focus_set()
        self.grab_set()

    def _restyle_warning(self) -> None:
        """Cores e fontes do aviso âmbar a partir da paleta atual (também ao trocar o tema ao vivo)."""
        try:
            pal = theme.palette()
            bg = theme.mix(pal.surface, pal.warning, 0.28)
            self._warn_box.configure(bg=bg, highlightbackground=pal.warning)
            self._warn_title.configure(bg=bg, fg=pal.fg, font=theme.font("bold"))
            self.warning_label.configure(bg=bg, fg=pal.fg, font=theme.font("base"))
        except tk.TclError:
            pass

    def _update_ws_warning(self) -> None:
        probe = Account(ws_url=str(self.vars["ws_url"].get()).strip())
        self.ws_warning.configure(text="Atenção: " + " ".join(account_warnings(probe)) if account_warnings(probe) else "")

    # ---- leitura/validação ----
    def _int(self, key: str, name: str, errors: list[str]) -> int:
        raw = str(self.vars[key].get()).strip()
        try:
            return int(raw)
        except ValueError:
            errors.append(f"{name}: informe um número inteiro.")
            return -1

    def build_account(self) -> tuple[Account, list[str]]:
        errors: list[str] = []
        v = self.vars
        a = dataclasses.replace(self._existing) if self._existing else Account()
        a.label = str(v["label"].get()).strip()
        a.display_name = str(v["display_name"].get()).strip()
        a.username = str(v["username"].get()).strip()
        a.domain = str(v["domain"].get()).strip()
        a.server = str(v["server"].get()).strip()
        a.ws_url = str(v["ws_url"].get()).strip()
        a.auth_user = str(v["auth_user"].get()).strip() or None
        a.enabled = bool(v["enabled"].get())
        a.port = self._int("port", "Porta", errors)
        a.register_expires = self._int("register_expires", "Expiração do registro", errors)
        a.local_port = self._int("local_port", "Porta local", errors)
        a.keepalive_s = self._int("keepalive_s", "Keep-alive", errors)
        if not a.label and a.username:
            a.label = formatting.account_endpoint(a.username, a.domain, a.server)
        password = str(v["password"].get())
        if v["clear_password"].get():
            a.password = ""
        else:
            a.password = password if password else None  # None mantém a senha atual
        if not errors:
            others = [o for o in self._api.list_accounts() if not (a.id and o.id == a.id)]
            errors = validate_account(a, others)
        return a, errors

    def _save(self) -> None:
        account, errors = self.build_account()
        if errors:
            self.error.configure(text="\n".join(errors))
            return
        try:
            self.saved_id = self._api.set_account(account)
        except AccountError as exc:
            self.error.configure(text=str(exc))
            return
        self.destroy()
