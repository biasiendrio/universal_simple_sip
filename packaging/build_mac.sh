#!/usr/bin/env bash
# Gera dist/UniversalSimpleSIP.app e dist/UniversalSimpleSIP.dmg. RODE NUM MAC (não funciona no Linux/Windows).
# Pré-requisito: Python 3.10+ do python.org (traz o Tk certo; o do Homebrew às vezes vem sem Tk).
# Uso:  bash packaging/build_mac.sh            (variável opcional: PYTHON=/caminho/python3, TARGET_ARCH=universal2)
set -euo pipefail

[ "$(uname -s)" = "Darwin" ] || { echo "Este script só roda no macOS." >&2; exit 1; }
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# --- Python com Tk ---
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
           /Library/Frameworks/Python.framework/Versions/3.10/bin/python3 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c "import tkinter" >/dev/null 2>&1; then PY="$c"; break; fi
  done
fi
[ -n "$PY" ] || { echo "Não achei um Python com Tk. Instale o Python do python.org (https://www.python.org/downloads/macos/) e rode de novo." >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || { echo "Precisa de Python 3.10 ou mais novo." >&2; exit 1; }
echo "Python: $PY ($("$PY" -V))"

# --- ambiente isolado ---
"$PY" -m venv .venv-mac
# shellcheck disable=SC1091
source .venv-mac/bin/activate
python -m pip install --upgrade pip
python -m pip install pyinstaller sounddevice keyring

# --- ícone (.icns) a partir dos PNGs já gerados em softphone/ui/assets ---
mkdir -p build
ICONSET="build/app.iconset"
rm -rf "$ICONSET"; mkdir -p "$ICONSET"
A="softphone/ui/assets"
cp "$A/icon-16.png"  "$ICONSET/icon_16x16.png"
cp "$A/icon-32.png"  "$ICONSET/icon_16x16@2x.png"
cp "$A/icon-32.png"  "$ICONSET/icon_32x32.png"
cp "$A/icon-64.png"  "$ICONSET/icon_32x32@2x.png"
cp "$A/icon-128.png" "$ICONSET/icon_128x128.png"
cp "$A/icon-256.png" "$ICONSET/icon_128x128@2x.png"
cp "$A/icon-256.png" "$ICONSET/icon_256x256.png"
cp "$A/icon-512.png" "$ICONSET/icon_256x256@2x.png"
cp "$A/icon-512.png" "$ICONSET/icon_512x512.png"
iconutil -c icns "$ICONSET" -o build/app.icns

# --- .app ---
rm -rf dist/UniversalSimpleSIP.app dist/UniversalSimpleSIP
pyinstaller --noconfirm --clean --workpath build/pyi packaging/universal_simple_sip_mac.spec
# assinatura "ad hoc" (sem conta Apple): no Apple Silicon um app sem nenhuma assinatura nem abre
codesign --force --deep --sign - dist/UniversalSimpleSIP.app

# --- .dmg (o app + atalho para Aplicativos) ---
STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
cp -R dist/UniversalSimpleSIP.app "$STAGE/"
ln -s /Applications "$STAGE/Applications"
rm -f dist/UniversalSimpleSIP.dmg
hdiutil create -volname "Universal Simple SIP" -srcfolder "$STAGE" -ov -format UDZO dist/UniversalSimpleSIP.dmg

echo
echo "Pronto:"
echo "  $ROOT/dist/UniversalSimpleSIP.app"
echo "  $ROOT/dist/UniversalSimpleSIP.dmg"
echo "Primeira abertura (app sem assinatura da Apple): clique direito > Abrir, ou: xattr -cr /Applications/UniversalSimpleSIP.app"
