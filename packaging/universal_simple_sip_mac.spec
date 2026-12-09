# -*- mode: python ; coding: utf-8 -*-
# PyInstaller (macOS): rode a partir de microsip/ -> pyinstaller --noconfirm --clean packaging/universal_simple_sip_mac.spec
# Gera dist/UniversalSimpleSIP.app. Normalmente chamado por packaging/build_mac.sh (que também monta o .dmg).
# TARGET_ARCH=universal2 só funciona com o Python universal2 do python.org; o padrão é a arquitetura do próprio Mac.
import os
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

ROOT = Path(SPECPATH).resolve().parent
VERSION = re.search(r'__version__ = "(.*)"', (ROOT / "softphone" / "__init__.py").read_text()).group(1)
ICON = ROOT / "build" / "app.icns"

datas = [(str(ROOT / "softphone" / "ui" / "assets"), "softphone/ui/assets")]
binaries = []
for pkg in ("_sounddevice_data",):          # PortAudio embutido na wheel do sounddevice
    try:
        datas += collect_data_files(pkg)
        binaries += collect_dynamic_libs(pkg)
    except Exception:
        pass

a = Analysis(
    [str(ROOT / "packaging" / "entry_windows.py")],   # o ponto de entrada é o mesmo (python -m softphone)
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=["sounddevice", "keyring", "keyring.backends.macOS", "keyring.backends.fail"],
    excludes=["unittest", "tests", "numpy", "PIL"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="UniversalSimpleSIP",
    debug=False, strip=False, upx=False, console=False,
    target_arch=os.environ.get("TARGET_ARCH") or None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="UniversalSimpleSIP")
app = BUNDLE(
    coll,
    name="UniversalSimpleSIP.app",
    icon=str(ICON) if ICON.exists() else None,
    bundle_identifier="app.universalsimplesip",
    version=VERSION,
    info_plist={
        "CFBundleName": "Universal Simple SIP",
        "CFBundleDisplayName": "Universal Simple SIP",
        "CFBundleShortVersionString": VERSION,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "10.13",
        # Sem esta chave o macOS entrega o microfone mudo, sem avisar.
        "NSMicrophoneUsageDescription": "O Universal Simple SIP usa o microfone para que a outra pessoa ouça você nas chamadas.",
    },
)
