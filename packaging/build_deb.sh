#!/usr/bin/env bash
# Constrói dist/softphone-sip_<versão>_all.deb a partir do código desta pasta.
# Não instala nada e não precisa de root (usa fakeroot). Uso:  packaging/build_deb.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG="softphone-sip"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/softphone/__init__.py")"
[ -n "$VERSION" ] || { echo "não achei __version__ em softphone/__init__.py" >&2; exit 1; }
# Maintainer genérico: troque via variável de ambiente se quiser um contato real.
MAINTAINER="${DEB_MAINTAINER:-Universal Simple SIP <noreply@localhost>}"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

install -d "$STAGE/DEBIAN"
bash "$ROOT/packaging/stage_linux.sh" "$STAGE" /usr/share/common-licenses/GPL-3

# --- metadados ---
SIZE_KB="$(du -sk "$STAGE" | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: $PKG
Version: $VERSION
Section: comm
Priority: optional
Architecture: all
Maintainer: $MAINTAINER
Installed-Size: $SIZE_KB
Depends: python3 (>= 3.10), python3-tk
Recommends: fonts-ubuntu, python3-sounddevice, libportaudio2, pulseaudio-utils, python3-keyring
Description: Universal Simple SIP, softphone com várias contas (Tkinter)
 Cliente SIP/RTP em Python puro: várias contas, várias chamadas com espera e
 alternância, call waiting, DTMF, histórico e contatos. Áudio via sounddevice
 (recomendado) ou parec/paplay. Senhas no chaveiro do sistema, se existir, ou
 em arquivo com permissão 0600.
EOF

# compila os .pyc na instalação (o diretório de instalação não é gravável por usuários) e limpa na remoção
cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
  /usr/bin/python3 -m compileall -q /usr/lib/softphone-sip >/dev/null 2>&1 || true
  command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor 2>/dev/null || true
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q /usr/share/applications 2>/dev/null || true
fi
exit 0
EOF
cat > "$STAGE/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "remove" ] || [ "$1" = "upgrade" ] || [ "$1" = "deconfigure" ]; then
  find /usr/lib/softphone-sip -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
fi
exit 0
EOF
chmod 755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm"

# permissões uniformes
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE/usr" -type f ! -path '*/bin/*' -exec chmod 644 {} +

mkdir -p "$ROOT/dist"
OUT="$ROOT/dist/${PKG}_${VERSION}_all.deb"
fakeroot dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$OUT" >/dev/null
echo "$OUT"
