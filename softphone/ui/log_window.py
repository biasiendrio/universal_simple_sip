"""Janela do SIP trace: buffer mascarado, linhas ao vivo (``LogLine``), ativar, salvar e abrir pasta."""

from __future__ import annotations

import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from softphone.core.events import LogLine
from softphone.ui import theme
from softphone.ui.widgets import RoundButton

MAX_LINES = 2000


class LogWindow(tk.Toplevel):
    def __init__(self, master: tk.Misc, api) -> None:
        super().__init__(master)
        self._api = api
        self.title("Log SIP")
        self.geometry(f"{theme.px(900)}x{theme.px(520)}")
        self.trace_on = tk.BooleanVar(value=api.get_app_settings().sip_trace)

        px = theme.px
        self.configure(background=theme.palette().bg)
        top = ttk.Frame(self, padding=(px(16), px(12), px(16), px(10)))
        top.pack(fill="x")
        ttk.Checkbutton(top, text="Ativar trace", variable=self.trace_on, command=self._toggle).pack(side="left")
        RoundButton(top, text="Salvar como...", size="compact", command=self._save).pack(side="right")
        RoundButton(top, text="Abrir pasta de logs", size="compact", command=self._open_folder).pack(side="right", padx=px(2))
        RoundButton(top, text="Limpar tela", size="compact", command=self.clear).pack(side="right")

        frame = ttk.Frame(self)
        frame.pack(fill="both", expand=True, padx=px(16), pady=(0, px(16)))
        self.text = tk.Text(frame, wrap="none", state="disabled", height=20)
        theme.style_text(self.text)
        ys = ttk.Scrollbar(frame, orient="vertical", command=self.text.yview)
        xs = ttk.Scrollbar(frame, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side="right", fill="y")
        xs.pack(side="bottom", fill="x")
        self.text.pack(side="left", fill="both", expand=True)
        for line in api.get_sip_trace_buffer()[-MAX_LINES:]:
            self._append(line)
        self.bind("<Escape>", lambda _e: self.destroy())
        theme.setup_dialog(self, master)

    def handle_event(self, event: object) -> None:
        if isinstance(event, LogLine):
            self._append(event.text)

    def _append(self, line: str) -> None:
        self.text.configure(state="normal")
        self.text.insert("end", line.rstrip("\n") + "\n")
        count = int(self.text.index("end-1c").split(".")[0])
        if count > MAX_LINES:
            self.text.delete("1.0", f"{count - MAX_LINES + 1}.0")
        self.text.configure(state="disabled")
        self.text.see("end")

    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    def _toggle(self) -> None:
        self._api.set_sip_trace(bool(self.trace_on.get()))

    def _save(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self, title="Salvar log SIP", defaultextension=".log",
            filetypes=[("Log", "*.log"), ("Texto", "*.txt"), ("Todos", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(self._api.get_sip_trace_buffer()) + "\n")
        except OSError as exc:
            messagebox.showerror("Salvar log SIP", f"Não foi possível salvar: {exc}", parent=self)

    def _open_folder(self) -> None:
        folder = self._api.get_sip_trace_path().parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["xdg-open", str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError) as exc:
            messagebox.showinfo("Pasta de logs", f"{folder}\n\n(não foi possível abrir: {exc})", parent=self)
