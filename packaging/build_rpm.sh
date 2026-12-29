#!/usr/bin/env bash
# Constrói softphone-sip-<versão>-1.noarch.rpm (Fedora, RHEL 10, openSUSE) em ${OUTDIR:-dist}.
# Não instala nada e não precisa de root. Sem rpmbuild na máquina, reexecuta num container (docker).
# Uso:  packaging/build_rpm.sh        Variáveis: OUTDIR, RPM_BUILD_IMAGE (padrão fedora:latest)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG="softphone-sip"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/softphone/__init__.py")"
[ -n "$VERSION" ] || { echo "não achei __version__ em softphone/__init__.py" >&2; exit 1; }
mkdir -p "${OUTDIR:-$ROOT/dist}"
OUTDIR="$(cd "${OUTDIR:-$ROOT/dist}" && pwd)"
OUT="$OUTDIR/$PKG-$VERSION-1.noarch.rpm"

if ! command -v rpmbuild >/dev/null 2>&1; then
  [ -z "${RPM_IN_CONTAINER:-}" ] || { echo "rpmbuild não disponível no container" >&2; exit 1; }
  command -v docker >/dev/null 2>&1 || { echo "preciso do rpmbuild (pacote rpm ou rpm-build) ou do docker" >&2; exit 1; }
  # origem somente leitura; o .rpm sai com o dono da máquina, não root
  docker run --rm -v "$ROOT:/src:ro" -v "$OUTDIR:/out" \
    -e RPM_IN_CONTAINER=1 -e OUTDIR=/out -e HOST_OWNER="$(id -u):$(id -g)" \
    "${RPM_BUILD_IMAGE:-fedora:latest}" bash -c '
      set -e
      command -v rpmbuild >/dev/null 2>&1 || dnf install -y -q rpm-build >&2
      bash /src/packaging/build_rpm.sh >/dev/null
      chown "$HOST_OWNER" "/out/$1"
    ' _ "${OUT##*/}"
  echo "$OUT"
  exit 0
fi

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/stage"
bash "$ROOT/packaging/stage_linux.sh" "$STAGE" "/usr/share/licenses/$PKG/LICENSE"
cp "$ROOT/LICENSE" "$WORK/LICENSE"

# Caminhos literais de propósito: o rpmbuild do Ubuntu (CI) define _libdir, _docdir etc. de outro jeito.
cat > "$WORK/$PKG.spec" <<EOF
%global debug_package %{nil}
%global __os_install_post %{nil}
%global _binary_payload w6.xzdio
%global _defaultlicensedir /usr/share/licenses
%global _docdir_fmt %%{NAME}

Name:       $PKG
Version:    $VERSION
Release:    1
Summary:    Universal Simple SIP, softphone com várias contas (Tkinter)
License:    GPL-3.0-only AND OFL-1.1 AND Ubuntu-font-1.0
BuildArch:  noarch
AutoReqProv: no
Requires:   python3 >= 3.10
Requires:   (python3-tkinter or python3-tk)
Recommends: python3-sounddevice
Recommends: portaudio
Recommends: pulseaudio-utils
Recommends: python3-keyring

%description
Cliente SIP/RTP em Python puro: várias contas, várias chamadas com espera e
alternância, call waiting, DTMF, histórico e contatos. Áudio via sounddevice
(recomendado) ou parec/paplay. Senhas no chaveiro do sistema, se existir, ou
em arquivo com permissão 0600.

%prep
cp "$WORK/LICENSE" LICENSE

%install
mkdir -p %{buildroot}
cp -a "$STAGE/." %{buildroot}/

%files
%defattr(-,root,root,-)
%license LICENSE
/usr/bin/softphone
/usr/lib/$PKG
/usr/share/applications/$PKG.desktop
/usr/share/doc/$PKG
/usr/share/icons/hicolor/*/apps/$PKG.png

# Sem find nos scriptlets: instalação mínima pode não ter findutils.
# Compila os .pyc só no fim da transação: no upgrade, o %%preun antigo roda depois do %%post novo.
%posttrans
rm -rf /usr/lib/$PKG/softphone/__pycache__ /usr/lib/$PKG/softphone/*/__pycache__ /usr/lib/$PKG/softphone/*/*/__pycache__ || :
/usr/bin/python3 -m compileall -q /usr/lib/$PKG >/dev/null 2>&1 || :
gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || :
update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || :

%preun
if [ \$1 -eq 0 ]; then
  rm -rf /usr/lib/$PKG/softphone/__pycache__ /usr/lib/$PKG/softphone/*/__pycache__ /usr/lib/$PKG/softphone/*/*/__pycache__ || :
fi

%postun
gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || :
update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || :
EOF

rpmbuild -bb --define "_topdir $WORK/rpmbuild" --define "_rpmdir $WORK/rpms" \
  --define "_build_name_fmt %%{NAME}-%%{VERSION}-%%{RELEASE}.%%{ARCH}.rpm" "$WORK/$PKG.spec" >"$WORK/rpmbuild.log" 2>&1 \
  || { cat "$WORK/rpmbuild.log" >&2; exit 1; }
cp "$WORK/rpms/${OUT##*/}" "$OUT"
echo "$OUT"
