# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: rode a partir de microsip/ ->  pyinstaller --noconfirm --clean packaging/universal_simple_sip.spec
# Gera dist/UniversalSimpleSIP.exe (um arquivo). Com ONEDIR=1 gera a pasta dist/UniversalSimpleSIP/ (abre mais rápido).
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT = Path(SPECPATH).resolve().parent
ONEDIR = os.environ.get("ONEDIR") == "1"

datas = [(str(ROOT / "softphone" / "ui" / "assets"), "softphone/ui/assets")]
binaries = []
for pkg in ("_sounddevice_data",):          # PortAudio embutido na wheel do sounddevice (Windows)
    try:
        datas += collect_data_files(pkg)
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

hiddenimports = [
    "sounddevice", "keyring", "keyring.backends.Windows", "keyring.backends.fail",
    "win32ctypes.pywin32.pywintypes", "win32ctypes.pywin32.win32cred",
    "softphone.ui.tray_win32",
]

a = Analysis(
    [str(ROOT / "packaging" / "entry_windows.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["unittest", "tests", "numpy", "PIL"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe_kwargs = dict(
    name="UniversalSimpleSIP",
    debug=False,
    strip=False,
    upx=False,                  # UPX aumenta falsos positivos de antivírus
    console=False,              # aplicação gráfica, sem janela de console
    icon=str(ROOT / "packaging" / "app.ico"),
)
if ONEDIR:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **exe_kwargs)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="UniversalSimpleSIP")
else:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], **exe_kwargs)
