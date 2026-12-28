"""Lógica do ``WinTray`` com um ``api32`` falso: roda em Linux, sem ctypes nem Windows."""

from __future__ import annotations

import unittest
from unittest import mock

from softphone.ui import tray_win32 as tw
from softphone.ui.tray import TrayState


class FakeRoot:
    def __init__(self):
        self.pending = []

    def after(self, ms, fn):
        self.pending.append(fn)

    def run(self):
        todo, self.pending = self.pending, []
        for fn in todo:
            fn()


class FakeApi32:
    def __init__(self, add_ok=True, menu_cmd=0):
        self.calls = []
        self.add_ok = add_ok
        self.menu_cmd = menu_cmd
        self.metric = 16
        self.wndproc = None

    def register_class(self, wndproc):
        self.wndproc = wndproc
        self.calls.append(("register_class",))
        return True

    def create_window(self):
        return 0xABCDEF0123  # > 32 bits de propósito

    def register_window_message(self, name):
        return 0xC123

    def allow_message(self, hwnd, msg):
        self.calls.append(("allow", msg))

    def small_icon_size(self):
        return self.metric

    def create_icon(self, png, size):
        self.calls.append(("icon", size, bool(png)))
        return 0x7000

    def notify(self, message, data):
        self.calls.append(("notify", message, data))
        return self.add_ok if message == tw.NIM_ADD else True

    def get_cursor_pos(self):
        return (7, 8)

    def show_menu(self, hwnd, items, x, y):
        self.calls.append(("menu", hwnd, tuple(items), x, y))
        return self.menu_cmd

    def def_window_proc(self, hwnd, msg, wparam, lparam):
        return -99

    def destroy_icon(self, h):
        self.calls.append(("destroy_icon", h))

    def destroy_window(self, h):
        self.calls.append(("destroy_window", h))

    def unregister_class(self):
        self.calls.append(("unregister_class",))

    def notifies(self, message):
        return [c[2] for c in self.calls if c[0] == "notify" and c[1] == message]


class WinTrayTest(unittest.TestCase):
    def make(self, **kw):
        self.api = FakeApi32(**kw)
        self.root = FakeRoot()
        self.shown, self.quit = [], []
        self.tray = tw.WinTray(self.api)
        self.addCleanup(self.tray.stop)
        ok = self.tray.start(
            self.root, on_show=lambda: self.shown.append(1), on_quit=lambda: self.quit.append(1), tooltip="dica")
        return ok

    def msg(self, event, wparam=0):
        return self.tray._wndproc(0xABCDEF0123, tw.CALLBACK_MSG, wparam, event)

    def test_start_adds_icon_and_sets_version(self):
        self.assertTrue(self.make())
        self.assertTrue(self.tray.active)
        add = self.api.notifies(tw.NIM_ADD)[0]
        self.assertEqual((add["hwnd"], add["hicon"], add["tip"]), (0xABCDEF0123, 0x7000, "dica"))
        self.assertTrue(add["flags"] & tw.NIF_MESSAGE and add["flags"] & tw.NIF_ICON and add["flags"] & tw.NIF_TIP)
        self.assertEqual(self.api.notifies(tw.NIM_SETVERSION)[0]["version"], 4)

    def test_failed_add_returns_false_and_cleans_up(self):
        self.assertFalse(self.make(add_ok=False))
        self.assertFalse(self.tray.active)
        names = [c[0] for c in self.api.calls]
        self.assertIn("destroy_window", names)
        self.assertIn("unregister_class", names)

    def test_left_click_shows_via_after(self):
        self.make()
        for event in (tw.NIN_SELECT, tw.NIN_KEYSELECT, tw.WM_LBUTTONUP):
            self.assertEqual(self.msg(event), 0)
        self.assertEqual(self.shown, [])  # só na próxima volta do Tk
        self.root.run()
        self.assertEqual(len(self.shown), 3)

    def test_context_menu_uses_signed_coordinates(self):
        self.make()
        wparam = (-5 & 0xFFFF) | (300 << 16)
        self.msg(tw.WM_CONTEXTMENU, wparam)
        menu = [c for c in self.api.calls if c[0] == "menu"][0]
        self.assertEqual((menu[3], menu[4]), (-5, 300))
        self.assertEqual([i[1] for i in menu[2] if i], ["Abrir", "Sair"])

    def test_legacy_right_click_uses_cursor_pos(self):
        self.make()
        self.msg(tw.WM_RBUTTONUP)
        menu = [c for c in self.api.calls if c[0] == "menu"][0]
        self.assertEqual((menu[3], menu[4]), (7, 8))

    def test_menu_commands(self):
        self.make(menu_cmd=tw.MENU_QUIT)
        self.msg(tw.WM_CONTEXTMENU)
        self.root.run()
        self.assertEqual((self.quit, self.shown), ([1], []))
        self.api.menu_cmd = tw.MENU_SHOW
        self.msg(tw.WM_CONTEXTMENU)
        self.root.run()
        self.assertEqual((self.quit, self.shown), ([1], [1]))
        self.api.menu_cmd = 0  # clicou fora
        self.msg(tw.WM_CONTEXTMENU)
        self.root.run()
        self.assertEqual((self.quit, self.shown), ([1], [1]))

    def test_taskbar_created_readds_icon(self):
        self.make()
        n = len(self.api.notifies(tw.NIM_ADD))
        self.assertEqual(self.tray._wndproc(1, 0xC123, 0, 0), 0)
        self.assertEqual(len(self.api.notifies(tw.NIM_ADD)), n + 1)
        self.assertEqual(len(self.api.notifies(tw.NIM_SETVERSION)), 2)

    def test_end_session(self):
        self.make()
        self.assertEqual(self.tray._wndproc(1, tw.WM_QUERYENDSESSION, 0, 0), 1)
        self.tray._wndproc(1, tw.WM_ENDSESSION, 0, 0)  # sessão não termina de fato
        self.assertEqual(self.quit, [])
        self.tray._wndproc(1, tw.WM_ENDSESSION, 1, 0)
        self.assertEqual(self.quit, [1])

    def test_unknown_message_goes_to_default_proc(self):
        self.make()
        self.assertEqual(self.tray._wndproc(1, 0x1234, 0, 0), -99)
        self.assertEqual(self.msg(0x9999), -99)

    def test_stop_is_idempotent(self):
        self.make()
        self.tray.stop()
        self.tray.stop()
        self.assertFalse(self.tray.active)
        self.assertEqual(len(self.api.notifies(tw.NIM_DELETE)), 1)
        self.assertEqual([c[0] for c in self.api.calls].count("destroy_window"), 1)
        self.tray.set_status("x")  # depois de parar: no-op
        self.assertEqual(len(self.api.notifies(tw.NIM_MODIFY)), 0)

    def test_callback_exception_does_not_propagate(self):
        self.api = FakeApi32()
        self.root = FakeRoot()

        def boom():
            raise RuntimeError("falha")

        t = tw.WinTray(self.api)
        self.addCleanup(t.stop)
        t.start(self.root, on_show=boom, on_quit=boom, tooltip="x")
        t._wndproc(1, tw.CALLBACK_MSG, 0, tw.NIN_SELECT)
        self.root.run()  # não levanta
        with mock.patch.object(t, "_popup_menu", side_effect=RuntimeError("x")):
            self.assertEqual(t._wndproc(1, tw.CALLBACK_MSG, 0, tw.WM_CONTEXTMENU), -99)

    def test_set_status_and_balloon(self):
        self.make()
        self.tray.set_status("y" * 300, TrayState.REGISTERED)
        mod = self.api.notifies(tw.NIM_MODIFY)[-1]
        self.assertEqual(len(mod["tip"]), 127)
        self.tray.balloon("t" * 100, "m" * 400)
        b = self.api.notifies(tw.NIM_MODIFY)[-1]
        self.assertEqual((len(b["info_title"]), len(b["info"])), (63, 255))
        self.assertTrue(b["flags"] & tw.NIF_INFO)


class PureFunctionsTest(unittest.TestCase):
    def test_pick_icon_size(self):
        self.assertEqual(tw.pick_icon_size(16), 16)
        self.assertEqual(tw.pick_icon_size(20), 24)
        self.assertEqual(tw.pick_icon_size(40), 48)
        self.assertEqual(tw.pick_icon_size(0), 16)
        self.assertEqual(tw.pick_icon_size(-3), 16)
        self.assertEqual(tw.pick_icon_size(999), max(tw.LOGO_SIZES))

    def test_build_icon_data_truncates(self):
        d = tw.build_icon_data(1, 2, "a" * 500, flags=3, info="i" * 500, info_title="t" * 500)
        self.assertEqual((len(d["tip"]), len(d["info"]), len(d["info_title"])), (127, 255, 63))

    def test_dispatch_message(self):
        d = tw.dispatch_message
        self.assertEqual(d(tw.CALLBACK_MSG, 0, tw.NIN_SELECT), ("show",))
        self.assertEqual(d(tw.CALLBACK_MSG, 0, tw.NIN_SELECT | (1 << 16)), ("show",))  # HIWORD = id do ícone
        self.assertEqual(d(tw.CALLBACK_MSG, 0, 0x999), ("default",))
        self.assertEqual(d(0xC001, 0, 0, taskbar_msg=0xC001), ("recreate",))
        self.assertEqual(d(0xC001, 0, 0, taskbar_msg=0), ("default",))

    def test_win32api_refuses_non_windows(self):
        with mock.patch.object(tw.sys, "platform", "linux"):
            with self.assertRaises(RuntimeError):
                tw.Win32Api()

    def test_start_without_windows_returns_false(self):
        with mock.patch.object(tw.sys, "platform", "linux"):
            t = tw.WinTray()
            self.assertFalse(t.start(FakeRoot(), on_show=lambda: None, on_quit=lambda: None, tooltip="x"))
        self.assertFalse(t.active)
        t.stop()


if __name__ == "__main__":
    unittest.main()
