"""Configurações: áudio (backend, entrada, saída, toque), máx. de chamadas, rejeição, SIP trace e registro único."""

from __future__ import annotations

import dataclasses
import logging
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from softphone.config.models import MAX_MAX_CALLS, MIN_MAX_CALLS
from softphone.ui import theme
from softphone.ui.widgets import RoundButton

THEMES = (("system", "Sistema"), ("light", "Claro"), ("dark", "Escuro"))
FONTS = (("system", "Sistema"), ("inter", "Inter"), ("jetbrains_mono", "JetBrains Mono"), ("ubuntu_mono", "Ubuntu Mono"))
BACKENDS = ("auto", "sounddevice", "subprocess", "null")
DEFAULT_DEVICE = "(padrão do sistema)"

log = logging.getLogger(__name__)


class SettingsDialog(tk.Toplevel):
    def __init__(self, master: tk.Misc, api, on_appearance_changed: Callable[[], None] | None = None) -> None:
        """``on_appearance_changed()`` roda depois de salvar e fechar: o app reaplica tema e fontes ao vivo."""
        super().__init__(master)
        self._api = api
        self._on_appearance_changed = on_appearance_changed
        self.title("Configurações")
        theme.window_style(self, master, resizable=True)
        app = api.get_app_settings()
        audio = app.audio
        self._in_ids: list[str | None] = [None]
        self._out_ids: list[str | None] = [None]
        self._devices: tuple | None = None
        self._devices_error = ""

        px = theme.px
        body = ttk.Frame(self, padding=(px(24), px(20), px(24), px(20)))
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        self.backend = tk.StringVar(value=audio.backend)
        self.effective = tk.StringVar(value=f"Backend efetivo: {api.get_active_audio_backend()}")
        self.input = tk.StringVar(value="Carregando dispositivos...")
        self.output = tk.StringVar(value="Carregando dispositivos...")
        self.ringtone = tk.BooleanVar(value=audio.ringtone)
        self.max_calls = tk.StringVar(value=str(app.max_calls))
        self.reject_code = tk.StringVar(value=str(app.reject_code))
        self.sip_trace = tk.BooleanVar(value=app.sip_trace)
        self.single_registration = tk.BooleanVar(value=app.single_registration)
        self.close_to_tray = tk.BooleanVar(value=app.close_to_tray)
        self._saved_audio = audio
        self.theme_name = tk.StringVar(value=dict(THEMES).get(app.theme, "Sistema"))
        self.ui_font_name = tk.StringVar(value=dict(FONTS).get(app.ui_font, "Sistema"))
        self.digit_font_name = tk.StringVar(value=dict(FONTS).get(app.digit_font, "Sistema"))

        label_pad = {"sticky": "w", "pady": px(5), "padx": (0, px(16))}
        ttk.Label(body, text="ÁUDIO", style="Section.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, px(2)))
        ttk.Label(body, text="Backend").grid(row=1, column=0, **label_pad)
        ttk.Combobox(body, textvariable=self.backend, values=BACKENDS, state="readonly", width=18).grid(row=1, column=1, sticky="w", pady=px(5))
        ttk.Label(body, textvariable=self.effective, style="Small.TLabel").grid(row=2, column=1, sticky="w")
        ttk.Label(body, text="Entrada (microfone)").grid(row=3, column=0, **label_pad)
        self.in_combo = ttk.Combobox(body, textvariable=self.input, state="readonly", width=38)
        self.in_combo.grid(row=3, column=1, sticky="ew", pady=px(5))
        ttk.Label(body, text="Saída (alto-falante)").grid(row=4, column=0, **label_pad)
        self.out_combo = ttk.Combobox(body, textvariable=self.output, state="readonly", width=38)
        self.out_combo.grid(row=4, column=1, sticky="ew", pady=px(5))
        ttk.Checkbutton(body, text="Tocar o toque de chamada", variable=self.ringtone).grid(row=5, column=1, sticky="w", pady=px(5))

        ttk.Separator(body).grid(row=6, column=0, columnspan=2, sticky="ew", pady=px(14))
        ttk.Label(body, text="CHAMADAS", style="Section.TLabel").grid(row=7, column=0, columnspan=2, sticky="w", pady=(0, px(2)))
        ttk.Label(body, text="Máx. de chamadas").grid(row=8, column=0, **label_pad)
        ttk.Spinbox(body, from_=MIN_MAX_CALLS, to=MAX_MAX_CALLS, textvariable=self.max_calls, width=5, state="readonly").grid(row=8, column=1, sticky="w", pady=px(5))
        ttk.Label(body, text="Com 1 não há espera nem chamada em espera.", style="Small.TLabel").grid(row=9, column=1, sticky="w")
        ttk.Label(body, text="Código de rejeição").grid(row=10, column=0, **label_pad)
        ttk.Combobox(body, textvariable=self.reject_code, values=("486", "603"), state="readonly", width=6).grid(row=10, column=1, sticky="w", pady=px(5))
        ttk.Checkbutton(body, text="Ativar SIP trace", variable=self.sip_trace).grid(row=11, column=1, sticky="w", pady=px(5))

        ttk.Checkbutton(body, text="Registrar apenas uma conta por vez", variable=self.single_registration).grid(row=12, column=1, sticky="w", pady=px(5))
        ttk.Label(body, text="Clique numa conta na barra de status para registrá-la.", style="Small.TLabel").grid(row=13, column=1, sticky="w")

        if sys.platform == "win32":  # a bandeja só existe no Windows
            ttk.Checkbutton(body, text="Fechar (X) envia o app para a bandeja", variable=self.close_to_tray).grid(row=14, column=1, sticky="w", pady=px(5))

        ttk.Separator(body).grid(row=15, column=0, columnspan=2, sticky="ew", pady=px(14))
        ttk.Label(body, text="APARÊNCIA", style="Section.TLabel").grid(row=16, column=0, columnspan=2, sticky="w", pady=(0, px(2)))
        ttk.Label(body, text="Tema").grid(row=17, column=0, **label_pad)
        ttk.Combobox(body, textvariable=self.theme_name, values=[n for _, n in THEMES], state="readonly", width=18).grid(row=17, column=1, sticky="w", pady=px(5))
        ttk.Label(body, text="Fonte da interface").grid(row=18, column=0, **label_pad)
        ttk.Combobox(body, textvariable=self.ui_font_name, values=[n for _, n in FONTS], state="readonly", width=18).grid(row=18, column=1, sticky="w", pady=px(5))
        ttk.Label(body, text="Fonte do número e dos dígitos").grid(row=19, column=0, **label_pad)
        ttk.Combobox(body, textvariable=self.digit_font_name, values=[n for _, n in FONTS], state="readonly", width=18).grid(row=19, column=1, sticky="w", pady=px(5))

        self.error = ttk.Label(body, text="", style="Error.TLabel", wraplength=px(440), justify="left")
        self.error.grid(row=20, column=0, columnspan=2, sticky="w", pady=(px(4), 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=21, column=0, columnspan=2, sticky="e", pady=(px(16), 0))
        RoundButton(buttons, text="Cancelar", command=self.destroy).pack(side="left", padx=(0, px(2)))
        RoundButton(buttons, text="Salvar", style="Accent.TButton", command=self._save).pack(side="left")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._save())
        theme.setup_dialog(self, master)
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight())  # pode crescer, não encolher além do conteúdo
        self._load_devices_async()

    # A listagem de dispositivos pode consultar o PortAudio: fora da thread Tk.
    def _load_devices_async(self) -> None:
        def work() -> None:
            try:
                self._devices = self._api.list_audio_devices()
            except Exception as exc:  # nunca propaga para o Tk
                self._devices_error = str(exc)
                self._devices = ([], [])

        threading.Thread(target=work, name="settings-devices", daemon=True).start()
        self.after(100, self._check_devices)

    def _check_devices(self) -> None:
        if self._devices is None:
            self.after(100, self._check_devices)
            return
        inputs, outputs = self._devices
        self._in_ids = [None] + [d.id for d in inputs]
        self._out_ids = [None] + [d.id for d in outputs]
        self.in_combo.configure(values=[DEFAULT_DEVICE] + [d.name for d in inputs])
        self.out_combo.configure(values=[DEFAULT_DEVICE] + [d.name for d in outputs])
        a = self._saved_audio
        self.in_combo.current(self._in_ids.index(a.input_id) if a.input_id in self._in_ids else 0)
        self.out_combo.current(self._out_ids.index(a.output_id) if a.output_id in self._out_ids else 0)
        if self._devices_error:
            self.error.configure(text=f"Não foi possível listar os dispositivos: {self._devices_error}")

    @staticmethod
    def _font_key(label: str) -> str:
        return next((k for k, n in FONTS if n == label), "system")

    def _save(self) -> None:
        try:
            max_calls = int(self.max_calls.get())
        except ValueError:
            self.error.configure(text="O máximo de chamadas deve ser um número.")
            return
        if self._devices is None:
            self.error.configure(text="Aguarde a listagem dos dispositivos.")
            return
        audio = dataclasses.replace(
            self._api.get_app_settings().audio,  # preserva volume e mudo (não são desta tela)
            backend=self.backend.get(),
            input_id=self._in_ids[max(0, self.in_combo.current())],
            output_id=self._out_ids[max(0, self.out_combo.current())],
            ringtone=bool(self.ringtone.get()),
        )
        try:
            self._api.set_audio_settings(audio)
            current = self._api.get_app_settings()
            self._api.set_app_settings(
                dataclasses.replace(
                    current, audio=audio, max_calls=max_calls,
                    reject_code=int(self.reject_code.get()), sip_trace=bool(self.sip_trace.get()),
                    single_registration=bool(self.single_registration.get()),
                    close_to_tray=bool(self.close_to_tray.get()) if sys.platform == "win32" else current.close_to_tray,
                    theme=next((k for k, n in THEMES if n == self.theme_name.get()), "system"),
                    ui_font=self._font_key(self.ui_font_name.get()),
                    digit_font=self._font_key(self.digit_font_name.get()),
                )
            )
            self._api.set_sip_trace(bool(self.sip_trace.get()))
        except ValueError as exc:
            self.error.configure(text=str(exc))
            return
        except Exception as exc:
            messagebox.showerror("Configurações", f"Não foi possível salvar: {exc}", parent=self)
            return
        self.destroy()
        if self._on_appearance_changed is not None:
            try:
                self._on_appearance_changed()
            except Exception:  # a janela principal nunca fica sem resposta por causa disso
                log.exception("Falha ao aplicar tema e fontes")
