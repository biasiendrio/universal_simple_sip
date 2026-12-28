"""Janela principal: menu, CallsPanel, abas (Discador/Histórico/Contatos) e barra de status.

A UI só fala com a ``SoftphoneAPI`` e consome a fila ``api.events`` com ``after(50)``.
Nada de rede, áudio ou I/O bloqueante na thread Tk.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import TextIO

from softphone import APP_NAME
from softphone.core.events import (
    AccountsChanged,
    AudioFailure,
    AudioLevelsChanged,
    CallStateChanged,
    ContactsChanged,
    HistoryChanged,
    IncomingCall,
    LogLine,
    RegistrationChanged,
    TransferFailed,
)
from softphone.domain.enums import CallState
from softphone.ui.accounts_dialog import AccountsDialog
from softphone.ui import theme
from softphone.ui.calls_panel import CallsPanel
from softphone.ui.contacts_view import ContactsView
from softphone.ui.dialpad import DialpadView
from softphone.ui.history_view import HistoryView
from softphone.ui.log_window import LogWindow
from softphone.ui.menubar import MenuBar
from softphone.ui.settings_dialog import SettingsDialog
from softphone.ui.status_bar import StatusBar
from softphone.ui.tray import TrayIcon, create_tray, summarize, tooltip_text
from softphone.ui.viewmodel import TABS, AccountsViewModel, CallsViewModel, tab_for_index
from softphone.ui.widgets import PillTabs, install_edit_shortcuts

log = logging.getLogger(__name__)

POLL_MS = 50
MAX_EVENTS_PER_POLL = 300


class LogSink:
    """Copia ``LogLine`` para stderr e/ou arquivo numa thread própria (nunca na thread Tk)."""

    def __init__(self, *, to_stderr: bool = False, path: Path | None = None) -> None:
        self._q: queue.Queue[str | None] = queue.Queue()
        self._stderr: TextIO | None = sys.stderr if to_stderr else None
        self._path = path
        self._thread = threading.Thread(target=self._run, name="log-sink", daemon=True)
        self._thread.start()

    def write(self, line: str) -> None:
        self._q.put(line)

    def _run(self) -> None:
        fh = None
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                fh = open(self._path, "a", encoding="utf-8")
            except OSError as exc:
                print(f"Não foi possível abrir {self._path}: {exc}", file=sys.stderr)
        while True:
            line = self._q.get()
            if line is None:
                break
            if self._stderr is not None:
                print(line, file=self._stderr, flush=True)
            if fh is not None:
                fh.write(line + "\n")
                fh.flush()
        if fh is not None:
            fh.close()

    def close(self) -> None:
        self._q.put(None)
        self._thread.join(1.0)


class SoftphoneApp:
    def __init__(
        self, root: tk.Tk, api, *, demo: bool = False, log_sink: LogSink | None = None, tray: TrayIcon | None = None,
    ) -> None:
        self.root, self.api, self.demo = root, api, demo
        self.tray: TrayIcon = tray if tray is not None else create_tray()  # NullTray fora do Windows
        self._tray_tip: tuple | None = None  # último (texto, estado) enviado à bandeja
        self._tray_balloon_shown = False
        self._hidden_windows: list[tk.Misc] = []  # diálogos escondidos junto com a janela principal
        self._log_sink = log_sink
        self.calls_vm = CallsViewModel()
        self.accounts_vm = AccountsViewModel()
        self._poll_job: str | None = None
        self._closing = False
        self._log_window: LogWindow | None = None
        self._accounts_dialog: AccountsDialog | None = None

        root.title(APP_NAME + (" (demonstração)" if demo else ""))
        self._icons = theme.set_window_icon(root)
        app_settings = api.get_app_settings()
        chosen = app_settings.theme  # "system" | "light" | "dark" (Configurações)
        theme.apply(
            root, chosen if chosen in (theme.LIGHT, theme.DARK) else None,
            ui_font=app_settings.ui_font, digit_font=app_settings.digit_font,
        )  # fontes e estilos (ver ui/theme.py)
        px = theme.px
        root.minsize(px(440), px(620))  # a janela é redimensionável pelo usuário
        width, height = px(500), min(px(800), max(px(620), root.winfo_screenheight() - 100))
        root.geometry(f"{width}x{height}")
        self._build_menu()

        self.calls_panel = CallsPanel(root, self.calls_vm, api)  # só é empacotado durante chamadas
        self.status_bar = StatusBar(root, on_register=api.register)
        self.status_bar.pack(side="bottom", fill="x")
        ttk.Separator(root).pack(side="bottom", fill="x")
        self.tabs = PillTabs(root, on_select=self._on_pill_select)
        self.tabs.set_tabs([label for _key, label in TABS])
        self.tabs.pack(fill="x", padx=px(24), pady=(px(16), px(0)))
        self.notebook = ttk.Notebook(root, style="Hidden.TNotebook")  # fonte de verdade da aba; as abas nativas ficam ocultas
        self.notebook.pack(fill="both", expand=True, padx=0, pady=(0, 0))
        self.dialpad = DialpadView(
            self.notebook, on_call=self.place_call, on_dtmf=self._dtmf, on_volume=self._set_volume, on_mute=self._set_muted,
            levels=api.get_audio_levels(), audio_available=self._audio_available(),
        )
        self.history_view = HistoryView(
            self.notebook, api, on_call=self.place_call, on_add_contact=self._add_contact,
            get_accounts=lambda: self.accounts_vm.rows, on_status=self._status_message,
        )
        self.contacts_view = ContactsView(
            self.notebook, api, on_call=self.place_call, get_accounts=lambda: self.accounts_vm.rows,
            on_status=self._status_message,
        )
        self.notebook.add(self.dialpad, text="Discador")
        self.notebook.add(self.history_view, text="Histórico")
        self.notebook.add(self.contacts_view, text="Contatos")
        self.notebook.enable_traversal()  # Ctrl+Tab / Ctrl+Shift+Tab trocam de aba
        self.notebook.bind("<<NotebookTabChanged>>", self._on_notebook_tab, add="+")

        install_edit_shortcuts(root)
        root.bind("<Escape>", self._escape)
        root.bind("<Control-l>", lambda _e: self._focus_number())
        root.bind("<Control-n>", lambda _e: self._add_contact("", ""))
        root.bind("<Control-q>", lambda _e: self.quit_app())
        root.bind("<Control-comma>", lambda _e: self.open_settings())
        root.bind("<F10>", lambda _e: self.menubar.post(0))
        for i, view in enumerate((self.dialpad, self.history_view, self.contacts_view), start=1):
            root.bind(f"<Control-Key-{i}>", lambda _e, v=view: self._select_tab(v))
        root.protocol("WM_DELETE_WINDOW", self.request_close)
        self.reload_accounts()
        self.calls_vm.load(api.list_calls())
        self.calls_panel.refresh()
        self._sync_calls_panel()
        self.dialpad.focus_number()
        root.after_idle(self._fit_height)
        root.after_idle(self._update_minsize)
        self._poll_job = root.after(POLL_MS, self._poll)
        self._start_tray()

    def _audio_available(self) -> bool:
        try:
            return self.api.get_active_audio_backend() != "null"
        except Exception:
            return True

    def _refresh_audio_available(self) -> None:
        if not self._closing:
            self.dialpad.set_audio_available(self._audio_available())

    def _set_volume(self, direction: str, percent: int, commit: bool) -> None:
        try:
            self.api.set_volume(direction, percent, commit=commit)
        except Exception as exc:  # AccountError: valor recusado; a UI volta ao que a API tem
            self._status_message(str(exc))
            self.dialpad.resync_levels(self.api.get_audio_levels())

    def _set_muted(self, direction: str, on: bool) -> None:
        try:
            self.api.set_muted(direction, on)
        except Exception as exc:
            self._status_message(str(exc))
            self.dialpad.resync_levels(self.api.get_audio_levels())

    def _status_message(self, text: str) -> None:
        self.status_bar.show_message(text, 3.0)

    def _sync_calls_panel(self) -> None:
        """O painel de chamadas só ocupa espaço (acima das abas) enquanto há chamadas."""
        shown = bool(self.calls_panel.winfo_manager())
        if self.calls_vm.has_calls and not shown:
            self.calls_panel.pack(fill="x", before=self.tabs)
        elif not self.calls_vm.has_calls and shown:
            self.calls_panel.pack_forget()

    def _on_pill_select(self, index: int) -> None:
        if tab_for_index(index) is not None:
            self.notebook.select(index)

    def _on_notebook_tab(self, _event: tk.Event) -> None:
        try:
            self.tabs.select(self.notebook.index("current"))
        except tk.TclError:
            pass

    def apply_appearance(self) -> None:
        """Aplica ao vivo o tema e as fontes salvos nas Configurações (sem reabrir)."""
        s = self.api.get_app_settings()
        chosen = s.theme if s.theme in (theme.LIGHT, theme.DARK) else None
        if not theme.reapply(self.root, chosen, ui_font=s.ui_font, digit_font=s.digit_font):
            return
        self.dialpad.relayout()
        self.root.after_idle(self._update_minsize)
        self.root.after_idle(self._fit_height)

    def _withdrawn(self) -> bool:
        try:
            return self.root.state() == "withdrawn"
        except tk.TclError:
            return True

    def _update_minsize(self) -> None:
        """Altura mínima = a de 620 px de design ou o que o discador pede com as teclas no tamanho mínimo (volume e mudo
        ocupam ~90 px a mais); nunca passa da tela."""
        if self._withdrawn():
            return  # escondida (bandeja): as medidas não valem; show_window refaz
        try:
            self.root.update_idletasks()
            need = self.root.winfo_reqheight() - self.dialpad.shrinkable_height()
            cap = max(self.root.winfo_screenheight() - 80, theme.px(400))
            self.root.minsize(theme.px(440), min(max(theme.px(620), need), cap))
        except tk.TclError:
            pass

    def _fit_height(self) -> None:
        """Cresce a janela (nunca encolhe) em altura e largura quando o conteúdo pede mais, p. ex. fonte maior ou várias chamadas."""
        if self._withdrawn():
            return
        try:
            self.root.update_idletasks()
            width, height = self.root.winfo_width(), self.root.winfo_height()
            need_w, need_h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
            if need_w > width or need_h > height:
                cap = max(self.root.winfo_screenheight() - 80, 400)
                cap_w = max(self.root.winfo_screenwidth() - 40, 400)
                self.root.geometry(f"{min(max(width, need_w), cap_w)}x{min(max(height, need_h), cap)}")
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- menu
    def _build_menu(self) -> None:
        """Barra de menu própria (``MenuBar``): Arquivo, Contas e Ferramentas à esquerda; a logo à direita."""
        self.menubar = MenuBar(self.root)
        self.menubar.pack(side="top", fill="x")
        ttk.Separator(self.root).pack(side="top", fill="x")
        file_menu = self.menubar.add_menu("Arquivo", 0)
        file_menu.add_command(label="Sair", command=self.quit_app, accelerator="Ctrl+Q")
        accounts_menu = self.menubar.add_menu("Contas", 0)
        accounts_menu.add_command(label="Gerenciar contas...", command=self.open_accounts)
        accounts_menu.add_separator()
        accounts_menu.add_command(label="Registrar conta ativa", command=lambda: self.api.register(None))
        accounts_menu.add_command(label="Cancelar registro", command=lambda: self.api.unregister(None))
        accounts_menu.configure(postcommand=lambda: self._refresh_accounts_menu(accounts_menu))
        tools = self.menubar.add_menu("Ferramentas", 0)
        tools.add_command(label="Configurações...", command=self.open_settings, accelerator="Ctrl+,")
        tools.add_command(label="Log SIP", command=self.open_log)
        self.menubar.set_logo()

    def _refresh_accounts_menu(self, menu: tk.Menu) -> None:
        """Rótulos conforme o modo: registro único (só a conta ativa) ou todas as contas."""
        try:
            single = self.api.get_app_settings().single_registration
        except Exception:
            single = True
        register, unregister = ("Registrar conta ativa", "Cancelar registro") if single else (
            "Registrar todas as contas", "Cancelar registro de todas")
        menu.entryconfigure(2, label=register)
        menu.entryconfigure(3, label=unregister)

    # ---------------------------------------------------------------- ações
    def place_call(self, number: str, account_id: str | None = None) -> None:
        number = number.strip()
        if not number:
            return
        self.api.call(number, account_id)
        self.dialpad.set_number("")

    def _dtmf(self, digit: str) -> bool:
        active = self.calls_vm.active_connected
        if active is None:
            return False
        self.api.send_dtmf(active.call_id, digit)
        self.status_bar.show_message(f"Tom enviado: {digit}")
        return True

    def _escape(self, _event: tk.Event) -> None:
        active = self.calls_vm.active
        if active is not None:
            self.api.hangup(active.call_id)

    def _focus_number(self) -> None:
        self.notebook.select(self.dialpad)
        self.dialpad.focus_number()

    def _select_tab(self, view: tk.Misc) -> None:
        self.notebook.select(view)

    def _add_contact(self, number: str, name: str) -> None:
        self.notebook.select(self.contacts_view)
        self.contacts_view.add_contact(number, name)

    def open_accounts(self) -> None:
        if self._accounts_dialog is not None and self._accounts_dialog.winfo_exists():
            self._accounts_dialog.lift()
            return
        self._accounts_dialog = AccountsDialog(self.root, self.api, self.accounts_vm)

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.root, self.api, on_appearance_changed=self.apply_appearance)
        dialog.bind("<Destroy>", lambda e: self.root.after(300, self._refresh_audio_available) if e.widget is dialog else None, add="+")

    def open_log(self) -> None:
        if self._log_window is not None and self._log_window.winfo_exists():
            self._log_window.lift()
            return
        self._log_window = LogWindow(self.root, self.api)

    # ---------------------------------------------------------------- dados
    def reload_accounts(self) -> None:
        self.accounts_vm.load(self.api.list_accounts(), self.api.get_account_statuses())
        self._refresh_account_views()

    def _refresh_account_views(self) -> None:
        self.status_bar.set_rows(self.accounts_vm.rows)
        self._sync_tray()
        self.dialpad.set_accounts(self.accounts_vm.rows)
        if self._accounts_dialog is not None and self._accounts_dialog.winfo_exists():
            self._accounts_dialog.refresh()

    # ---------------------------------------------------------------- eventos
    def _poll(self) -> None:
        self._poll_job = None
        if self._closing:
            return
        for _ in range(MAX_EVENTS_PER_POLL):
            try:
                event = self.api.events.get_nowait()
            except queue.Empty:
                break
            try:
                self.dispatch(event)
            except Exception:  # um evento ruim nunca para a UI
                log.exception("Falha ao tratar o evento %r", event)
        if not self._closing:
            self._poll_job = self.root.after(POLL_MS, self._poll)

    def dispatch(self, event: object) -> None:
        if isinstance(event, (IncomingCall, CallStateChanged)):
            before = self.calls_vm.get(event.call_id)
            transferred_to = before.transfer_target if before is not None else ""
            self.calls_vm.apply(event)
            self.calls_panel.refresh()
            self._sync_calls_panel()
            if self.calls_vm.active_connected is None:
                self.dialpad.clear_echo()
            self._update_minsize()
            self._fit_height()
            self._sync_tray()
            if isinstance(event, IncomingCall):
                self._notify_incoming(event)
            elif event.state == CallState.ENDED and event.reason and event.end_reason is not None:
                if event.end_reason.value in ("FAILED", "BUSY", "REJECTED_REMOTE", "TIMEOUT", "NETWORK_ERROR"):
                    self.status_bar.show_message(f"Chamada para {event.remote_number}: {event.reason}")
            if isinstance(event, CallStateChanged) and event.state == CallState.ENDED and (
                event.end_reason is not None and event.end_reason.value == "TRANSFERRED"
            ):
                who = event.transfer_target or transferred_to or event.remote_number
                self.status_bar.show_message(f"Chamada transferida para {who}")
            if isinstance(event, CallStateChanged):
                self.accounts_vm_changed_by_calls()
        elif isinstance(event, TransferFailed):
            who = event.target or "o destino"
            why = event.reason or (str(event.code) if event.code else "sem detalhe")
            self.status_bar.show_message(f"Transferência para {who} falhou: {why}")
        elif isinstance(event, RegistrationChanged):
            if self.accounts_vm.apply(event):
                self._refresh_account_views()
        elif isinstance(event, AccountsChanged):
            self.reload_accounts()
            self.history_view.refresh_accounts()
            self.contacts_view.refresh()
        elif isinstance(event, HistoryChanged):
            self.history_view.refresh()
        elif isinstance(event, ContactsChanged):
            self.contacts_view.refresh()
        elif isinstance(event, AudioLevelsChanged):
            self.dialpad.set_levels(event.levels)
        elif isinstance(event, AudioFailure):
            self.status_bar.show_message(event.message)
        elif isinstance(event, LogLine):
            if self._log_sink is not None:
                self._log_sink.write(event.text)
            if self._log_window is not None and self._log_window.winfo_exists():
                self._log_window.handle_event(event)

    def accounts_vm_changed_by_calls(self) -> None:
        """Ponto de extensão: nada a refazer (``active_calls`` só aparece em diálogos que releem a API)."""

    def _notify_incoming(self, event: IncomingCall) -> None:
        try:
            self.root.bell()
        except tk.TclError:
            pass
        hidden = self._withdrawn()
        try:
            if hidden or self.root.state() == "iconic":
                self.show_window()
            else:
                self.root.lift()
        except tk.TclError:
            pass
        if hidden and self.tray.active:  # reserva: o Windows pode negar o foco; o balão avisa mesmo assim
            who = event.remote_name or event.remote_number or "número desconhecido"
            self.tray.balloon("Chamada recebida", who)

    # ---------------------------------------------------------------- bandeja
    def _start_tray(self) -> None:
        try:
            tip, state = self._tray_status()
            self.tray.start(self.root, on_show=self.show_window, on_quit=self.quit_app, tooltip=tip, icon_state=state)
            self._tray_tip = (tip, state)
        except Exception:
            log.exception("Falha ao iniciar a bandeja")

    def _tray_status(self):
        rows = self.accounts_vm.rows
        state = summarize(rows)
        incoming = sum(1 for i in self.calls_vm.rows if i.state == CallState.INCOMING)
        return tooltip_text(state, rows, incoming=incoming, in_call=len(self.calls_vm)), state

    def _sync_tray(self) -> None:
        """Atualiza a dica da bandeja (só se mudou); sem efeito quando não há bandeja."""
        if self._closing or not self.tray.active:
            return
        status = self._tray_status()
        if status != self._tray_tip:
            self._tray_tip = status
            self.tray.set_status(*status)

    def request_close(self) -> None:
        """X da janela: vai para a bandeja se ela existe e a opção está ligada; senão encerra."""
        try:
            to_tray = bool(self.api.get_app_settings().close_to_tray)
        except Exception:
            to_tray = True
        if self.tray.active and to_tray and not self._closing:
            self.hide_to_tray()
        else:
            self.quit_app()

    def hide_to_tray(self) -> None:
        """Esconde a janela e os diálogos abertos; o serviço continua registrado."""
        self._hidden_windows = []
        try:
            for child in self.root.winfo_children():
                if isinstance(child, tk.Toplevel) and child.state() == "normal":
                    child.withdraw()
                    self._hidden_windows.append(child)
            self.root.withdraw()
        except tk.TclError:
            return
        if not self._tray_balloon_shown and self.tray.active:
            self._tray_balloon_shown = True
            self.tray.balloon(APP_NAME, "O aplicativo continua em execução na bandeja.")

    def show_window(self) -> None:
        """Traz a janela (e os diálogos escondidos com ela) para a frente, vinda da bandeja ou minimizada."""
        if self._closing:
            return
        try:
            self.root.deiconify()
            for win in self._hidden_windows:
                try:
                    if win.winfo_exists():
                        win.deiconify()
                except tk.TclError:
                    pass
            self._hidden_windows = []
            self.root.lift()
            self.root.attributes("-topmost", True)  # foco no Windows: sobe, e volta ao normal logo depois
            self.root.after_idle(lambda: self._clear_topmost())
            self.root.focus_force()
            self.root.after_idle(self._update_minsize)
            self.root.after_idle(self._fit_height)
        except tk.TclError:
            pass

    def _clear_topmost(self) -> None:
        try:
            self.root.attributes("-topmost", False)
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- encerramento
    def quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except tk.TclError:
                pass
        try:
            self.tray.stop()
        except Exception:
            log.exception("Falha ao remover o ícone da bandeja")
        self.root.withdraw()  # a janela some antes; stop() pode bloquear até stop_timeout
        self.root.update_idletasks()
        try:
            self.api.stop()
        except Exception:
            log.exception("Falha ao parar o serviço")
        if self._log_sink is not None:
            self._log_sink.close()
        self.root.destroy()

    close = quit_app  # nome antigo (testes e chamadores externos)


def run(api, *, demo: bool = False, log_sink: LogSink | None = None) -> int:
    """Cria a janela, roda o mainloop e devolve o código de saída."""
    root = tk.Tk(className="softphone")  # WM_CLASS "Softphone": casa com StartupWMClass do .desktop
    app = SoftphoneApp(root, api, demo=demo, log_sink=log_sink)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        app.quit_app()
    return 0


def show_fatal(title: str, message: str) -> None:
    """Mensagem de erro de inicialização (ex.: banco novo demais)."""
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(title, message, parent=root)
        root.destroy()
    except tk.TclError:
        pass
