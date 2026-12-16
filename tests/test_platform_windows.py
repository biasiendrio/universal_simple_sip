"""Ramos específicos de Windows, exercitados no Linux simulando ``sys.platform`` (sem Windows real)."""

from __future__ import annotations

import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from softphone.config import paths
from softphone.ui import formatting, theme


class WindowsPathsTest(unittest.TestCase):
    def test_default_home_usa_appdata(self) -> None:
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"APPDATA": r"C:\Users\ana\AppData\Roaming"}):
            self.assertEqual(paths.default_home(), Path(r"C:\Users\ana\AppData\Roaming") / "UniversalSimpleSIP")

    def test_default_home_sem_appdata(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "APPDATA"}
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(paths.default_home(), Path.home() / "AppData" / "Roaming" / "UniversalSimpleSIP")

    def test_linux_continua_config(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(paths.default_home(), Path.home() / ".config" / "softphone")

    def test_softphone_home_tem_prioridade(self) -> None:
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"SOFTPHONE_HOME": "/tmp/xyz"}):
            self.assertEqual(paths.app_home(create=False), Path("/tmp/xyz"))


class WindowsUiTest(unittest.TestCase):
    def test_aviso_de_senha_nao_fala_em_0600(self) -> None:
        with mock.patch.object(sys, "platform", "win32"):
            first, _ = formatting.secret_warning("file", r"C:\x\secrets.json")
        self.assertNotIn("0600", first)
        self.assertIn("Windows", first)

    def test_aviso_de_senha_linux_mantem_0600(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            first, _ = formatting.secret_warning("file", "/x/secrets.json")
        self.assertIn("0600", first)

    def test_tema_windows_sem_winreg_cai_para_claro(self) -> None:
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(theme.detect_scheme(), theme.LIGHT)  # winreg não existe no Linux

    def test_fontes_embutidas_so_no_windows(self) -> None:
        with mock.patch.object(sys, "platform", "linux"):
            theme.load_bundled_fonts()  # não faz nada, não levanta
        with mock.patch.object(sys, "platform", "win32"):
            theme.load_bundled_fonts()  # sem ctypes.windll: engole o erro
        self.assertTrue(any((theme.ASSETS_DIR / "fonts").glob("UbuntuMono-*.ttf")))


class StdStreamsTest(unittest.TestCase):
    def test_streams_none_sao_substituidos(self) -> None:
        from softphone.__main__ import _ensure_std_streams

        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            _ensure_std_streams()
            print("não deve falhar")
            print("nem isto", file=sys.stderr)
            self.assertIsNotNone(sys.stdout)
            self.assertIsNotNone(sys.stderr)

    def test_streams_existentes_nao_mudam(self) -> None:
        from softphone.__main__ import _ensure_std_streams

        buf = io.StringIO()
        with mock.patch.object(sys, "stderr", buf):
            _ensure_std_streams()
            self.assertIs(sys.stderr, buf)


class SecondaryWindowStyleTest(unittest.TestCase):
    def _toplevel(self):
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("sem display")
        self.addCleanup(root.destroy)
        win = tk.Toplevel(root)
        return root, win

    def test_windows_nao_usa_transient_e_pode_redimensionar(self) -> None:
        root, win = self._toplevel()
        with mock.patch.object(sys, "platform", "win32"):
            theme.window_style(win, root, resizable=True)
        self.assertEqual(win.transient(), "")
        self.assertEqual(win.resizable(), (True, True))

    def test_linux_continua_transient(self) -> None:
        root, win = self._toplevel()
        with mock.patch.object(sys, "platform", "linux"):
            theme.window_style(win, root, resizable=True)
        self.assertNotEqual(win.transient(), "")
        self.assertEqual(win.resizable(), (True, True))


if __name__ == "__main__":
    unittest.main()
