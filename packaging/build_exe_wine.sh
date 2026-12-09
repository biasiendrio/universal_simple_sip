#!/usr/bin/env bash
# Gera dist/UniversalSimpleSIP.exe a partir do Linux, com Wine, num prefixo ISOLADO (não toca em ~/.wine).
# Uso:  packaging/build_exe_wine.sh            (primeira vez: baixa e instala o Python do Windows no prefixo)
# Variáveis: WINE_BUILD_DIR (padrão ~/.cache/softphone-winbuild), PY_VERSION (padrão 3.12.8)
# Observação: o .exe gerado por Wine só foi validado em Wine; teste num Windows de verdade antes de distribuir.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE="${WINE_BUILD_DIR:-$HOME/.cache/softphone-winbuild}"
PYV="${PY_VERSION:-3.12.8}"
export WINEPREFIX="$BASE/prefix" WINEARCH=win64 WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
command -v wine >/dev/null || { echo "wine não encontrado (sudo apt install wine64)" >&2; exit 1; }
mkdir -p "$BASE/dl"

if [ ! -f "$WINEPREFIX/drive_c/Python/python.exe" ]; then
  INST="$BASE/dl/python-$PYV-amd64.exe"
  [ -f "$INST" ] || curl -fL -o "$INST" "https://www.python.org/ftp/python/$PYV/python-$PYV-amd64.exe"
  echo "sha256 do instalador (confira com a página de downloads do python.org): $(sha256sum "$INST" | cut -d' ' -f1)"
  wineboot -u >/dev/null 2>&1 || true
  wine reg add 'HKCU\Software\Wine' /v Version /t REG_SZ /d win10 /f >/dev/null 2>&1 || true
  wine "$INST" /quiet InstallAllUsers=0 PrependPath=0 Include_test=0 Include_launcher=0 Include_doc=0 'TargetDir=C:\Python'
fi

WPY=(wine 'C:\Python\python.exe')
"${WPY[@]}" -m pip install --upgrade pip pyinstaller sounddevice keyring
cd "$ROOT"
"${WPY[@]}" -m PyInstaller --noconfirm --clean packaging/universal_simple_sip.spec
echo "Pronto: $ROOT/dist/UniversalSimpleSIP.exe"
