"""Dica flutuante mínima (``Tooltip.attach``): aparece após um instante sobre o widget e some ao sair/clicar."""

from __future__ import annotations

import tkinter as tk
from typing import Callable

from softphone.ui import theme

DELAY_MS = 500


class Tooltip:
    def __init__(self, widget: tk.Misc, text: str | Callable[[], str]) -> None:
        self.widget, self._text = widget, text
        self._job: str | None = None
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    @property
    def text(self) -> str:
        return self._text() if callable(self._text) else self._text

    def _schedule(self, _event: object = None) -> None:
        self._cancel()
        try:
            self._job = self.widget.after(DELAY_MS, self._show)
        except tk.TclError:
            self._job = None

    def _cancel(self) -> None:
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _show(self) -> None:
        self._job = None
        text = self.text
        if not text or self._tip is not None:
            return
        try:
            p = theme.palette()
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            tip.configure(bg=p.border)
            tk.Label(
                tip, text=text, bg=p.surface, fg=p.fg, font=theme.font("small"),
                padx=theme.px(8), pady=theme.px(3), bd=0,
            ).pack(padx=1, pady=1)
            x = self.widget.winfo_rootx() + theme.px(8)
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + theme.px(6)
            tip.wm_geometry(f"+{x}+{y}")
            self._tip = tip
        except tk.TclError:
            self._tip = None

    def _hide(self, _event: object = None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


def attach(widget: tk.Misc, text: str | Callable[[], str]) -> Tooltip:
    return Tooltip(widget, text)
