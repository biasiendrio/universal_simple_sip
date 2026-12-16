"""Barra de menu própria: ``RoundMenuButton`` (Arquivo, Contas, Ferramentas) à esquerda e a logo à direita.

A barra nativa do Tk não aceita imagem; esta é um ``ttk.Frame`` estilizado pelo tema, com ``RoundMenuButton`` (planos, arredondados). A logo é só decorativa
(sem clique); se o arquivo faltar, a barra segue sem ela.
"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk

from softphone import APP_NAME
from softphone.ui import theme, tooltip
from softphone.ui.widgets import RoundMenuButton

log = logging.getLogger(__name__)

LOGO_SIZES = (16, 24, 32, 48, 64, 128)
LOGO_TOOLTIP = APP_NAME


def pick_logo_size(target: int, available: tuple[int, ...] = LOGO_SIZES) -> int:
    """Menor ícone com pelo menos ``target`` px (ou o maior disponível)."""
    bigger = [n for n in available if n >= target]
    return min(bigger) if bigger else max(available)


def load_logo(master: tk.Misc, height: int | None = None) -> tk.PhotoImage | None:
    """Carrega a logo em ~``height`` px (padrão 28 px escalados pelo DPI). ``None`` se faltar ou falhar."""
    target = height if height is not None else theme.px(28)
    size = pick_logo_size(target)
    path = theme.ASSETS_DIR / f"icon-{size}.png"
    try:
        if not path.is_file():
            return None
        return tk.PhotoImage(master=master, file=str(path))
    except tk.TclError:
        log.debug("Não foi possível carregar a logo %s", path, exc_info=True)
        return None


class MenuBar(ttk.Frame):
    """Uso: ``bar.add_menu("Arquivo", 0)`` devolve um ``tk.Menu`` para preencher; ``bar.set_logo()`` põe a logo."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, style="MenuBar.TFrame", padding=(theme.px(6), theme.px(2)))
        self.buttons: list[RoundMenuButton] = []
        self.menus: list[tk.Menu] = []
        self.logo: ttk.Label | None = None
        self._logo_image: tk.PhotoImage | None = None  # referência: sem ela o Tk descarta a imagem

    def add_menu(self, label: str, underline: int = 0) -> tk.Menu:
        button = RoundMenuButton(self, text=label, underline=underline, post=self.post)
        button.pack(side="left", padx=(0, theme.px(2)))
        menu = tk.Menu(button, tearoff=False)
        button.configure(menu=menu)
        self.buttons.append(button)
        self.menus.append(menu)
        top = self.winfo_toplevel()
        key = label[underline].lower()
        top.bind(f"<Alt-{key}>", lambda _e, b=button: self.post(b), add="+")
        return menu

    def set_logo(self, image: tk.PhotoImage | None = None) -> ttk.Label | None:
        """Logo no canto direito (só decorativa). Falha em silêncio: sem imagem, não cria nada."""
        image = image if image is not None else load_logo(self)
        if image is None:
            return None
        self._logo_image = image
        self.logo = ttk.Label(self, image=image, style="MenuBar.TLabel")
        self.logo.pack(side="right", padx=(theme.px(8), theme.px(4)))
        tooltip.attach(self.logo, LOGO_TOOLTIP)
        return self.logo

    def post(self, button: RoundMenuButton | int = 0) -> None:
        """Abre o menu logo abaixo do botão (atalhos Alt+letra e F10)."""
        if isinstance(button, int):
            if not self.buttons:
                return
            button = self.buttons[button]
        menu = self.menus[self.buttons.index(button)]
        try:
            menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
        except tk.TclError:
            log.debug("Falha ao abrir o menu", exc_info=True)
        finally:
            menu.grab_release()
