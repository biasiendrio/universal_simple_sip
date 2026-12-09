"""Copiar texto para a área de transferência (Tk)."""

from __future__ import annotations

import tkinter as tk

COPIED_NUMBER_MESSAGE = "Número copiado"


def copy_text(widget: tk.Misc, text: str) -> bool:
    """Põe ``text`` na área de transferência. ``update`` entrega o dado ao gerenciador de clipboard. ``False`` se falhar."""
    try:
        widget.clipboard_clear()
        widget.clipboard_append(text)
        widget.update()
    except tk.TclError:
        return False
    return True
