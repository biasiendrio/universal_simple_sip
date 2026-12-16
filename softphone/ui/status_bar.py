"""Barra de status: um chip por conta (ponto colorido + rótulo + estado) e mensagens.

Clicar (ou Enter/Espaço) num chip de conta não registrada (ou em falha) pede o registro dela; no registro único
isso desregistra a anterior. Clicar na conta já registrada não faz nada.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from softphone.ui import theme, tooltip
from softphone.ui.viewmodel import AccountRow


# Forma do indicador por estado (a cor nunca é o único sinal; o texto do estado também aparece).
_SHAPES = {"green": "disc", "yellow": "ring", "red": "diamond", "gray": "dash"}


class _Chip(ttk.Frame):
    def __init__(self, master: tk.Misc, on_click: Callable[[AccountRow], None]) -> None:
        super().__init__(master, style="Chip.TFrame", padding=(theme.px(10), theme.px(4)))
        self._row: AccountRow | None = None
        self._on_click = on_click
        self._size = theme.px(12)
        self._dot = tk.Canvas(self, width=self._size, height=self._size, highlightthickness=0, bd=0, bg=theme.palette().surface)
        self._dot.pack(side="left", padx=(0, theme.px(7)))
        self._label = ttk.Label(self, text="", style="Chip.TLabel")
        self._label.pack(side="left")
        for w in (self, self._dot, self._label):
            w.bind("<Button-1>", self._clicked)
            w.bind("<Enter>", lambda _e: self._hover(True))
            w.bind("<Leave>", lambda _e: self._hover(False))
        # acessível pelo teclado: Tab chega ao chip; Enter/Espaço fazem o mesmo que o clique
        self.configure(takefocus=True)
        self.bind("<Return>", self._clicked)
        self.bind("<space>", self._clicked)
        tooltip.attach(self, lambda: self._row.chip_hint if self._row else "")
        self.bind("<FocusIn>", lambda _e: self._hover(True))
        self.bind("<FocusOut>", lambda _e: self._hover(False))
        self.bind("<<ThemeChanged>>", self.restyle, add="+")
        self._theme_gen = theme.generation()
        self.bind("<Map>", self._on_map, add="+")  # <<ThemeChanged>> é descartado se a janela estava oculta

    def restyle(self, _event: tk.Event | None = None) -> None:
        """Tema trocado ao vivo: refaz o fundo do ponto e redesenha o indicador com a paleta nova."""
        self._theme_gen = theme.generation()
        try:
            self._hover(False)
            if self._row is not None:
                self._draw(self._row.color_key)
        except tk.TclError:
            pass

    def _on_map(self, _event: tk.Event) -> None:
        if self._theme_gen != theme.generation():
            self.restyle()

    def _hover(self, on: bool) -> None:
        p = theme.palette()
        self.configure(style="ChipHover.TFrame" if on else "Chip.TFrame")
        self._label.configure(style="ChipHover.TLabel" if on else "Chip.TLabel")
        self._dot.configure(bg=theme.mix(p.surface, p.fg, 0.08) if on else p.surface)

    def _clicked(self, _event: tk.Event) -> None:
        if self._row is not None:
            self._on_click(self._row)

    def _draw(self, color_key: str) -> None:
        color, n = theme.chip_color(color_key), self._size
        c, m = self._dot, max(1, n // 6)
        c.delete("all")
        shape = _SHAPES.get(color_key, "dash")
        if shape == "disc":
            c.create_oval(m, m, n - m, n - m, fill=color, outline=color)
        elif shape == "ring":
            c.create_oval(m + 1, m + 1, n - m - 1, n - m - 1, fill="", outline=color, width=max(2, n // 5))
        elif shape == "diamond":
            h = n / 2
            c.create_polygon(h, m, n - m, h, h, n - m, m, h, fill=color, outline=color)
        else:
            c.create_line(m, n / 2, n - m, n / 2, fill=color, width=max(2, n // 5))

    def update_row(self, row: AccountRow) -> None:
        self._row = row
        self._draw(row.color_key)
        short = row.state_text.split(":")[0]
        self._label.configure(text=f"{row.label} · {short}")
        cursor = "hand2" if row.can_register else ""
        for w in (self, self._dot, self._label):
            w.configure(cursor=cursor)


class StatusBar(ttk.Frame):
    """``on_register(id)`` vem do app (``api.register``)."""

    def __init__(self, master: tk.Misc, *, on_register: Callable[[str], None]) -> None:
        super().__init__(master, style="Status.TFrame", padding=(theme.px(12), theme.px(8)))
        self._on_register = on_register
        self._chips: dict[str, _Chip] = {}
        self._chips_frame = ttk.Frame(self, style="Status.TFrame")
        self._chips_frame.pack(side="left")
        self._message = ttk.Label(self, text="", anchor="e", style="Status.TLabel")
        self._message.pack(side="right", fill="x", expand=True, padx=(theme.px(12), 0))
        self._message_job: str | None = None
        self.bind("<Destroy>", self._on_destroy)

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self and self._message_job is not None:
            try:
                self.after_cancel(self._message_job)
            except tk.TclError:
                pass
            self._message_job = None

    def set_rows(self, rows: list[AccountRow]) -> None:
        wanted = {r.account_id for r in rows}
        for aid in list(self._chips):
            if aid not in wanted:
                self._chips.pop(aid).destroy()
        for row in rows:
            chip = self._chips.get(row.account_id)
            if chip is None:
                chip = _Chip(self._chips_frame, self._chip_clicked)
                self._chips[row.account_id] = chip
            chip.update_row(row)
            chip.pack_forget()
        for row in rows:
            self._chips[row.account_id].pack(side="left", padx=(0, theme.px(8)))
        if not rows:
            self._message.configure(text="Nenhuma conta configurada (menu Contas)")

    def _chip_clicked(self, row: AccountRow) -> None:
        if row.can_register:  # a conta já registrada (ou registrando) não faz nada
            self._on_register(row.account_id)

    def show_message(self, text: str, seconds: float = 8.0) -> None:
        self._message.configure(text=text)
        if self._message_job is not None:
            self.after_cancel(self._message_job)
        self._message_job = self.after(int(seconds * 1000), lambda: self._message.configure(text=""))
