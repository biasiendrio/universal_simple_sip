#!/usr/bin/env bash
# Instala o .rpm num container descartável, abre o programa num Xvfb e remove.
# Uso:  packaging/test_rpm.sh <pacote.rpm> [imagem]      (imagem padrão: fedora:latest; openSUSE também serve)
set -euo pipefail

[ $# -ge 1 ] && [ -f "$1" ] || { echo "Uso: bash packaging/test_rpm.sh <pacote.rpm> [imagem]" >&2; exit 2; }
RPM="$(realpath "$1")"
IMAGE="${2:-fedora:latest}"

docker run --rm -i -v "$RPM:/pkg/${RPM##*/}:ro" "$IMAGE" bash -s -- "/pkg/${RPM##*/}" <<'EOS'
{  # o bash lê o bloco inteiro antes de executar: nenhum comando consome o resto do script pelo stdin
set -euo pipefail
RPM="$1"
say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERRO: %s\n' "$*" >&2; exit 1; }

say "Instalando"
if command -v dnf >/dev/null 2>&1; then
  dnf install -y -q "$RPM"
  dnf install -y -q xorg-x11-server-Xvfb xorg-x11-xauth
  remove() { dnf remove -y -q softphone-sip; }
else
  zypper --non-interactive --quiet install --allow-unsigned-rpm "$RPM"
  zypper --non-interactive --quiet install xvfb-run xorg-x11-server-Xvfb xauth
  remove() { zypper --non-interactive --quiet remove softphone-sip; }
fi

# antes de rodar qualquer coisa: como root, o próprio Python criaria os .pyc
say ".pyc compilados na instalação"
compgen -G "/usr/lib/softphone-sip/softphone/ui/__pycache__/*.pyc" >/dev/null || die "nenhum .pyc depois da instalação"

say "softphone --help e imports"
softphone --help >/dev/null
PYTHONPATH=/usr/lib/softphone-sip /usr/bin/python3 -c 'import tkinter, sqlite3, ssl, softphone.ui.app, softphone.core.factory'

say "softphone --demo num Xvfb (8 s)"
export HOME="$(mktemp -d)"
rc=0
xvfb-run -a timeout 8 softphone --demo >/tmp/demo.log 2>&1 || rc=$?
cat /tmp/demo.log
[ "$rc" = 124 ] || die "esperava encerrar pelo timeout (124), saiu com $rc"
! grep -q Traceback /tmp/demo.log || die "houve traceback no --demo"

say "Removendo"
remove
[ ! -e /usr/lib/softphone-sip ] || die "/usr/lib/softphone-sip sobrou depois da remoção"
say "OK"
exit 0
}
EOS
