"""Widgets desenhados em ``Canvas`` para o discador: teclas, botão Ligar, abas em pílula, campo do número e
controles de volume (``VolumeSlider``) e mudo (``MuteToggle``).

Regras de todos eles:

* cores só de ``theme.palette()``, medidas só de ``theme.px()`` e fontes de ``theme.font()``; nada literal aqui;
* são redesenhados ao mudar o tamanho, o tema (``<<ThemeChanged>>`` / ``restyle()``) e o DPI (as medidas são lidas
  a cada desenho);
* estados normal, hover, pressed, foco e desabilitado; o estado nunca é só cor (o rótulo ``text`` permanece, o foco
  tem anel e o botão ``Ligar`` desabilitado mantém o texto);
* funcionam por teclado (Tab, Espaço, Enter, setas nas abas);
* ``RoundButton`` / ``RoundMenuButton`` / ``ButtonRow`` substituem ``ttk.Button`` e ``ttk.Menubutton`` no app inteiro;
* o Canvas não aparece para leitores de tela: ``text`` guarda o rótulo e cada botão pode ter uma dica (``tooltip``).

Só Tk; nenhuma lógica de tela aqui (isso fica em ``viewmodel.py``).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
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


# ---------------------------------------------------------------- botões arredondados (todo o app)
def _resolve_bg(widget: tk.Misc) -> str:
    """Cor de fundo do pai (sobe pelos ``master``): é a cor das quinas do botão arredondado."""
    w = widget.master
    while w is not None:
        try:
            if isinstance(w, ttk.Widget):
                style = str(w.cget("style")) or w.winfo_class()
                color = str(ttk.Style(w).lookup(style, "background"))
                if color:
                    return color
            else:
                return str(w.cget("background"))
        except tk.TclError:
            pass
        w = w.master
    return theme.palette().bg


class RoundButton(CanvasButton):
    """Botão arredondado que emula a API de ``ttk.Button`` (``configure``, ``cget``, ``state``, ``instate``, ``invoke``).

    ``style`` aceita os nomes de estilo ttk (``"Accent.TButton"``, ``"Success.TButton"``...) ou ``variant=`` direto
    (``neutral``, ``accent``, ``success``, ``danger``, ``warning``, ``danger_soft``, ``menu``, ``chip``, ``icon``).
    ``size``: ``md`` (44 px), ``compact`` (36 px) ou ``menu`` (30 px). A largura acompanha o texto medido e o canvas
    inclui a folga do anel de foco. Desabilitado: sai da ordem do Tab, mantém o texto e usa fundo neutro."""

    def __init__(
        self, master: tk.Misc, text: str = "", command: Callable[[], object] | None = None, style: str = "TButton",
        state: str = "normal", size: str | None = None, tooltip_text: str | None = None, takefocus: bool | None = None,
        variant: str | None = None, underline: int = -1,
    ) -> None:
        super().__init__(master, text=text, command=command, width=1, height=1, tooltip_text=tooltip_text)  # type: ignore[arg-type]
        self._style = style
        self._variant = variant or theme.STYLE_VARIANTS.get(style, "neutral")
        self._size = size or ("menu" if self._variant == "menu" else "md")
        self._underline = underline
        self._takefocus_opt = takefocus
        self._size_listeners: list[Callable[[], None]] = []
        self._inside = False
        self._apply_size()
        self.configure(background=_resolve_bg(self))
        self.bind("<B1-Motion>", self._on_drag, add="+")
        if state == "disabled":
            self.configure_state("disabled")
        else:
            self._sync_takefocus()

    # ---- API emulada de ttk.Button
    @property
    def variant(self) -> str:
        return self._variant

    @property
    def size_name(self) -> str:
        return self._size

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        if cnf:
            kw = {**cnf, **kw}
        own = {}
        for key in ("text", "state", "style", "command", "underline", "variant", "size"):
            if key in kw:
                own[key] = kw.pop(key)
        result = super().configure(**kw) if (kw or not own) else None
        if "style" in own:
            self._style = str(own["style"])
            self._variant = theme.STYLE_VARIANTS.get(self._style, "neutral")
        if "variant" in own:
            self._variant = str(own["variant"])
        if "size" in own:
            self._size = str(own["size"])
        if "text" in own:
            self.text = str(own["text"])
        if "command" in own:
            self.command = own["command"]
        if "underline" in own:
            self._underline = int(own["underline"])
        if "state" in own:
            self.configure_state(str(own["state"]))
        if own.keys() & {"style", "variant", "size", "text", "underline"}:
            self._apply_size()
            self.redraw()
        return result

    config = configure

    def cget(self, key: str):  # type: ignore[override]
        if key == "text":
            return self.text
        if key == "state":
            return "disabled" if self._disabled else "normal"
        if key == "style":
            return self._style
        if key == "command":
            return self.command
        if key == "underline":
            return self._underline
        return super().cget(key)

    def __getitem__(self, key: str):
        return self.cget(key)

    def __setitem__(self, key: str, value: object) -> None:
        self.configure(**{key: value})

    def state(self, statespec: Sequence[str] | str | None = None):
        """Sem argumento devolve os estados atuais (``disabled``, ``active``, ``pressed``, ``focus``); com lista, aplica
        ``disabled``/``!disabled`` e devolve o estado anterior de quem mudou."""
        if statespec is None:
            states = []
            if self._disabled:
                states.append("disabled")
            if self._hover and not self._disabled:
                states.append("active")
            if self.visual_state == "pressed":
                states.append("pressed")
            if self._focus:
                states.append("focus")
            return tuple(states)
        specs = [statespec] if isinstance(statespec, str) else list(statespec)
        changed = []
        for spec in specs:
            if spec in ("disabled", "!disabled"):
                want = spec == "disabled"
                if want != self._disabled:
                    changed.append("!disabled" if want else "disabled")
                    self.configure_state("disabled" if want else "normal")
        return tuple(changed)

    def instate(self, statespec: Sequence[str] | str, callback: Callable[..., object] | None = None, *args: object):
        specs = [statespec] if isinstance(statespec, str) else list(statespec)
        current = set(self.state())  # type: ignore[arg-type]
        ok = all((spec[1:] not in current) if spec.startswith("!") else (spec in current) for spec in specs)
        if ok and callback is not None:
            return callback(*args)
        return ok

    def invoke(self):  # type: ignore[override]
        if not self._disabled and self.command is not None:
            return self.command()
        return None

    # ---- estado e foco
    @property
    def visual_state(self) -> str:
        if self._disabled:
            return "disabled"
        if self._pressed and self._inside:
            return "pressed"
        return "hover" if self._hover else "normal"

    def _sync_takefocus(self) -> None:
        if self._disabled or self._takefocus_opt is False or self._variant == "menu" and self._takefocus_opt is None:
            super().configure(takefocus=0)
        else:
            super().configure(takefocus=1)

    def configure_state(self, state: str) -> None:
        disabled = state == "disabled"
        if disabled != self._disabled:
            self._disabled = disabled
            if disabled:
                self._hover = False
                self._pressed = False
                self._inside = False
            self.redraw()
        self._sync_takefocus()

    def _on_press(self, e: tk.Event) -> None:
        if self._disabled:
            return
        self._pressed = True
        self._inside = True
        self._hover = True
        self.redraw()

    def _on_drag(self, e: tk.Event) -> None:
        if not self._pressed:
            return
        inside = 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height()
        if inside != self._inside:
            self._inside = inside
            self.redraw()

    def _on_release(self, e: tk.Event) -> None:
        was = self._pressed
        self._pressed = False
        self._inside = False
        self.redraw()
        if was and 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.invoke()

    # ---- tamanho e tema
    def size_request(self) -> tuple[int, int]:
        """(largura, altura) pedidas, em pixels de tela, já com a folga do anel."""
        m = theme.button_metrics(self._size)
        tw = _text_width(self, self.text, theme.font(theme.button_font_kind(self._variant)))
        width = max(int(round(tw)) + 2 * m.pad_x, m.min_width) + 2 * m.margin
        return width, m.height + 2 * m.margin

    def add_size_listener(self, callback: Callable[[], None]) -> None:
        self._size_listeners.append(callback)

    def _apply_size(self) -> None:
        w, h = self.size_request()
        if (w, h) != (self.winfo_reqwidth(), self.winfo_reqheight()):
            super().configure(width=w, height=h)
            for cb in list(self._size_listeners):
                cb()

    def restyle(self) -> None:
        self._theme_gen = theme.generation()
        super().configure(background=_resolve_bg(self))
        self._apply_size()
        self.redraw()

    # ---- desenho
    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        c = theme.button_colors(self._variant)
        m = theme.button_metrics(self._size)
        state = self.visual_state
        mg = m.margin
        if self._focus and not self._disabled:
            round_rect(self, 0, 0, w, h, m.radius + mg, fill=c.ring)
            round_rect(self, m.ring, m.ring, w - m.ring, h - m.ring, max(0, m.radius + mg - m.ring), fill=str(self.cget("background")))
        if state == "disabled":
            fill, fg, outline = c.disabled_bg, c.disabled_fg, (None if self._variant == "menu" else p.border)
        else:
            fill = {"pressed": c.pressed, "hover": c.hover}.get(state, c.bg)
            fg, outline = c.fg, c.border
        if state == "normal" and self._variant in ("menu", "icon"):
            fill = str(self.cget("background"))  # plano: só o hover/pressed aparecem
        round_rect(self, mg, mg, w - mg, h - mg, m.radius, fill=fill, outline=outline, width=1)
        fnt = theme.font(theme.button_font_kind(self._variant))
        cx, cy = w / 2, h / 2
        self.create_text(cx, cy, text=self.text, font=fnt, fill=fg, anchor="center", tags=(_PAINT,))
        if 0 <= self._underline < len(self.text):
            self._paint_underline(cx, cy, fnt, fg)

    def _paint_underline(self, cx: float, cy: float, fnt: str, fg: str) -> None:
        try:
            f = tkfont.nametofont(fnt, root=self)
            total = float(f.measure(self.text))
            left = cx - total / 2 + f.measure(self.text[: self._underline])
            right = left + f.measure(self.text[self._underline])
            y = cy - f.metrics("linespace") / 2 + f.metrics("ascent") + theme.px(2)
        except tk.TclError:
            return
        self.create_line(left, y, right, y, fill=fg, width=max(1, theme.px(1)), tags=(_PAINT,))


class RoundMenuButton(RoundButton):
    """Botão plano da barra de menu: abre ``menu`` (um ``tk.Menu``) abaixo de si; fora da ordem do Tab (Alt+letra e F10
    continuam, via ``MenuBar.post``)."""

    def __init__(
        self, master: tk.Misc, text: str = "", menu: tk.Menu | None = None, underline: int = -1,
        post: Callable[[RoundButton], None] | None = None, tooltip_text: str | None = None,
    ) -> None:
        self._menu = menu
        self._post = post
        super().__init__(master, text=text, command=self._open, variant="menu", size="menu", underline=underline,
                         tooltip_text=tooltip_text, takefocus=False)

    def configure(self, cnf=None, **kw):  # type: ignore[override]
        if cnf:
            kw = {**cnf, **kw}
        if "menu" in kw:
            self._menu = kw.pop("menu")
        return super().configure(**kw) if kw else None

    config = configure

    def cget(self, key: str):  # type: ignore[override]
        return self._menu if key == "menu" else super().cget(key)

    def _open(self) -> None:
        if self._post is not None:
            self._post(self)
        elif self._menu is not None:
            try:
                self._menu.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height())
            except tk.TclError:
                pass
            finally:
                self._menu.grab_release()


class ButtonRow(ttk.Frame):
    """Linha de botões que quebra em mais linhas quando não cabe (sem encurtar textos).

    Os botões são filhos da própria ``ButtonRow`` e entram por ``add(btn, align="left"|"right")``; os de ``right``
    ficam na borda direita da última linha em que cabem. Usa ``place``, então o pedido de largura é mínimo (a janela
    não é alargada por causa dos botões) e a altura acompanha o número de linhas."""

    def __init__(self, master: tk.Misc, *, gap: int | None = None, row_gap: int | None = None, style: str | None = None) -> None:
        super().__init__(master, **({"style": style} if style else {}))
        self._gap = gap if gap is not None else theme.px(2)
        self._row_gap = row_gap if row_gap is not None else theme.px(2)
        self._items: list[tuple[RoundButton, str]] = []
        self._signature: tuple | None = None
        self._job: str | None = None
        self._dead = False
        self.configure(width=1, height=1)
        self.bind("<Configure>", lambda _e: self.layout(), add="+")
        self.bind("<<ThemeChanged>>", lambda _e: self.schedule(), add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _on_destroy(self, e: tk.Event) -> None:
        if e.widget is self:
            self._dead = True

    @property
    def lines(self) -> int:
        """Quantas linhas o último layout usou."""
        return self._lines if hasattr(self, "_lines") else 1

    def add(self, button: RoundButton, align: str = "left") -> RoundButton:
        self._items.append((button, align))
        button.add_size_listener(self.schedule)
        button.bind("<Destroy>", lambda e, b=button: self._drop(b) if e.widget is b else None, add="+")
        self.layout()
        return button

    def destroy(self) -> None:
        self._dead = True
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        super().destroy()

    def _drop(self, button: RoundButton) -> None:
        self._items = [(b, a) for b, a in self._items if b is not button]
        self._signature = None
        self.schedule()

    def schedule(self) -> None:
        if self._job is None and not self._dead:
            try:
                self._job = self.after_idle(self._run_job)
            except tk.TclError:
                self._job = None

    def _run_job(self) -> None:
        self._job = None
        self._signature = None
        self.layout()

    def layout(self) -> None:
        try:
            items = [(b, a) for b, a in self._items if b.winfo_exists()]
            if not items:
                return
            width = self.winfo_width()
            ordered = [it for it in items if it[1] != "right"] + [it for it in items if it[1] == "right"]
            sizes = {id(b): b.size_request() for b, _ in ordered}
            lines: list[list[tuple[RoundButton, str]]] = [[]]
            used = 0
            for b, a in ordered:
                bw = sizes[id(b)][0]
                need = bw + (self._gap if lines[-1] else 0)
                if lines[-1] and width > 1 and used + need > width:
                    lines.append([])
                    used, need = 0, bw
                lines[-1].append((b, a))
                used += need
            row_h = max(sizes[id(b)][1] for b, _ in ordered)
            placements = []
            for i, line in enumerate(lines):
                y = i * (row_h + self._row_gap)
                x = 0
                for b, a in line:
                    if a != "right":
                        placements.append((b, x, y))
                        x += sizes[id(b)][0] + self._gap
                right = [(b, a) for b, a in line if a == "right"]
                x = max(x, width - sum(sizes[id(b)][0] for b, _ in right) - self._gap * (len(right) - 1)) if width > 1 else x
                for b, _a in right:
                    placements.append((b, x, y))
                    x += sizes[id(b)][0] + self._gap
            total_h = len(lines) * row_h + (len(lines) - 1) * self._row_gap
            signature = (tuple((id(b), x, y, sizes[id(b)]) for b, x, y in placements), total_h)
            self._lines = len(lines)
            if signature == self._signature:
                return
            self._signature = signature
            for b, x, y in placements:
                b.place(x=x, y=y, width=sizes[id(b)][0], height=sizes[id(b)][1])
            self.configure(height=total_h)
        except tk.TclError:
            pass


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


# ---------------------------------------------------------------- atalhos de edição
_EDIT_CLASSES = ("Entry", "TEntry", "TCombobox", "Spinbox", "TSpinbox", "Text")


def _select_all(event: tk.Event) -> str:
    w = event.widget
    try:
        if isinstance(w, tk.Text):
            w.tag_add("sel", "1.0", "end-1c")
            w.mark_set("insert", "end-1c")
        else:  # Entry, ttk.Entry, Combobox e Spinbox
            w.selection_range(0, "end")
            w.icursor("end")
    except tk.TclError:
        pass
    return "break"  # sem isso o Tk move o cursor para o início da linha (Ctrl+A do Emacs)


def install_edit_shortcuts(root: tk.Misc) -> None:
    """Ctrl+A seleciona tudo em campos de texto (Tk no Linux usa Ctrl+A para ir ao início da linha).

    Vale para todas as janelas do mesmo Tk. Copiar, colar e recortar já funcionam por padrão."""
    for cls in _EDIT_CLASSES:
        for seq in ("<Control-a>", "<Control-A>"):
            root.bind_class(cls, seq, _select_all)


# ---------------------------------------------------------------- volume e mudo
class MuteToggle(CanvasButton):
    """Botão de mudo com ícone de alto-falante (``kind="output"``) ou microfone (``"input"``), quadrado e arredondado.

    Silenciado: barra diagonal sobre o ícone, cor de mudo e o rótulo ``text`` ("Som, mudo"); nunca só cor.
    ``set_muted`` só muda o desenho (o app chama ``command`` por ação do usuário: clique, Espaço, Enter)."""

    BG_ROLE = "bg"

    def __init__(
        self, master: tk.Misc, *, kind: str, command: Callable[[], None] | None = None,
        text: str = "", tooltip_text: str | Callable[[], str] | None = None,
    ) -> None:
        super().__init__(master, text=text, command=command, width=theme.px(36), height=theme.px(36),
                         tooltip_text=tooltip_text)  # type: ignore[arg-type]
        self.kind = kind
        self._muted = False

    @property
    def muted(self) -> bool:
        return self._muted

    def set_muted(self, on: bool) -> None:
        if bool(on) != self._muted:
            self._muted = bool(on)
            self.redraw()

    def _apply_size(self) -> None:
        self.configure(width=theme.px(36), height=theme.px(36))

    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        state = self.visual_state
        muted = self._muted and state != "disabled"  # sem áudio: ícone neutro, o estado está no texto "Sem áudio"
        if state == "disabled":
            fill, outline, fg = p.disabled_bg, p.border, p.muted
        else:
            fill = {"pressed": p.key_pressed, "hover": p.key_hover}.get(state, p.key_bg)
            if muted:
                fill = theme.mix(fill, p.danger_text, 0.16)
            outline = p.accent_line if self._focus else p.key_border
            fg = p.danger_text if muted else p.fg
        round_rect(self, 0, 0, w, h, theme.px(10), fill=fill, outline=outline, width=theme.px(2) if self._focus else 1)
        k = min(w, h) / 36  # o ícone é desenhado numa grade de 36 unidades
        ox, oy = (w - 36 * k) / 2, (h - 36 * k) / 2

        def pt(x: float, y: float) -> tuple[float, float]:
            return ox + x * k, oy + y * k

        lw = max(2, round(2 * k))
        tags = (_PAINT,)
        if self.kind == "input":
            for box in ((14.5, 6.5, 21.5, 13.5), (14.5, 14.5, 21.5, 21.5)):
                self.create_oval(*pt(box[0], box[1]), *pt(box[2], box[3]), fill=fg, outline=fg, tags=tags)
            self.create_rectangle(*pt(14.5, 10), *pt(21.5, 18), fill=fg, outline=fg, tags=tags)
            self.create_arc(*pt(10.5, 11.5), *pt(25.5, 26.5), start=180, extent=180, style="arc", outline=fg,
                            width=lw, tags=tags)
            self.create_line(*pt(18, 26.5), *pt(18, 30.5), fill=fg, width=lw, capstyle="round", tags=tags)
            self.create_line(*pt(14, 30.5), *pt(22, 30.5), fill=fg, width=lw, capstyle="round", tags=tags)
        else:
            body = [pt(*xy) for xy in ((8, 14), (13, 14), (19.5, 8.5), (19.5, 27.5), (13, 22), (8, 22))]
            self.create_polygon(*[v for xy in body for v in xy], fill=fg, outline=fg, width=1, joinstyle="round", tags=tags)
            if not muted:
                for r in (5, 9.5):
                    self.create_arc(*pt(19.5 - r, 18 - r), *pt(19.5 + r, 18 + r), start=-45, extent=90, style="arc",
                                    outline=fg, width=lw, tags=tags)
        if muted:  # barra diagonal com um vão na cor do fundo para destacá-la do ícone
            self.create_line(*pt(8, 7), *pt(29, 29), fill=fill, width=lw + max(2, round(3 * k)), capstyle="round", tags=tags)
            self.create_line(*pt(8, 7), *pt(29, 29), fill=fg, width=lw, capstyle="round", tags=tags)


class VolumeSlider(_CanvasBase):
    """Slider horizontal de 0 a 100 (trilho, preenchimento e botão arrastável).

    ``on_change(percent, commit)``: ``commit=False`` a cada passo do arrasto, ``commit=True`` ao soltar e a cada
    passo de teclado ou roda. ``set_value`` e ``set_muted`` só redesenham (eco da API). Mudo: preenchimento em cor
    neutra (o valor "Mudo" aparece em texto ao lado). Teclado: setas ±5, PageUp/PageDown ±10, Home 0, End 100."""

    BG_ROLE = "bg"

    def __init__(
        self, master: tk.Misc, *, text: str = "", on_change: Callable[[int, bool], None] | None = None,
        tooltip_text: str | Callable[[], str] | None = None, key_step: Callable[[int, str], int | None] | None = None,
        wheel_step: Callable[[int, int], int] | None = None,
    ) -> None:
        super().__init__(master, width=theme.px(160), height=theme.px(36), text=text, tooltip_text=tooltip_text)  # type: ignore[arg-type]
        self.on_change = on_change
        self._key_step = key_step or (lambda cur, key: None)
        self._wheel_step = wheel_step or (lambda cur, d: max(0, min(100, cur + (5 if d > 0 else -5))))
        self._value = 100
        self._muted = False
        self._dragging = False
        self.bind("<ButtonPress-1>", self._on_press, add="+")
        self.bind("<B1-Motion>", self._on_motion, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")
        self.bind("<MouseWheel>", self._on_wheel, add="+")
        self.bind("<Button-4>", lambda e: self._wheel(1), add="+")
        self.bind("<Button-5>", lambda e: self._wheel(-1), add="+")
        self.bind("<Key>", self._on_key, add="+")

    # ---- estado
    @property
    def value(self) -> int:
        return self._value

    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def dragging(self) -> bool:
        return self._dragging

    def set_value(self, percent: int) -> None:
        v = max(0, min(100, int(percent)))
        if v != self._value:
            self._value = v
            self.redraw()

    def set_muted(self, on: bool) -> None:
        if bool(on) != self._muted:
            self._muted = bool(on)
            self.redraw()

    def _apply_size(self) -> None:
        self.configure(height=theme.px(36))

    # ---- geometria
    def _geometry(self, w: int) -> tuple[float, float]:
        edge = theme.px(11)  # raio do botão + folga do anel
        return edge, max(edge + 1, w - edge)

    def _x_to_value(self, x: float) -> int:
        left, right = self._geometry(max(1, self.winfo_width()))
        return max(0, min(100, int(round((x - left) * 100 / (right - left)))))

    # ---- entrada
    def _emit(self, value: int, commit: bool) -> None:
        self._value = value
        self.redraw()
        if self.on_change is not None:
            self.on_change(value, commit)

    def _on_press(self, e: tk.Event) -> None:
        if self._disabled:
            return
        self.focus_set()
        self._dragging = True
        self._emit(self._x_to_value(e.x), False)

    def _on_motion(self, e: tk.Event) -> None:
        if self._dragging and not self._disabled:
            value = self._x_to_value(e.x)
            if value != self._value:
                self._emit(value, False)

    def _on_release(self, e: tk.Event) -> None:
        if not self._dragging:
            return
        self._dragging = False
        self._emit(self._x_to_value(e.x), True)

    def _on_wheel(self, e: tk.Event) -> str:
        delta = getattr(e, "delta", 0)
        if delta:
            self._wheel(1 if delta > 0 else -1)
        return "break"

    def _wheel(self, direction: int) -> str:
        if not self._disabled and not self._dragging:
            new = self._wheel_step(self._value, direction)
            if new != self._value:
                self._emit(new, True)
        return "break"

    def _on_key(self, e: tk.Event) -> str | None:
        if self._disabled:
            return None
        new = self._key_step(self._value, e.keysym)
        if new is None:
            return None  # Tab, Espaço, dígitos e o resto seguem o caminho normal
        if new != self._value:
            self._emit(new, True)
        return "break"

    # ---- desenho
    def _paint(self, w: int, h: int) -> None:
        p = theme.palette()
        left, right = self._geometry(w)
        cy = h / 2
        th = theme.px(6)
        disabled = self._disabled
        # borda do trilho >= 3:1 sobre o fundo nos dois temas; o miolo é mais claro para o preenchimento se destacar
        edge = p.border if disabled else theme.mix(p.bg, p.fg, 0.5)
        round_rect(self, left - th / 2, cy - th / 2, right + th / 2, cy + th / 2, th / 2,
                   fill=theme.mix(p.bg, p.fg, 0.12), outline=edge, width=1)
        x = left + (right - left) * self._value / 100
        if not disabled and self._value > 0:
            fill = p.muted if self._muted else p.accent_line
            round_rect(self, left - th / 2, cy - th / 2, x + th / 2, cy + th / 2, th / 2, fill=fill)
        r = theme.px(9)
        if disabled:
            round_rect(self, x - r, cy - r, x + r, cy + r, r, fill=p.disabled_bg, outline=p.border, width=1)
            return
        if self._focus:
            ring = r + theme.px(3)
            round_rect(self, x - ring, cy - ring, x + ring, cy + ring, ring, fill=p.accent_line)
            round_rect(self, x - ring + theme.px(2), cy - ring + theme.px(2), x + ring - theme.px(2),
                       cy + ring - theme.px(2), ring - theme.px(2), fill=p.bg)
        thumb = p.muted if self._muted else p.accent_line
        if self._dragging:
            thumb = theme.shade(thumb, 0.16)
        elif self._hover:
            thumb = theme.shade(thumb, 0.08)
        round_rect(self, x - r, cy - r, x + r, cy + r, r, fill=thumb, outline=p.bg, width=theme.px(2))
