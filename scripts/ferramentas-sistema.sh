#!/usr/bin/env bash
# O que a tela Ferramentas precisa do sistema (ARCHITECTURE.md 3.16): os programas dos diagnósticos
# (ping, traceroute, mtr), a base de fabricantes dos MACs (ieee-data) e o ICMP sem privilégio para
# o grupo do serviço. Roda como root; pode rodar de novo. Chamado pelo install.sh e pelo update.sh.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Rode como root (sudo)." >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive
SERVICO="${SERVICO:-ticketflow}"

PACOTES=(iputils-ping traceroute mtr-tiny ieee-data)
if ! dpkg -s "${PACOTES[@]}" >/dev/null 2>&1; then
  # A lista do apt de um servidor instalado há meses aponta para versões que já saíram do
  # repositório: atualizada antes, o pacote que falta não dá 404.
  apt-get update -q >/dev/null
  apt-get install -y -q --no-upgrade "${PACOTES[@]}" >/dev/null
fi
echo "Ferramentas: pacotes ok (${PACOTES[*]})"

# O ping e o mtr usam o socket ICMP sem privilégio: o NoNewPrivileges do serviço tira deles a
# capacidade CAP_NET_RAW. O grupo do serviço entra na faixa (sem tirar quem já estava nela).
GID="$(getent group "$SERVICO" | cut -d: -f3)"
read -r DE ATE < /proc/sys/net/ipv4/ping_group_range
if (( DE > ATE )); then
  DE=$GID ATE=$GID
elif (( GID < DE || GID > ATE )); then
  (( GID < DE )) && DE=$GID
  (( GID > ATE )) && ATE=$GID
fi
printf '# Tela Ferramentas do TicketFlow: ping e mtr sem privilégio (scripts/ferramentas-sistema.sh).\nnet.ipv4.ping_group_range = %s %s\n' \
  "$DE" "$ATE" > /etc/sysctl.d/60-ticketflow-ping.conf
sysctl -q -p /etc/sysctl.d/60-ticketflow-ping.conf
echo "Ferramentas: ICMP sem privilégio para o grupo $SERVICO ($(cat /proc/sys/net/ipv4/ping_group_range | tr '\t' ' '))"
