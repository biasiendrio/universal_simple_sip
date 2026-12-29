"""Empacotamento Linux (.deb/.rpm) e release: sem docker e sem rede."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from softphone import __version__

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
SCRIPTS = ("stage_linux.sh", "build_deb.sh", "build_rpm.sh", "test_rpm.sh", "release.sh")
LINUX = sys.platform.startswith("linux")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@unittest.skipUnless(LINUX, "scripts de empacotamento são conferidos no Linux")
class ScriptsTest(unittest.TestCase):
    def test_sintaxe_e_permissao_de_execucao(self):
        for name in SCRIPTS:
            with self.subTest(script=name):
                script = PACKAGING / name
                self.assertTrue(os.access(script, os.X_OK), "sem permissão de execução")
                subprocess.run(["bash", "-n", str(script)], check=True)

    def test_arvore_comum_aos_pacotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "com espaço"
            subprocess.run(["bash", str(PACKAGING / "stage_linux.sh"), str(stage), "/onde/GPL"], check=True)
            for rel in (
                "usr/bin/softphone",
                "usr/lib/softphone-sip/softphone/__main__.py",
                "usr/share/applications/softphone-sip.desktop",
                "usr/share/icons/hicolor/48x48/apps/softphone-sip.png",
                "usr/share/doc/softphone-sip/UFL.txt",
                "usr/share/doc/softphone-sip/OFL-Inter.txt",
                "usr/share/doc/softphone-sip/OFL-JetBrainsMono.txt",
            ):
                self.assertTrue((stage / rel).is_file(), rel)
            self.assertTrue(os.access(stage / "usr/bin/softphone", os.X_OK))
            self.assertIn("/onde/GPL", _read(stage / "usr/share/doc/softphone-sip/copyright"))
            self.assertEqual([], list(stage.rglob("__pycache__")))
            self.assertEqual([], list(stage.rglob("*.pyc")))

    def test_ajuda_do_release(self):
        out = subprocess.run(
            ["bash", str(PACKAGING / "release.sh"), "--help"], check=True, capture_output=True, text=True
        ).stdout
        self.assertIn(".rpm", out)
        self.assertIn("--dry-run", out)
        self.assertIn("num único", out)
        self.assertNotIn("set -euo", out)

    def test_release_atualiza_os_nomes_no_readme(self):
        line = next(l for l in _read(PACKAGING / "release.sh").splitlines() if "README.md" in l and "sed -i -E" in l)
        expr = re.search(r'sed -i -E "(.*)" README\.md', line).group(1).replace("$VERSION", "9.8.7")
        expr = expr.replace("${VERSION}", "9.8.7")
        new = subprocess.run(
            ["sed", "-E", expr], input=_read(ROOT / "README.md"), check=True, capture_output=True, text=True
        ).stdout
        self.assertIn("softphone-sip_9.8.7_all.deb", new)
        self.assertEqual(2, new.count("softphone-sip-9.8.7-1.noarch.rpm"))
        self.assertNotIn(__version__, new)


class MetadadosTest(unittest.TestCase):
    def test_readme_usa_a_versao_atual(self):
        text = _read(ROOT / "README.md")
        self.assertIn(f"softphone-sip-{__version__}-1.noarch.rpm", text)
        self.assertIn("--allow-unsigned-rpm", text)

    def test_spec_do_rpm(self):
        text = _read(PACKAGING / "build_rpm.sh")
        for wanted in (
            "Release:    1\n",
            "AutoReqProv: no",
            "%global __os_install_post %{nil}",
            "%global debug_package %{nil}",
            "Requires:   python3 >= 3.10",
            "Requires:   (python3-tkinter or python3-tk)",
            "License:    GPL-3.0-only AND OFL-1.1 AND Ubuntu-font-1.0",
            "%license LICENSE",
        ):
            self.assertIn(wanted, text)
        self.assertNotIn("common-licenses", text)

    def test_scriptlets_do_rpm(self):
        text = _read(PACKAGING / "build_rpm.sh")
        spec = text[text.index("%posttrans\n"):text.index("\nEOF\n")]
        preun = spec[spec.index("%preun"):spec.index("%postun")]
        self.assertIn(r"if [ \$1 -eq 0 ]; then", preun)  # upgrade não apaga os .pyc recém-compilados
        self.assertNotIn("find ", spec)  # instalação mínima pode não ter findutils

    def test_ci_gera_testa_e_publica_o_rpm(self):
        text = _read(ROOT / ".github" / "workflows" / "build.yml")
        job = text[text.index("\n  linux-rpm:"):text.index("\n  release:")]
        self.assertLess(job.index("build_rpm.sh"), job.index("test_rpm.sh"))
        self.assertLess(job.index("test_rpm.sh"), job.index("upload-artifact"))
        self.assertIn("needs: [windows-exe, linux-deb, linux-rpm]", text)
        self.assertIn("needs.linux-rpm.result == 'success'", text)


if __name__ == "__main__":
    unittest.main()
