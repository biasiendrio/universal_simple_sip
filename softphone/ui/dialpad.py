"""Discador: campo do número, conta, teclado 3x4 (DTMF na ativa conectada) e Ligar.

Teclas, campo e botão Ligar são ``Canvas`` (``widgets.py``); a conta continua um ``ttk.Combobox``.
As regras do campo ficam em ``viewmodel.DialpadModel``.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from softphone.ui import theme
from softphone.core.events import AudioLevels
from softphone.ui.viewmodel import AccountRow, AudioLevelsModel, DialpadModel
from softphone.ui.widgets import CallButton, KeyButton, MuteToggle, NumberField, VolumeSlider

AUTO_LABEL = "Automática (padrão)"
_KEYS = DialpadModel.KEYS
_MAX_WIDTH = 392  # largura máxima do bloco (px de design); em janela larga ele fica centralizado
_KEY_H_MAX, _KEY_H_MIN = 62, 44


class DialpadView(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        on_call: Callable[[str, str | None], None],
        on_dtmf: Callable[[str], bool],
        on_volume: Callable[[str, int, bool], None] | None = None,
        on_mute: Callable[[str, bool], None] | None = None,
        levels: AudioLevels | None = None,
        audio_available: bool = True,
    ) -> None:
        """``on_dtmf(digit)`` devolve ``True`` se enviou DTMF (ativa conectada); senão digita no campo.

        ``on_volume(direction, percent, commit)`` e ``on_mute(direction, on)`` levam os controles de som e microfone
        à API (``direction`` é ``"output"`` ou ``"input"``); ``levels`` é o estado inicial."""
        px = theme.px
        super().__init__(master, padding=(0, px(18), 0, px(16)))
        self._on_call, self._on_dtmf = on_call, on_dtmf
        self._echo = ""  # tons enviados na chamada e mostrados no campo
        self._on_volume, self._on_mute = on_volume, on_mute
        self.audio = AudioLevelsModel(levels, available=audio_available)
        self._account_ids: list[str | None] = [None]
        self.number = tk.StringVar()
        self.account = tk.StringVar(value=AUTO_LABEL)
        gap = px(16)

        self._pad = ttk.Frame(self)
        self._pad.pack(fill="x", padx=px(24))
        pad = self._pad
        for col in range(3):
            pad.columnconfigure(col, weight=1, uniform="k")

        self.field = NumberField(pad, variable=self.number, on_backspace=self._backspace)
        self.field.grid(row=0, column=0, columnspan=3, sticky="ew")
        self.entry = self.field.entry
        self.backspace_button = self.field.backspace_button

        account_row = ttk.Frame(pad)
        account_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(gap, gap))
        ttk.Label(account_row, text="Conta", style="Section.TLabel").pack(side="left", padx=(px(4), px(10)))
        self.combo = ttk.Combobox(account_row, textvariable=self.account, state="readonly", values=[AUTO_LABEL])
        self.combo.pack(side="left", fill="x", expand=True)
        self._account_row = account_row

        self.keys: dict[str, KeyButton] = {}
        key_gap = px(10)
        for i, key in enumerate(_KEYS):
            btn = KeyButton(pad, text=key, command=lambda k=key: self._key(k))
            btn.grid(row=2 + i // 3, column=i % 3, padx=key_gap // 2, pady=key_gap // 2, sticky="nsew")
            btn.bind("<Key>", lambda e, k=key: self._key_typed(e), add="+")
            self.keys[key] = btn
        self.call_button = CallButton(pad, command=self._call)
        self.call_button.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(gap - key_gap // 2, 0))
        self.call_button.bind("<Key>", self._key_typed, add="+")

        self._audio_rows: dict[str, dict[str, tk.Misc]] = {}
        for i, direction in enumerate(AudioLevelsModel.DIRECTIONS):
            self._build_audio_row(pad, 7 + i, direction, first=i == 0)
        self._sync_audio()

        self.entry.bind("<Key>", self._window_typed, add="+")
        self.winfo_toplevel().bind("<Key>", self._window_typed, add="+")
        self.entry.bind("<Return>", lambda _e: self._call())
        self.entry.bind("<KP_Enter>", lambda _e: self._call())
        self.number.trace_add("write", lambda *_a: self._sync_call_button())
        self._sync_call_button()
        self.bind("<Configure>", lambda _e: self.relayout())

    # ---- volume e mudo
    def _build_audio_row(self, pad: ttk.Frame, row: int, direction: str, *, first: bool) -> None:
        px = theme.px
        frame = ttk.Frame(pad)
        frame.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(px(14) if first else px(4), 0))
        mute = MuteToggle(frame, kind=direction, command=lambda d=direction: self._mute_clicked(d),
                          tooltip_text=lambda d=direction: self.audio.mute_hint(d))
        mute.pack(side="left")
        ttk.Label(frame, text=self.audio.label(direction), width=9).pack(side="left", padx=(px(8), px(4)))
        value = ttk.Label(frame, width=9, anchor="e", style="Section.TLabel")
        value.pack(side="right", padx=(px(4), px(4)))
        slider = VolumeSlider(
            frame, on_change=lambda v, commit, d=direction: self._slider_changed(d, v, commit),
            tooltip_text=lambda d=direction: self.audio.slider_hint(d),
            key_step=AudioLevelsModel.step, wheel_step=AudioLevelsModel.wheel_step,
        )
        slider.pack(side="left", fill="x", expand=True)
        self._audio_rows[direction] = {"frame": frame, "mute": mute, "slider": slider, "value": value}

    def _mute_clicked(self, direction: str) -> None:
        on = self.audio.set_muted(direction, self.audio.toggled(direction))
        self._sync_audio()
        self._send(self._on_mute, direction, on)

    def _slider_changed(self, direction: str, percent: int, commit: bool) -> None:
        value = self.audio.set_volume(direction, percent, commit=commit)
        self._sync_audio(skip_slider=direction)
        self._send(self._on_volume, direction, value, commit)

    @staticmethod
    def _send(callback: Callable[..., None] | None, *args: object) -> None:
        if callback is not None:
            callback(*args)

    def set_levels(self, levels: AudioLevels) -> None:
        """Eco da API (``AudioLevelsChanged``): confirma o estado sem reenviar nada."""
        if self.audio.apply_event(levels):
            self._sync_audio()

    def resync_levels(self, levels: AudioLevels) -> None:
        """Depois de a API recusar uma mudança: mostra exatamente o estado real, sem filtro de eco."""
        self.audio.resync(levels)
        self._sync_audio()

    def set_audio_available(self, available: bool) -> None:
        if available != self.audio.available:
            self.audio.available = available
            self._sync_audio()

    def _sync_audio(self, *, skip_slider: str | None = None) -> None:
        """Copia o modelo para os widgets (valor, mudo, textos, habilitado)."""
        m = self.audio
        state = "normal" if m.available else "disabled"
        for d, w in self._audio_rows.items():
            mute, slider, value = w["mute"], w["slider"], w["value"]
            mute.text, slider.text = m.mute_text(d), m.slider_text(d)
            mute.set_muted(m.muted(d))
            slider.set_muted(m.muted(d))
            if d != skip_slider:
                slider.set_value(m.volume(d))
            mute.configure_state(state)
            slider.configure_state(state)
            value.configure(text=m.percent_text(d))

    # ---- layout
    def relayout(self) -> None:
        """Centraliza o bloco em janelas largas e encolhe as teclas em janelas baixas (nunca abaixo do mínimo).

        Público: o app chama depois de trocar tema/fontes ao vivo (as alturas pedidas mudam)."""
        px = theme.px
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:  # ainda não mapeado
            return
        # Largura do bloco: o teto de design, mas nunca menos que o bloco pede. Assim o pedido total (bloco + 2*side)
        # fica <= à largura atual e não realimenta o crescimento da janela a cada <Configure>.
        block = max(px(_MAX_WIDTH), self._pad.winfo_reqwidth())
        side = max(px(24), (width - block) // 2)
        if str(self._pad.pack_info().get("padx")) != str(side):
            self._pad.pack_configure(padx=side)
        gap, key_gap = px(16), px(10)
        fixed = (
            self.field.winfo_reqheight() + self._account_row.winfo_reqheight() + 2 * gap
            + (gap - key_gap // 2) + self.call_button.winfo_reqheight() + 4 * key_gap + px(18) + px(16)
            + sum(int(r["frame"].winfo_reqheight()) for r in self._audio_rows.values()) + px(14) + px(4)
        )
        key_h = (height - fixed) // 4
        key_h = max(px(_KEY_H_MIN), min(px(_KEY_H_MAX), key_h))
        for btn in self.keys.values():
            btn.set_height(key_h)

    def shrinkable_height(self) -> int:
        """Quanto a aba ainda pode encolher (as 4 fileiras de teclas até a altura mínima); o app usa no ``minsize``."""
        key_h = max(int(b.winfo_reqheight()) for b in self.keys.values())
        return max(0, 4 * (key_h - theme.px(_KEY_H_MIN)))

    def _sync_call_button(self) -> None:
        self.call_button.configure_state("normal" if DialpadModel.can_call(self.number.get()) else "disabled")

    # ---- contas
    def set_accounts(self, rows: list[AccountRow]) -> None:
        """Atualiza o combo com as contas habilitadas, preservando a escolha."""
        current = self.selected_account_id()
        enabled = [r for r in rows if r.account.enabled]
        self._account_ids = [None] + [r.account_id for r in enabled]
        self.combo.configure(values=[AUTO_LABEL] + [r.label for r in enabled])
        self.select_account(current)

    def selected_account_id(self) -> str | None:
        idx = self.combo.current()
        if 0 <= idx < len(self._account_ids):
            return self._account_ids[idx]
        return None

    def select_account(self, account_id: str | None) -> None:
        values = list(self.combo.cget("values"))
        idx = self._account_ids.index(account_id) if account_id in self._account_ids else 0
        self.combo.current(idx)
        if not values:
            self.account.set(AUTO_LABEL)

    # ---- número
    def set_number(self, number: str) -> None:
        self.number.set(DialpadModel.clamp(number))

    def focus_number(self) -> None:
        self.field.focus_number()

    def _key(self, key: str) -> None:
        if self._on_dtmf(key):
            self._echo_tone(key)
            return
        self.number.set(DialpadModel.press(self.number.get(), key))
        self.field.focus_number()

    def _key_typed(self, event: tk.Event) -> None:
        """Digitar 0-9 * # com uma tecla ou o Ligar em foco funciona como tocar a tecla."""
        if event.char and event.char in _KEYS:
            self._key(event.char)
            return "break"  # senão o atalho da janela enviaria o tom de novo
        return None

    def _window_typed(self, event: tk.Event) -> str | None:
        """Em chamada, 0-9 * # envia o tom com o foco em qualquer ponto da janela, inclusive no campo do número."""
        widget = event.widget
        if not event.char or event.char not in _KEYS or not isinstance(widget, tk.Misc):
            return None
        if widget is not self.entry and widget.winfo_class() in ("Entry", "TEntry", "TCombobox", "Text"):
            return None  # outros campos de texto recebem a digitação normalmente
        if not self._on_dtmf(event.char):
            return None
        self._echo_tone(event.char)
        return "break"

    def _echo_tone(self, digit: str) -> None:
        """Mostra no campo os tons enviados na chamada (não é um número para discar)."""
        if self.number.get() != self._echo:
            self._echo = ""
        self._echo = (self._echo + digit)[-20:]
        self.number.set(self._echo)
        self.entry.icursor("end")
        self.entry.xview_moveto(1)

    def clear_echo(self) -> None:
        """Sem chamada ativa: apaga os tons mostrados (um número digitado à parte fica)."""
        if self._echo and self.number.get() == self._echo:
            self.number.set("")
        self._echo = ""

    def _backspace(self) -> None:
        self.number.set(DialpadModel.backspace(self.number.get()))
        self.field.focus_number()

    def _call(self) -> None:
        number = self.number.get().strip()
        if number != self._echo and DialpadModel.can_call(number):
            self._on_call(number, self.selected_account_id())
