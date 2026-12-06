#!/usr/bin/env bash
# O que a tela Ferramentas precisa do sistema (ARCHITECTURE.md 3.16): a base de fabricantes dos
# MACs (ieee-data). Roda como root; pode rodar de novo. Chamado pelo install.sh e pelo update.sh.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Rode como root (sudo)." >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive

PACOTES=(ieee-data)
if ! dpkg -s "${PACOTES[@]}" >/dev/null 2>&1; then
  apt-get install -y -q --no-upgrade "${PACOTES[@]}" >/dev/null
fi
echo "Ferramentas: pacotes ok (${PACOTES[*]})"
