#!/usr/bin/env bash
# Publica uma versão: confere o repositório, roda os testes, sobe a versão, gera o .deb e o .rpm locais, faz o commit e a
# tag e envia tudo ao GitHub. A tag vX.Y.Z dispara o workflow "build", que gera .exe, .deb e .rpm e cria um RASCUNHO de Release.
#
# Uso:   bash packaging/release.sh X.Y.Z [--dry-run] [--skip-tests] [--yes]
#   --dry-run     só confere e mostra o que faria, sem alterar nada
#   --skip-tests  não roda a suíte (não recomendado)
#   --yes         não pergunta antes do push
#
# Autenticação: o script NÃO guarda nem lê token. No push o git pede usuário e senha; use o usuário do GitHub e, no lugar
# da senha, o token (com permissão de Workflows, pois o push altera arquivos do workflow). O branch e a tag vão num único
# push, então o token é digitado uma vez só.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-/usr/bin/python3}"
BRANCH="main"
REMOTE="origin"

DRY=0; SKIP_TESTS=0; YES=0; VERSION=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    --yes) YES=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    -*) echo "opção desconhecida: $arg" >&2; exit 2 ;;
    *) VERSION="$arg" ;;
  esac
done
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Uso: bash packaging/release.sh X.Y.Z [--dry-run] [--skip-tests] [--yes]" >&2; exit 2; }
TAG="v$VERSION"

say()  { printf '\n==> %s\n' "$*"; }
die()  { printf 'ERRO: %s\n' "$*" >&2; exit 1; }
run()  { if [ "$DRY" = 1 ]; then printf '[dry-run] %s\n' "$*"; else "$@"; fi; }

say "Conferindo o repositório"
[ "$(git rev-parse --abbrev-ref HEAD)" = "$BRANCH" ] || die "estou fora da branch $BRANCH"
# Ignora arquivos não rastreados e mudanças só de permissão (modo).
if [ -n "$(git -c core.fileMode=false status --porcelain --untracked-files=no)" ]; then
  git -c core.fileMode=false status --short --untracked-files=no
  die "há mudanças não commitadas acima; faça o commit ou descarte antes"
fi
git fetch "$REMOTE" --tags --quiet || die "não consegui consultar $REMOTE (rede?)"
read -r BEHIND AHEAD < <(git rev-list --left-right --count "$REMOTE/$BRANCH...HEAD")
[ "$BEHIND" = 0 ] || die "o $REMOTE/$BRANCH tem $BEHIND commit(s) que você não tem; rode git pull antes"
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && die "a tag $TAG já existe localmente"
[ -z "$(git ls-remote --tags "$REMOTE" "refs/tags/$TAG")" ] || die "a tag $TAG já existe no $REMOTE"
echo "branch $BRANCH, $AHEAD commit(s) local(is) ainda não enviados, tag $TAG livre"

if [ "$SKIP_TESTS" = 1 ]; then
  say "Testes ignorados (--skip-tests)"
else
  say "Rodando a suíte completa (não use o teclado: os testes de UI usam o X real)"
  if [ "$DRY" = 1 ]; then echo "[dry-run] $PYTHON -m unittest discover"; else "$PYTHON" -m unittest discover || die "a suíte falhou; nada foi alterado"; fi
fi

CURRENT="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' softphone/__init__.py)"
[ -n "$CURRENT" ] || die "não achei __version__ em softphone/__init__.py"
if [ "$CURRENT" = "$VERSION" ]; then
  say "A versão já é $VERSION: nada a subir nem commitar"
else
  say "Subindo a versão $CURRENT -> $VERSION"
  run sed -i "s/^__version__ = \".*\"/__version__ = \"$VERSION\"/" softphone/__init__.py
  run sed -i -E "s/versão-[0-9]+\.[0-9]+\.[0-9]+-green/versão-$VERSION-green/; s/softphone-sip_[0-9]+\.[0-9]+\.[0-9]+_all\.deb/softphone-sip_${VERSION}_all.deb/; s/softphone-sip-[0-9]+\.[0-9]+\.[0-9]+-1\.noarch\.rpm/softphone-sip-${VERSION}-1.noarch.rpm/g" README.md
  run git add softphone/__init__.py README.md
  run git commit -q -m "Versão $VERSION"
fi

say "Gerando o .deb local"
run bash packaging/build_deb.sh

# o .rpm local precisa de rpmbuild ou docker; a falha aqui não impede a release (o CI gera o dele)
say "Gerando o .rpm local"
RPM_OK=1
run bash packaging/build_rpm.sh || { RPM_OK=0; echo "AVISO: não gerei o .rpm local; a release segue (o CI gera o .rpm)." >&2; }

say "Criando a tag $TAG"
run git tag -a "$TAG" -m "Versão $VERSION"

REPO_URL="$(git remote get-url "$REMOTE" | sed -E 's#\.git$##; s#^git@github.com:#https://github.com/#')"
say "Pronto para enviar ao GitHub: branch $BRANCH e tag $TAG, num push só"
if [ "$DRY" = 1 ]; then
  echo "[dry-run] git push --atomic $REMOTE $BRANCH $TAG"
  echo "Nada foi alterado (dry-run)."
  exit 0
fi
if [ "$YES" != 1 ]; then
  read -r -p "Enviar agora? Vai pedir usuário e token. [s/N] " ans
  case "$ans" in s|S|sim|SIM) ;; *) echo "Cancelado. A tag e o commit ficaram só locais (desfaça com: git tag -d $TAG)."; exit 1 ;; esac
fi
git push --atomic "$REMOTE" "$BRANCH" "$TAG"

say "Enviado. Próximos passos"
echo "  1. Acompanhe o build:   $REPO_URL/actions"
echo "  2. Quando terminar, o rascunho da Release aparece em: $REPO_URL/releases"
echo "  3. Revise os arquivos anexados e clique em Publicar."
echo "  .deb local para instalar: sudo apt install \"$ROOT/dist/softphone-sip_${VERSION}_all.deb\""
if [ "$RPM_OK" = 1 ]; then echo "  .rpm local (Fedora/RHEL/openSUSE): $ROOT/dist/softphone-sip-${VERSION}-1.noarch.rpm"; fi
