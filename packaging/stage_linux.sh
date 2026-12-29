#!/usr/bin/env bash
# Monta a árvore comum aos pacotes Linux (.deb e .rpm): código, ícones, lançador, atalho, documentação e licenças.
# Chamado por build_deb.sh e build_rpm.sh.  Uso:  packaging/stage_linux.sh <destino> <onde-está-o-texto-da-GPL>
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG="softphone-sip"
STAGE="${1:?uso: stage_linux.sh <destino> <onde-está-o-texto-da-GPL>}"
GPL_TEXT="${2:?uso: stage_linux.sh <destino> <onde-está-o-texto-da-GPL>}"
LIB="$STAGE/usr/lib/$PKG"

install -d "$LIB" "$STAGE/usr/bin" "$STAGE/usr/share/applications" \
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
Universal Simple SIP — GNU General Public License versão 3 (texto completo em $GPL_TEXT).

Fontes embutidas (softphone/ui/assets/fonts/):
 - Ubuntu Mono: Copyright Canonical Ltd, Ubuntu Font Licence 1.0 (/usr/share/doc/$PKG/UFL.txt)
 - Inter: Copyright The Inter Project Authors, SIL Open Font License 1.1 (/usr/share/doc/$PKG/OFL-Inter.txt)
 - JetBrains Mono: Copyright The JetBrains Mono Project Authors, SIL Open Font License 1.1 (/usr/share/doc/$PKG/OFL-JetBrainsMono.txt)
EOF
for lic in UFL.txt OFL-Inter.txt OFL-JetBrainsMono.txt; do
  install -m 644 "$ROOT/softphone/ui/assets/fonts/$lic" "$STAGE/usr/share/doc/$PKG/$lic"
done

# permissões uniformes
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE/usr" -type f ! -path '*/bin/*' -exec chmod 644 {} +
