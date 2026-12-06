#!/usr/bin/env bash
# Atualiza a instalação para a versão mais nova da main (docs/18 §18.4): baixa o código, instala
# as dependências, gera o CSS das telas, aplica as migrações e reinicia os serviços.
#
#   sudo /opt/ticketflow/update.sh            # para se houver mudança local ou o histórico divergir
#   sudo /opt/ticketflow/update.sh --force    # descarta as mudanças locais e fica igual à main
#
# Com --force, também volta à main quem estava numa versão anterior (git checkout <tag>).
# Roda como o dono do código (o usuário ticketflow, na produção); chamado pelo root, troca para ele
# e, no fim, reinicia como root os serviços instalados: o app (os templates novos já valeriam, mas o
# Python novo só depois do reinício), o worker e a ponte do WhatsApp (os números reconectam
# sozinhos). Rodado direto pelo dono, sem root, só avisa que falta reiniciar.
set -euo pipefail
cd "$(dirname "$0")"

etapa() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

reiniciar() {
  etapa "serviços"
  local servicos=() s
  for s in ticketflow ticketflow-worker ticketflow-whatsapp; do
    systemctl cat "$s.service" >/dev/null 2>&1 && servicos+=("$s")
  done
  if [[ ${#servicos[@]} -eq 0 ]]; then
    echo "Nenhum serviço do TicketFlow instalado no systemd."
    return
  fi
  systemctl restart "${servicos[@]}"
  echo "Reiniciados: ${servicos[*]}"
}

FORCAR=false
case "${1:-}" in
  "") ;;
  --force) FORCAR=true ;;
  *) echo "uso: $0 [--force]" >&2; exit 2 ;;
esac

DONO="$(stat -c %U .)"
if [[ "$(id -un)" != "$DONO" ]]; then
  [[ $EUID -eq 0 ]] || { echo "Rode como root (sudo) ou como $DONO." >&2; exit 1; }
  # A home do serviço volta a ser dele: um disco novo montado em /var/lib/ticketflow chega do
  # root, e o uv (cache em ~/.cache), os anexos e a ponte do WhatsApp deixam de gravar.
  install -d -o "$DONO" -g "$DONO" -m 750 /var/lib/ticketflow /var/lib/ticketflow/files \
    /var/lib/ticketflow/whatsapp
  sudo -u "$DONO" -H env TICKETFLOW_PELO_ROOT=1 "$PWD/update.sh" "$@"
  # Do código novo: os pacotes e ajustes do sistema que a tela Ferramentas usa. Se falhar (o apt
  # ocupado, sem rede), o serviço reinicia mesmo assim com o código novo; só a tela fica sem eles.
  "$PWD/scripts/ferramentas-sistema.sh" ||
    echo "Aviso: scripts/ferramentas-sistema.sh falhou; rode de novo: sudo $PWD/scripts/ferramentas-sistema.sh" >&2
  reiniciar
  exit
fi

ENV_FILE="${ENV_FILE:-/etc/ticketflow/env}"
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

etapa "código"
ANTES="$(git describe --tags --always)"
git fetch -q origin main
if $FORCAR; then
  git checkout -q -f -B main origin/main
elif [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  git status --short --untracked-files=no >&2
  echo "Há mudanças locais no código. Para descartá-las e atualizar: $0 --force" >&2
  exit 1
elif ! git -c advice.diverging=false merge -q --ff-only origin/main 2>/dev/null; then
  echo "O código local divergiu da main. Para ficar igual à main: $0 --force" >&2
  exit 1
fi
echo "$ANTES -> $(git describe --tags --always)"

etapa "dependências"
(cd backend && uv sync -q --frozen --no-dev)
# A ponte do WhatsApp: as versões exatas do package-lock.json.
(cd whatsapp-bridge && npm ci --omit=dev --no-audit --no-fund --loglevel=error)

etapa "CSS das telas"
scripts/css.sh

etapa "migrações"
(cd backend && .venv/bin/chamados db upgrade)

echo
echo "Pronto: versão $(git describe --tags --always) preparada."
if [[ -n "${TICKETFLOW_PELO_ROOT:-}" ]]; then
  :  # quem chamou (o root, acima) reinicia
elif [[ $EUID -eq 0 ]]; then
  reiniciar  # o dono do código é o root: não houve troca de usuário
else
  cat <<FIM
Sem root, os serviços não foram reiniciados. Para colocar no ar:
  sudo systemctl restart ticketflow ticketflow-whatsapp    # o worker reinicia junto
FIM
fi
