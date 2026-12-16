"""Widgets desenhados em ``Canvas`` para o discador: teclas, botão Ligar, abas em pílula e campo do número.

Regras de todos eles:

* cores só de ``theme.palette()``, medidas só de ``theme.px()`` e fontes de ``theme.font()``; nada literal aqui;
* são redesenhados ao mudar o tamanho, o tema (``<<ThemeChanged>>`` / ``restyle()``) e o DPI (as medidas são lidas
  a cada desenho);
* estados normal, hover, pressed, foco e desabilitado; o estado nunca é só cor (o rótulo ``text`` permanece, o foco
  tem anel e o botão ``Ligar`` desabilitado mantém o texto);
* funcionam por teclado (Tab, Espaço, Enter, setas nas abas);
* o Canvas não aparece para leitores de tela: ``text`` guarda o rótulo e cada botão pode ter uma dica (``tooltip``).

Só Tk; nenhuma lógica de tela aqui (isso fica em ``viewmodel.py``).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from typing import Callable, Sequence

from softphone.ui import theme, tooltip

_PAINT = "paint"


# ---------------------------------------------------------------- desenho
def _fill_round_rect(c: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, color: str, tags: Sequence[str]) -> None:
    """Retângulo arredondado preenchido, sem ``smooth`` (arcos + retângulos: bordas nítidas em Tk 8.6 e 9)."""
    r = max(0.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    if r < 1:
        c.create_rectangle(x1, y1, x2, y2, fill=color, outline=color, tags=tags)
        return
    d = 2 * r
    opts = {"fill": color, "outline": color, "tags": tuple(tags)}
    c.create_rectangle(x1 + r, y1, x2 - r, y2, **opts)
    c.create_rectangle(x1, y1 + r, x2, y2 - r, **opts)
    for ax, ay, start in ((x1, y1, 90), (x2 - d, y1, 0), (x2 - d, y2 - d, 270), (x1, y2 - d, 180)):
        c.create_arc(ax, ay, ax + d, ay + d, start=start, extent=90, style="pieslice", **opts)


def round_rect(
    c: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, *,
    fill: str, outline: str | None = None, width: float = 1, tags: Sequence[str] = (_PAINT,),
) -> None:
    """Retângulo arredondado com preenchimento e borda de ``width`` px (a borda fica por dentro do retângulo)."""
    x2, y2 = x2 - 1, y2 - 1  # coordenadas inclusivas
    if outline and width > 0:
        _fill_round_rect(c, x1, y1, x2, y2, r, outline, tags)
        _fill_round_rect(c, x1 + width, y1 + width, x2 - width, y2 - width, max(0.0, r - width), fill, tags)
    else:
        _fill_round_rect(c, x1, y1, x2, y2, r, fill, tags)


def _text_width(widget: tk.Misc, text: str, font_name: str) -> float:
    try:
        return float(tkfont.nametofont(font_name, root=widget).measure(text))
    except tk.TclError:
        return float(theme.px(8 * len(text)))


# ---------------------------------------------------------------- base
class _CanvasBase(tk.Canvas):
    """Estado comum (hover, foco, desabilitado), redesenho e troca de tema."""

    BG_ROLE = "bg"  # campo da paleta sobre o qual o widget fica (cor de fundo do Canvas)

    def __init__(self, master: tk.Misc, *, width: int, height: int, text: str = "", tooltip_text: str | None = None) -> None:
        p = theme.palette()
        super().__init__(
            master, width=width, height=height, highlightthickness=0, bd=0, takefocus=1,
            background=getattr(p, self.BG_ROLE),
        )
        self.text = text
        self._hover = False
        self._focus = False
        self._disabled = False
        self._redraw_job: str | None = None
        self.bind("<Configure>", lambda _e: self.redraw(), add="+")
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<FocusIn>", self._on_focus_in, add="+")
        self.bind("<FocusOut>", self._on_focus_out, add="+")
        self.bind("<<ThemeChanged>>", lambda _e: self._themed(), add="+")
        self.bind("<Map>", self._on_map, add="+")  # o Tk descarta <<ThemeChanged>> em widgets não mapeados
        self._theme_gen = theme.generation()
        if tooltip_text:
            tooltip.attach(self, tooltip_text)

    # ---- estado
    @property
    def disabled(self) -> bool:
        return self._disabled

    @property
    def focused(self) -> bool:
        return self._focus

    @property
    def visual_state(self) -> str:
        """``disabled``, ``pressed``, ``hover`` ou ``normal`` (o foco é separado: ``focused``)."""
        if self._disabled:
            return "disabled"
        if getattr(self, "_pressed", False):
            return "pressed"
        return "hover" if self._hover else "normal"

    def configure_state(self, state: str) -> None:
        """``"normal"`` ou ``"disabled"``."""
        disabled = state == "disabled"
        if disabled == self._disabled:
            return
        self._disabled = disabled
        self.configure(takefocus=0 if disabled else 1)
        if disabled:
            self._hover = False
            self._pressed = False
        self.redraw()

    def _on_enter(self, _e: tk.Event) -> None:
        self._hover = True
        self.redraw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hover = False
        self.redraw()

    def _on_focus_in(self, _e: tk.Event) -> None:
        self._focus = True
        self.redraw()

    def _on_focus_out(self, _e: tk.Event) -> None:
        self._focus = False
        self.redraw()

    # ---- desenho
    def _themed(self) -> None:
        self.restyle()

    def _on_map(self, _e: tk.Event) -> None:
        if self._theme_gen != theme.generation():
            self.restyle()

    def restyle(self) -> None:
        """Relê tema e DPI: fundo, tamanho pedido e desenho."""
        self._theme_gen = theme.generation()
        self.configure(background=getattr(theme.palette(), self.BG_ROLE))
        self._apply_size()
        self.redraw()

    def _apply_size(self) -> None:
        """Subclasses atualizam o tamanho pedido (``px``) aqui."""

    def redraw(self) -> None:
        try:
            self.delete(_PAINT)
            if self.winfo_width() > 1 and self.winfo_height() > 1:
                self._paint(self.winfo_width(), self.winfo_height())
        except tk.TclError:
            pass

    def _paint(self, w: int, h: int) -> None:
        raise NotImplementedError


class CanvasButton(_CanvasBase):
    """Botão com ``command``: clique (soltar dentro), Espaço e Enter. ``invoke()`` aciona por código."""

    def __init__(
        self, master: tk.Misc, *, text: str, command: Callable[[], None] | None = None, width: int, height: int,
        tooltip_text: str | None = None,
    ) -> None:
        super().__init__(master, width=width, height=height, text=text, tooltip_text=tooltip_text)
        self.command = command
        self._pressed = False
        self.bind("<ButtonPress-1>", self._on_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")
        for seq in ("<space>", "<Return>", "<KP_Enter>"):
            self.bind(seq, self._on_key, add="+")

    def invoke(self) -> None:
        if not self._disabled and self.command is not None:
            self.command()

    def _on_press(self, _e: tk.Event) -> None:
        if self._disabled:
            return
        self._pressed = True
        self.redraw()

    def _on_release(self, e: tk.Event) -> None:
        was = self._pressed
        self._pressed = False
        self.redraw()
        if was and 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.invoke()

    def _on_key(self, _e: tk.Event) -> str:
        self.invoke()
        return "break"


# ---------------------------------------------------------------- teclas
class KeyButton(CanvasButton):
    """Tecla do discador: arredondada, dígito grande no centro."""

    BG_ROLE = "bg"

    def __init__(self, master: tk.Misc, *, text: str, command: Callable[[], None] | None = None, tooltip_text: str | None = None) -> None:
        super().__init__(master, text=text, command=command, width=theme.px(80), height=theme.px(62), tooltip_text=tooltip_text)
        self._height_px: int | None = None

    def set_height(self, device_px: int) -> None:
        """Altura em pixels de tela (o discador encolhe as teclas quando a janela é baixa)."""
        if device_px != self._height_px:
            self._height_px = device_px
            self.configure(height=device_px)

    def _apply_size(self) -> None:
        self.configure(width=theme.px(80), height=self._height_px or theme.px(62))

    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        state = self.visual_state
        fill = {"disabled": p.disabled_bg, "pressed": p.key_pressed, "hover": p.key_hover}.get(state, p.key_bg)
        if self._focus:
            outline, bw = p.accent_line, theme.px(2)
        else:
            outline, bw = p.key_border, 1
        round_rect(self, 0, 0, w, h, theme.px(16), fill=fill, outline=outline, width=bw)
        self.create_text(w / 2, h / 2, text=self.text, font=theme.font("key"),
                         fill=p.muted if self._disabled else p.digit_fg, anchor="center", tags=(_PAINT,))


class CallButton(CanvasButton):
    """Botão Ligar: pílula de destaque (só texto). Desabilitado mantém o texto, com fundo neutro."""

    def __init__(self, master: tk.Misc, *, text: str = "Ligar", command: Callable[[], None] | None = None) -> None:
        super().__init__(master, text=text, command=command, width=theme.px(200), height=theme.px(64) + 2 * self._margin())

    @staticmethod
    def _margin() -> int:
        return theme.px(4)  # espaço do anel de foco (2 px de anel + 2 px de recuo)

    def _apply_size(self) -> None:
        self.configure(height=theme.px(64) + 2 * self._margin())

    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        m = self._margin()
        ring = theme.px(2)
        if self._focus and not self._disabled:
            round_rect(self, 0, 0, w, h, h / 2, fill=p.accent_line_soft)
            round_rect(self, ring, ring, w - ring, h - ring, (h - 2 * ring) / 2, fill=p.bg)
        state = self.visual_state
        if state == "disabled":
            fill, fg, outline = p.disabled_bg, p.muted, p.border
        else:
            fill = {"pressed": theme.shade(p.accent, 0.16), "hover": theme.shade(p.accent, 0.08)}.get(state, p.accent)
            fg, outline = p.on_accent, None
        round_rect(self, m, m, w - m, h - m, (h - 2 * m) / 2, fill=fill, outline=outline, width=1)
        self.create_text(w / 2, h / 2, text=self.text, font=theme.font("title"), fill=fg, anchor="center", tags=(_PAINT,))


class BackspaceButton(CanvasButton):
    """Apagar: ícone de backspace (rótulo acessível ``Apagar`` em ``text`` e na dica)."""

    BG_ROLE = "field_bg"

    def __init__(self, master: tk.Misc, *, command: Callable[[], None] | None = None) -> None:
        size = theme.px(48)
        super().__init__(master, text="Apagar", command=command, width=size, height=size, tooltip_text="Apagar")

    def _apply_size(self) -> None:
        self.configure(width=theme.px(48), height=theme.px(48))

    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        state = self.visual_state
        fill = {"pressed": p.key_pressed, "hover": p.key_hover}.get(state, p.field_bg)
        round_rect(self, 0, 0, w, h, theme.px(10), fill=fill,
                   outline=p.accent_line if self._focus else None, width=theme.px(2))
        color = p.border if self._disabled else (p.fg if state != "normal" else p.muted)
        k = w / 48
        pts = [(11, 24), (19, 15), (37, 15), (37, 33), (19, 33)]
        flat = [v * k for xy in pts for v in xy]
        self.create_polygon(*flat, outline=color, fill="", width=max(2, round(1.6 * k)), joinstyle="round", tags=(_PAINT,))
        lw = max(2, round(1.6 * k))
        self.create_line(24 * k, 20 * k, 31 * k, 28 * k, fill=color, width=lw, capstyle="round", tags=(_PAINT,))
        self.create_line(31 * k, 20 * k, 24 * k, 28 * k, fill=color, width=lw, capstyle="round", tags=(_PAINT,))


# ---------------------------------------------------------------- abas em pílula
class PillTabs(_CanvasBase):
    """Abas segmentadas. ``select(i)`` só muda o desenho; ``on_select(i)`` é chamado por ação do usuário
    (clique, setas, Home/End, Enter/Espaço)."""

    def __init__(self, master: tk.Misc, *, on_select: Callable[[int], None] | None = None) -> None:
        super().__init__(master, width=theme.px(200), height=theme.px(44))
        self.on_select = on_select
        self._labels: list[str] = []
        self._index = 0
        self._hover_index = -1
        self.bind("<Motion>", self._on_motion, add="+")
        self.bind("<ButtonRelease-1>", self._on_click, add="+")
        self.bind("<Left>", lambda _e: self._step(-1), add="+")
        self.bind("<Right>", lambda _e: self._step(1), add="+")
        self.bind("<Home>", lambda _e: self._choose(0), add="+")
        self.bind("<End>", lambda _e: self._choose(len(self._labels) - 1), add="+")
        for seq in ("<Return>", "<space>", "<KP_Enter>"):
            self.bind(seq, lambda _e: self._choose(self._index), add="+")

    @property
    def text(self) -> str:  # type: ignore[override]
        """Rótulo legível: abas e a selecionada."""
        if not self._labels:
            return ""
        return ", ".join(self._labels) + f" (selecionada: {self._labels[self._index]})"

    @text.setter
    def text(self, _value: str) -> None:  # a base atribui ``text``; aqui ele é derivado
        pass

    @property
    def labels(self) -> list[str]:
        return list(self._labels)

    @property
    def index(self) -> int:
        return self._index

    def set_tabs(self, labels: Sequence[str]) -> None:
        self._labels = list(labels)
        self._index = min(self._index, max(0, len(self._labels) - 1))
        self.redraw()

    def select(self, index: int) -> None:
        """Marca a aba (sem chamar ``on_select``)."""
        if 0 <= index < len(self._labels) and index != self._index:
            self._index = index
            self.redraw()

    def _apply_size(self) -> None:
        self.configure(height=theme.px(44))

    def _choose(self, index: int) -> str:
        if self._labels:
            index = max(0, min(index, len(self._labels) - 1))
            self.select(index)
            if self.on_select is not None:
                self.on_select(index)
        return "break"

    def _step(self, delta: int) -> str:
        return self._choose(self._index + delta)

    def _tab_at(self, x: int, y: int) -> int:
        n, w = len(self._labels), self.winfo_width()
        pad = theme.px(4)
        if n == 0 or not (pad <= x < w - pad) or not (0 <= y < self.winfo_height()):
            return -1
        return min(n - 1, int((x - pad) * n / max(1, w - 2 * pad)))

    def _on_motion(self, e: tk.Event) -> None:
        i = self._tab_at(e.x, e.y)
        if i != self._hover_index:
            self._hover_index = i
            self.redraw()

    def _on_leave(self, e: tk.Event) -> None:
        self._hover_index = -1
        super()._on_leave(e)

    def _on_click(self, e: tk.Event) -> None:
        i = self._tab_at(e.x, e.y)
        if i >= 0:
            self._choose(i)

    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        n = len(self._labels)
        if self._focus:
            outline, bw = p.accent_line, theme.px(2)
        else:
            outline, bw = p.key_border, 1
        round_rect(self, 0, 0, w, h, theme.px(12), fill=p.tab_track, outline=outline, width=bw)
        if n == 0:
            return
        pad = theme.px(4)
        tab_w = (w - 2 * pad) / n
        for i, label in enumerate(self._labels):
            x1, x2 = pad + i * tab_w, pad + (i + 1) * tab_w
            y1, y2 = (h - theme.px(36)) / 2, (h + theme.px(36)) / 2
            if i == self._index:
                round_rect(self, x1, y1, x2, y2, theme.px(9), fill=p.tab_active, outline=p.key_border, width=1)
                color, fnt = p.accent_text, theme.font("bold")
            else:
                if i == self._hover_index:
                    round_rect(self, x1, y1, x2, y2, theme.px(9), fill=theme.mix(p.tab_track, p.fg, 0.07))
                color, fnt = (p.fg if i == self._hover_index else p.muted), theme.font("base")
            self.create_text((x1 + x2) / 2, h / 2, text=label, font=fnt, fill=color, anchor="center", tags=(_PAINT,))


# ---------------------------------------------------------------- campo do número
class NumberField(_CanvasBase):
    """Moldura arredondada com um ``tk.Entry`` centralizado e o botão Apagar (ícone) dentro.

    ``number`` é a ``StringVar`` do texto; ``max_len`` limita o tamanho. Enquanto vazio mostra ``placeholder``."""

    def __init__(
        self, master: tk.Misc, *, variable: tk.StringVar, placeholder: str = "Digite o número", max_len: int = 20,
        on_backspace: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master, width=theme.px(300), height=theme.px(72), text=placeholder)
        p = theme.palette()
        self.number = variable
        self.placeholder = placeholder
        self.max_len = max_len
        self.entry = tk.Entry(
            self, textvariable=variable, font=theme.font("dial"), justify="center", bd=0, relief="flat",
            highlightthickness=0, background=p.field_bg, foreground=p.digit_fg, insertbackground=p.digit_fg,
            selectbackground=p.select_bg, selectforeground=p.fg,
        )
        self.backspace_button = BackspaceButton(self, command=on_backspace)
        self._entry_win = self.create_window(0, 0, window=self.entry, anchor="center")
        self._bs_win = self.create_window(0, 0, window=self.backspace_button, anchor="e")
        self.entry.bind("<FocusIn>", self._on_focus_in, add="+")
        self.entry.bind("<FocusOut>", self._on_focus_out, add="+")
        self._trace = variable.trace_add("write", self._on_change)
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.bind("<ButtonRelease-1>", lambda _e: self.focus_number(), add="+")
        self.backspace_button.configure_state("disabled" if not variable.get() else "normal")
        self.configure(takefocus=0)  # o foco é do Entry

    @property
    def focused(self) -> bool:  # foco do campo = foco do Entry
        return self._focus

    def focus_number(self) -> None:
        self.entry.focus_set()
        self.entry.icursor("end")

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is self:
            try:
                self.number.trace_remove("write", self._trace)
            except (tk.TclError, ValueError):
                pass

    def _on_change(self, *_a: object) -> None:
        try:
            value = self.number.get()
            if len(value) > self.max_len:
                self.number.set(value[: self.max_len])
                return
            self.backspace_button.configure_state("normal" if value else "disabled")
            self.redraw()
        except tk.TclError:
            pass

    def restyle(self) -> None:
        p = theme.palette()
        self.entry.configure(
            font=theme.font("dial"), background=p.field_bg, foreground=p.digit_fg, insertbackground=p.digit_fg,
            selectbackground=p.select_bg, selectforeground=p.fg,
        )
        self.backspace_button.restyle()
        super().restyle()

    def _apply_size(self) -> None:
        self.configure(height=theme.px(72))

    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        if self._focus:
            outline, bw = p.accent_line_soft, theme.px(2)
        else:
            outline, bw = p.border, 1
        round_rect(self, 0, 0, w, h, theme.px(14), fill=p.field_bg, outline=outline, width=bw)
        side = theme.px(12) + theme.px(48) + theme.px(8)  # simétrico: o texto fica centralizado no campo
        self.coords(self._bs_win, w - theme.px(12), h / 2)
        empty = not self.number.get()
        cx, cy = w / 2, h / 2
        if empty:
            tw = _text_width(self, self.placeholder, theme.font("base"))
            self.create_text(cx, cy, text=self.placeholder, font=theme.font("base"), fill=p.muted, anchor="center", tags=(_PAINT,))
            # Entry mínimo logo à esquerda do texto: o cursor aparece sem cobrir o placeholder
            self.itemconfigure(self._entry_win, anchor="e", width=theme.px(8), height=theme.px(40))
            self.coords(self._entry_win, cx - tw / 2 - theme.px(2), cy)
        else:
            self.itemconfigure(self._entry_win, anchor="center", width=max(theme.px(40), w - 2 * side), height=theme.px(44))
            self.coords(self._entry_win, cx, cy)
        self.tag_raise(self._entry_win)
        self.tag_raise(self._bs_win)
