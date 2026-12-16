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
LIB="$STAGE/usr/lib/$PKG"

install -d "$STAGE/DEBIAN" "$LIB" "$STAGE/usr/bin" "$STAGE/usr/share/applications" \
           "$STAGE/usr/share/doc/$PKG"

# --- código (sem testes, caches nem arquivos de desenvolvimento) ---
cp -r "$ROOT/softphone" "$LIB/softphone"
find "$LIB" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$LIB" -name '*.pyc' -delete

# --- ícones no tema hicolor + o mesmo conjunto dentro do pacote (usado por iconphoto) ---
for n in 16 24 32 48 64 128 256 512; do
  install -D -m 644 "$ROOT/softphone/ui/assets/icon-$n.png" \
    "$STAGE/usr/share/icons/hicolor/${n}x${n}/apps/$PKG.png"
done

# --- comando ---
cat > "$STAGE/usr/bin/softphone" <<'EOF'
#!/bin/sh
# Usa o Python do sistema (python3-tk com Xft); o código fica em /usr/lib/softphone-sip.
PYTHONPATH="/usr/lib/softphone-sip${PYTHONPATH:+:$PYTHONPATH}" exec /usr/bin/python3 -m softphone "$@"
EOF
chmod 755 "$STAGE/usr/bin/softphone"

# --- atalho no menu ---
cat > "$STAGE/usr/share/applications/$PKG.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Universal Simple SIP
GenericName=Telefone SIP
Comment=Universal Simple SIP: softphone com várias contas e chamadas
Exec=softphone
Icon=$PKG
Terminal=false
Categories=Network;Telephony;
Keywords=sip;voip;telefone;ramal;softphone;
StartupWMClass=Softphone
EOF

# --- documentação ---
[ -f "$ROOT/README.md" ] && install -m 644 "$ROOT/README.md" "$STAGE/usr/share/doc/$PKG/README.md"
[ -f "$ROOT/docs/INTEROP.md" ] && install -m 644 "$ROOT/docs/INTEROP.md" "$STAGE/usr/share/doc/$PKG/INTEROP.md"
cat > "$STAGE/usr/share/doc/$PKG/copyright" <<EOF
Universal Simple SIP — GNU General Public License versão 3 (texto completo em /usr/share/common-licenses/GPL-3).

Fontes embutidas (softphone/ui/assets/fonts/):
 - Ubuntu Mono: Copyright Canonical Ltd, Ubuntu Font Licence 1.0 (/usr/share/doc/$PKG/UFL.txt)
 - Inter: Copyright The Inter Project Authors, SIL Open Font License 1.1 (/usr/share/doc/$PKG/OFL-Inter.txt)
 - JetBrains Mono: Copyright The JetBrains Mono Project Authors, SIL Open Font License 1.1 (/usr/share/doc/$PKG/OFL-JetBrainsMono.txt)
EOF
for lic in UFL.txt OFL-Inter.txt OFL-JetBrainsMono.txt; do
  install -m 644 "$ROOT/softphone/ui/assets/fonts/$lic" "$STAGE/usr/share/doc/$PKG/$lic"
done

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
