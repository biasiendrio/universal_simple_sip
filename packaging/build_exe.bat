@echo off
REM Gera dist\UniversalSimpleSIP.exe. Rode no Windows, com Python 3.10+ do python.org (inclui o Tk).
REM Uso: packaging\build_exe.bat      (ONEDIR=1 packaging\build_exe.bat para gerar uma pasta)
setlocal
cd /d "%~dp0\.."
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% -m venv .venv-win || exit /b 1
call .venv-win\Scripts\activate.bat || exit /b 1
python -m pip install --upgrade pip || exit /b 1
python -m pip install pyinstaller sounddevice keyring || exit /b 1
pyinstaller --noconfirm --clean packaging\universal_simple_sip.spec || exit /b 1
echo.
echo Pronto: %CD%\dist\UniversalSimpleSIP.exe
