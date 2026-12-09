"""Ramos específicos de macOS, exercitados no Linux simulando ``sys.platform`` (sem Mac real)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from softphone.config import paths
from softphone.ui import theme


class MacPathsTest(unittest.TestCase):
    def test_default_home_usa_application_support(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(
                paths.default_home(), Path.home() / "Library" / "Application Support" / "UniversalSimpleSIP"
            )

    def test_softphone_home_tem_prioridade(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(os.environ, {"SOFTPHONE_HOME": "/tmp/xyz"}):
            self.assertEqual(paths.app_home(create=False), Path("/tmp/xyz"))


class MacThemeTest(unittest.TestCase):
    @staticmethod
    def _run(returncode: int, stdout: str):
        return lambda *a, **k: subprocess.CompletedProcess(a, returncode, stdout=stdout, stderr="")

    def test_escuro(self) -> None:
        self.assertEqual(theme._macos_scheme(self._run(0, "Dark\n")), theme.DARK)

    def test_claro_o_comando_falha(self) -> None:
        self.assertEqual(theme._macos_scheme(self._run(1, "")), theme.LIGHT)

    def test_sem_o_comando_cai_para_claro(self) -> None:
        def boom(*a, **k):
            raise FileNotFoundError("defaults")

        self.assertEqual(theme._macos_scheme(boom), theme.LIGHT)

    def test_detect_scheme_usa_defaults_no_mac(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(theme, "_macos_scheme", return_value=theme.DARK):
            env = {k: v for k, v in os.environ.items() if k != "SOFTPHONE_THEME"}
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(theme.detect_scheme(), theme.DARK)

    def test_softphone_theme_vence_no_mac(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(os.environ, {"SOFTPHONE_THEME": "light"}):
            self.assertEqual(theme.detect_scheme(), theme.LIGHT)

    def test_fontes_embutidas_no_mac_nao_levantam(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"):
            theme.load_bundled_fonts()  # sem CoreFoundation no Linux: engole o erro


if __name__ == "__main__":
    unittest.main()
