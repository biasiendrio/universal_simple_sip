"""Bandeja do Windows via ctypes (Shell_NotifyIconW), sem dependências. Único módulo com Win32.

* ``WinTray`` guarda a lógica (mapeamento de mensagens, menu, recriação do ícone) e fala com o Windows só por um objeto
  ``api32`` injetável; os testes usam um falso e rodam em Linux.
* ``Win32Api`` é o único código que toca ``ctypes``/DLLs. Ele só é construído no Windows e usa DLLs privadas
  (``WinDLL``), nunca ``ctypes.windll``. TODAS as funções têm ``argtypes``/``restype``: sem isso, handles de 64 bits
  são truncados para 32 e o app quebra de forma intermitente.
* A janela oculta e o ``WndProc`` ficam na própria thread do Tk (o mainloop do Tk despacha as mensagens do Windows);
  nenhuma thread nova. Toda ação volta ao app por ``root.after(0, ...)``.
"""

from __future__ import annotations

import atexit
import logging
import sys
from typing import Any, Callable

from softphone import APP_NAME
from softphone.ui import theme
from softphone.ui.menubar import LOGO_SIZES, pick_logo_size
from softphone.ui.tray import TrayIcon, TrayState

log = logging.getLogger(__name__)

# Shell_NotifyIcon
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 0x1, 0x2, 0x4, 0x10, 0x80
NIIF_INFO = 0x1
NOTIFYICON_VERSION_4 = 4
# mensagens
WM_NULL, WM_QUERYENDSESSION, WM_ENDSESSION, WM_CONTEXTMENU = 0x0, 0x11, 0x16, 0x7B
WM_LBUTTONUP, WM_RBUTTONUP = 0x202, 0x205
WM_USER, WM_APP = 0x400, 0x8000
NIN_SELECT, NIN_KEYSELECT = WM_USER + 0, WM_USER + 1
CALLBACK_MSG = WM_APP + 1
MSGFLT_ALLOW = 1
# menu e janela
MENU_SHOW, MENU_QUIT = 1, 2
MENU_ITEMS: tuple[tuple[int, str] | None, ...] = ((MENU_SHOW, "Abrir"), None, (MENU_QUIT, "Sair"))
SM_CXSMICON = 49
TIP_MAX, INFO_MAX, INFO_TITLE_MAX = 127, 255, 63
CLASS_NAME = "UniversalSimpleSIPTray"
TASKBAR_CREATED = "TaskbarCreated"
ICON_ID = 1


def pick_icon_size(metric: int, available: tuple[int, ...] = LOGO_SIZES) -> int:
    """Lado do ícone a carregar para ``GetSystemMetrics(SM_CXSMICON)`` (16 se o valor for inválido)."""
    return pick_logo_size(metric if metric and metric > 0 else 16, available)


def _signed16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


def dispatch_message(msg: int, wparam: int, lparam: int, callback_msg: int = CALLBACK_MSG, taskbar_msg: int = 0) -> tuple:
    """Mensagem da janela oculta -> ação pura: ``("show",)``, ``("menu", (x, y) | None)``, ``("recreate",)``,
    ``("query_end",)``, ``("end_session",)`` ou ``("default",)``."""
    if taskbar_msg and msg == taskbar_msg:
        return ("recreate",)
    if msg == WM_QUERYENDSESSION:
        return ("query_end",)
    if msg == WM_ENDSESSION:
        return ("end_session",) if wparam else ("default",)
    if msg == callback_msg:
        event = lparam & 0xFFFF  # NOTIFYICON_VERSION_4: LOWORD(lParam) é o evento
        if event in (NIN_SELECT, NIN_KEYSELECT, WM_LBUTTONUP):
            return ("show",)
        if event == WM_CONTEXTMENU:
            return ("menu", (_signed16(wparam), _signed16(wparam >> 16)))
        if event == WM_RBUTTONUP:
            return ("menu", None)  # reserva (sem SETVERSION): o chamador usa GetCursorPos
        return ("default",)
    return ("default",)


def build_icon_data(
    hwnd: int, hicon: int, tip: str, *, flags: int, callback_msg: int = CALLBACK_MSG, uid: int = ICON_ID,
    info_title: str = "", info: str = "", version: int = 0,
) -> dict[str, Any]:
    """Campos do NOTIFYICONDATAW já cortados nos limites do Windows (dica 127, balão 255, título 63)."""
    return {
        "hwnd": hwnd, "uid": uid, "flags": flags, "callback_msg": callback_msg, "hicon": hicon or 0,
        "tip": (tip or "")[:TIP_MAX], "info": (info or "")[:INFO_MAX], "info_title": (info_title or "")[:INFO_TITLE_MAX],
        "info_flags": NIIF_INFO if info else 0, "version": version,
    }


class WinTray(TrayIcon):
    def __init__(self, api32: Any = None) -> None:
        self._api = api32
        self.active = False
        self._root: Any = None
        self._on_show: Callable[[], None] | None = None
        self._on_quit: Callable[[], None] | None = None
        self._hwnd = 0
        self._hicon = 0
        self._tooltip = APP_NAME
        self._taskbar_msg = 0
        self._menu_open = False

    # ---------------------------------------------------------------- ciclo de vida
    def start(self, root, *, on_show, on_quit, tooltip, icon_state=TrayState.NONE) -> bool:
        if self.active:
            return True
        try:
            if self._api is None:
                self._api = Win32Api()
            api = self._api
            self._root, self._on_show, self._on_quit = root, on_show, on_quit
            self._tooltip = tooltip or APP_NAME
            if not api.register_class(self._wndproc):
                raise OSError("RegisterClassEx falhou")
            self._hwnd = api.create_window()
            if not self._hwnd:
                raise OSError("CreateWindowEx falhou")
            self._taskbar_msg = api.register_window_message(TASKBAR_CREATED)
            try:
                api.allow_message(self._hwnd, self._taskbar_msg)
            except Exception:
                log.debug("ChangeWindowMessageFilterEx indisponível", exc_info=True)
            self._hicon = self._load_icon()
            if not self._add_icon():
                raise OSError("Shell_NotifyIcon(NIM_ADD) falhou")
        except Exception:
            log.warning("Ícone da bandeja indisponível", exc_info=True)
            self._cleanup()
            return False
        self.active = True
        atexit.register(self.stop)
        return True

    def stop(self) -> None:
        if not self.active and not self._hwnd:
            return
        self.active = False
        try:
            atexit.unregister(self.stop)
        except Exception:
            pass
        self._cleanup()

    def _cleanup(self) -> None:
        api = self._api
        if api is None:
            return
        steps = [
            (self._hwnd, lambda: api.notify(NIM_DELETE, build_icon_data(self._hwnd, self._hicon, "", flags=0))),
            (self._hicon, lambda: api.destroy_icon(self._hicon)),
            (self._hwnd, lambda: api.destroy_window(self._hwnd)),
            (True, api.unregister_class),
        ]
        for needed, step in steps:
            if not needed:
                continue
            try:
                step()
            except Exception:
                log.debug("Falha ao limpar a bandeja", exc_info=True)
        self._hwnd = self._hicon = 0

    # ---------------------------------------------------------------- ícone
    def _load_icon(self) -> int:
        size = pick_icon_size(self._api.small_icon_size())
        try:
            data = (theme.ASSETS_DIR / f"icon-{size}.png").read_bytes()
        except OSError:
            data = b""
        return self._api.create_icon(data, size) or 0

    def _add_icon(self) -> bool:
        flags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP
        ok = self._api.notify(NIM_ADD, build_icon_data(self._hwnd, self._hicon, self._tooltip, flags=flags))
        if not ok:
            return False
        try:  # se falhar, o Windows manda as mensagens antigas (WM_LBUTTONUP/WM_RBUTTONUP), também tratadas
            self._api.notify(NIM_SETVERSION, build_icon_data(
                self._hwnd, self._hicon, "", flags=0, version=NOTIFYICON_VERSION_4))
        except Exception:
            log.debug("NIM_SETVERSION falhou", exc_info=True)
        return True

    def set_status(self, tooltip: str, state: TrayState = TrayState.NONE) -> None:
        self._tooltip = tooltip or APP_NAME
        if not self.active:
            return
        try:
            self._api.notify(NIM_MODIFY, build_icon_data(
                self._hwnd, self._hicon, self._tooltip, flags=NIF_TIP | NIF_SHOWTIP))
        except Exception:
            log.debug("Falha ao atualizar a dica da bandeja", exc_info=True)

    def balloon(self, title: str, text: str) -> None:
        if not self.active:
            return
        try:
            self._api.notify(NIM_MODIFY, build_icon_data(
                self._hwnd, self._hicon, self._tooltip, flags=NIF_INFO, info_title=title, info=text))
        except Exception:
            log.debug("Falha ao mostrar o balão", exc_info=True)

    # ---------------------------------------------------------------- mensagens
    def _later(self, fn: Callable[[], None] | None) -> None:
        """Roda ``fn`` na próxima volta do Tk, sem deixar exceção voltar ao WndProc."""
        if fn is None:
            return

        def run() -> None:
            try:
                fn()
            except Exception:
                log.exception("Falha ao tratar a ação da bandeja")

        try:
            self._root.after(0, run)
        except Exception:
            log.debug("Tk indisponível para a ação da bandeja", exc_info=True)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        """WndProc da janela oculta; roda na thread do Tk e nunca levanta exceção."""
        api = self._api
        try:
            action = dispatch_message(msg, wparam or 0, lparam or 0, CALLBACK_MSG, self._taskbar_msg)
            kind = action[0]
            if kind == "show":
                self._later(self._on_show)
                return 0
            if kind == "menu":
                self._popup_menu(hwnd, action[1])
                return 0
            if kind == "recreate":
                if self.active:
                    self._add_icon()
                return 0
            if kind == "query_end":
                return 1
            if kind == "end_session":
                if self._on_quit is not None:
                    self._on_quit()  # direto: o processo pode ser encerrado logo após o retorno
                return 0
        except Exception:
            log.exception("Falha no WndProc da bandeja")
        try:
            return api.def_window_proc(hwnd, msg, wparam, lparam)
        except Exception:
            return 0

    def _popup_menu(self, hwnd: int, pos: tuple[int, int] | None) -> None:
        if self._menu_open:
            return
        self._menu_open = True
        try:
            x, y = pos if pos is not None else self._api.get_cursor_pos()
            cmd = self._api.show_menu(hwnd or self._hwnd, MENU_ITEMS, x, y)
        finally:
            self._menu_open = False
        if cmd == MENU_SHOW:
            self._later(self._on_show)
        elif cmd == MENU_QUIT:
            self._later(self._on_quit)


class Win32Api:
    """Chamadas Win32 reais. Só no Windows; ``argtypes``/``restype`` de tudo (ponteiros de 64 bits)."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32Api só existe no Windows")
        import ctypes

        self._ct = c = ctypes
        user32 = c.WinDLL("user32", use_last_error=True)
        kernel32 = c.WinDLL("kernel32", use_last_error=True)
        shell32 = c.WinDLL("shell32", use_last_error=True)
        self._user32 = user32
        P, UINT, INT = c.c_void_p, c.c_uint, c.c_int
        WPARAM, LPARAM, LRESULT = c.c_size_t, c.c_ssize_t, c.c_ssize_t
        self._WNDPROC = c.WINFUNCTYPE(LRESULT, P, UINT, WPARAM, LPARAM)

        class POINT(c.Structure):
            _fields_ = [("x", c.c_long), ("y", c.c_long)]

        class WNDCLASSEXW(c.Structure):
            pass

        WNDCLASSEXW._fields_ = [
            ("cbSize", UINT), ("style", UINT), ("lpfnWndProc", self._WNDPROC), ("cbClsExtra", INT), ("cbWndExtra", INT),
            ("hInstance", P), ("hIcon", P), ("hCursor", P), ("hbrBackground", P), ("lpszMenuName", c.c_wchar_p),
            ("lpszClassName", c.c_wchar_p), ("hIconSm", P),
        ]

        class GUID(c.Structure):
            _fields_ = [("Data1", c.c_uint32), ("Data2", c.c_uint16), ("Data3", c.c_uint16), ("Data4", c.c_ubyte * 8)]

        class NOTIFYICONDATAW(c.Structure):
            _fields_ = [
                ("cbSize", c.c_uint32), ("hWnd", P), ("uID", UINT), ("uFlags", UINT), ("uCallbackMessage", UINT),
                ("hIcon", P), ("szTip", c.c_wchar * 128), ("dwState", c.c_uint32), ("dwStateMask", c.c_uint32),
                ("szInfo", c.c_wchar * 256), ("uVersion", UINT), ("szInfoTitle", c.c_wchar * 64),
                ("dwInfoFlags", c.c_uint32), ("guidItem", GUID), ("hBalloonIcon", P),
            ]

        self._POINT, self._WNDCLASSEXW, self._NID = POINT, WNDCLASSEXW, NOTIFYICONDATAW

        def sig(fn: Any, restype: Any, *argtypes: Any) -> None:
            fn.restype, fn.argtypes = restype, list(argtypes)

        sig(user32.RegisterClassExW, c.c_ushort, c.POINTER(WNDCLASSEXW))
        sig(user32.UnregisterClassW, INT, c.c_wchar_p, P)
        sig(user32.CreateWindowExW, P, c.c_uint32, c.c_wchar_p, c.c_wchar_p, c.c_uint32, INT, INT, INT, INT, P, P, P, P)
        sig(user32.DestroyWindow, INT, P)
        sig(user32.DefWindowProcW, LRESULT, P, UINT, WPARAM, LPARAM)
        sig(user32.RegisterWindowMessageW, UINT, c.c_wchar_p)
        sig(user32.ChangeWindowMessageFilterEx, INT, P, UINT, UINT, P)
        sig(user32.GetSystemMetrics, INT, INT)
        sig(user32.CreateIconFromResourceEx, P, c.c_char_p, c.c_uint32, INT, c.c_uint32, INT, INT, UINT)
        sig(user32.LoadIconW, P, P, P)
        sig(user32.DestroyIcon, INT, P)
        sig(user32.CreatePopupMenu, P)
        sig(user32.AppendMenuW, INT, P, UINT, c.c_size_t, c.c_wchar_p)
        sig(user32.DestroyMenu, INT, P)
        sig(user32.TrackPopupMenu, INT, P, UINT, INT, INT, INT, P, P)
        sig(user32.SetForegroundWindow, INT, P)
        sig(user32.PostMessageW, INT, P, UINT, WPARAM, LPARAM)
        sig(user32.GetCursorPos, INT, c.POINTER(POINT))
        sig(kernel32.GetModuleHandleW, P, c.c_wchar_p)
        sig(shell32.Shell_NotifyIconW, INT, c.c_uint32, c.POINTER(NOTIFYICONDATAW))
        self._kernel32, self._shell32 = kernel32, shell32
        self._hinstance = kernel32.GetModuleHandleW(None)
        self._wndproc_ref: Any = None  # sem esta referência o coletor libera o callback e o app cai

    def register_class(self, wndproc: Callable[[int, int, int, int], int]) -> bool:
        def thunk(hwnd, msg, wparam, lparam):
            try:
                return int(wndproc(hwnd or 0, msg, wparam or 0, lparam or 0))
            except Exception:
                return 0

        self._wndproc_ref = self._WNDPROC(thunk)
        wc = self._WNDCLASSEXW()
        wc.cbSize = self._ct.sizeof(self._WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = self._hinstance
        wc.lpszClassName = CLASS_NAME
        return bool(self._user32.RegisterClassExW(self._ct.byref(wc)))

    def create_window(self) -> int:
        WS_POPUP, WS_EX_TOOLWINDOW = 0x80000000, 0x80  # janela de topo oculta (não message-only: recebe TaskbarCreated)
        return int(self._user32.CreateWindowExW(
            WS_EX_TOOLWINDOW, CLASS_NAME, APP_NAME, WS_POPUP, 0, 0, 0, 0, None, None, self._hinstance, None) or 0)

    def register_window_message(self, name: str) -> int:
        return int(self._user32.RegisterWindowMessageW(name))

    def allow_message(self, hwnd: int, msg: int) -> None:
        if msg:
            self._user32.ChangeWindowMessageFilterEx(hwnd, msg, MSGFLT_ALLOW, None)

    def small_icon_size(self) -> int:
        return int(self._user32.GetSystemMetrics(SM_CXSMICON))

    def create_icon(self, png: bytes, size: int) -> int:
        h = 0
        if png:
            h = self._user32.CreateIconFromResourceEx(png, len(png), 1, 0x00030000, size, size, 0)
        if not h:
            h = self._user32.LoadIconW(None, self._ct.c_void_p(32512))  # IDI_APPLICATION
        return int(h or 0)

    def notify(self, message: int, d: dict[str, Any]) -> bool:
        nid = self._NID()
        nid.cbSize = self._ct.sizeof(self._NID)
        nid.hWnd, nid.uID, nid.uFlags = d["hwnd"] or None, d["uid"], d["flags"]
        nid.uCallbackMessage, nid.hIcon = d["callback_msg"], d["hicon"] or None
        nid.szTip, nid.szInfo, nid.szInfoTitle = d["tip"], d["info"], d["info_title"]
        nid.dwInfoFlags = d["info_flags"]
        nid.uVersion = d["version"]
        return bool(self._shell32.Shell_NotifyIconW(message, self._ct.byref(nid)))

    def get_cursor_pos(self) -> tuple[int, int]:
        pt = self._POINT()
        self._user32.GetCursorPos(self._ct.byref(pt))
        return int(pt.x), int(pt.y)

    def show_menu(self, hwnd: int, items, x: int, y: int) -> int:
        u = self._user32
        menu = u.CreatePopupMenu()
        if not menu:
            return 0
        try:
            for item in items:
                if item is None:
                    u.AppendMenuW(menu, 0x800, 0, None)  # MF_SEPARATOR
                else:
                    u.AppendMenuW(menu, 0, item[0], item[1])  # MF_STRING
            u.SetForegroundWindow(hwnd)  # sem isto o menu não fecha ao clicar fora
            # TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_RETURNCMD
            cmd = int(u.TrackPopupMenu(menu, 0x20 | 0x2 | 0x100, x, y, 0, hwnd, None))
            u.PostMessageW(hwnd, WM_NULL, 0, 0)
            return cmd
        finally:
            u.DestroyMenu(menu)

    def def_window_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        return int(self._user32.DefWindowProcW(hwnd or None, msg, wparam, lparam))

    def destroy_icon(self, hicon: int) -> None:
        self._user32.DestroyIcon(hicon)

    def destroy_window(self, hwnd: int) -> None:
        self._user32.DestroyWindow(hwnd)

    def unregister_class(self) -> None:
        self._user32.UnregisterClassW(CLASS_NAME, self._hinstance)
