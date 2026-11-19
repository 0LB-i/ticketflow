#!/usr/bin/env bash
# Instala o TicketFlow como serviço systemd na máquina de desenvolvimento, em modo dev, em
# https://IP (o nginx nas portas 443 e 80, que redireciona para o HTTPS). Sem build e sem
# reiniciar a cada mudança:
#   - ticketflow.service: a unit da produção com o uvicorn em 127.0.0.1:8001 e --reload
#     (reinicia sozinho quando um .py muda); o nginx manda tudo para ele (a API e as telas);
#   - ticketflow-css.service: gera o CSS das telas do servidor (Tailwind) a cada mudança nos
#     templates (ADR 0011);
#   - ticketflow-worker.service: a unit da produção, que acompanha o ticketflow.service (sobe,
#     para e reinicia com ele), com o watchfiles reiniciando o worker quando um .py muda;
#   - ticketflow-whatsapp.service: a ponte do WhatsApp (Baileys), com o node --watch reiniciando
#     a ponte quando um arquivo dela muda (os números reconectam sozinhos);
#   - mailpit.service: recebe os e-mails do sistema (SMTP em 127.0.0.1:1025) e os mostra em
#     https://IP:8025, com senha (usuário ticketflow; a senha fica em /etc/ticketflow/mailpit-senha);
#     nenhum e-mail sai da máquina.
# Instalações anteriores tinham também a interface pelo Vite (ticketflow-frontend.service),
# que saiu com a SPA: o script a desativa e apaga.
# Sem domínio, o certificado é autoassinado para o IP e o nome da máquina: o navegador avisa
# até ele ser instalado como confiável (/etc/ticketflow/tls/ticketflow.crt).
# Roda como root:
#   sudo scripts/instalar-servico-dev.sh
# Pode ser rodado de novo para atualizar dependências e aplicar migrações. Na primeira vez os
# serviços são iniciados; depois disso, quem reinicia é você.
set -euo pipefail
cd "$(dirname "$0")/.."

[[ $EUID -eq 0 ]] || { echo "Rode como root (sudo)." >&2; exit 1; }

IP="$(hostname -I | awk '{print $1}')"
API_PORTA=8001 # só local, atrás do nginx
TLS_DIR=/etc/ticketflow/tls
ENV_FILE=/etc/ticketflow/env
SERVICO=ticketflow
DROPIN_DIR="/etc/systemd/system/$SERVICO.service.d"
MAILPIT_VERSAO=v1.31.4
MAILPIT_SHA256=30942c4605c2ca8b9f759b1bb4e3ab6a12bdfdf66e5c94644ec2c75ac41e88e7
MAILPIT_SENHA=/etc/ticketflow/mailpit-senha # usuário ticketflow; só o root lê

etapa() { printf '\n== %s\n' "$*"; }
# Dependências e compilação como o dono do código, para não deixar arquivos de root nele.
DONO="$(stat -c %U .)"
como_dono() {
  if [[ "$DONO" == root ]]; then
    bash -c "$1"
  else
    sudo -u "$DONO" -H bash -c "$1"
  fi
}

etapa "usuário e diretórios (docs/18 §18.3, passo 2)"
id "$SERVICO" >/dev/null 2>&1 ||
  adduser --system --group --home /var/lib/ticketflow "$SERVICO"
install -d -o "$SERVICO" -g "$SERVICO" -m 750 /var/lib/ticketflow /var/lib/ticketflow/files \
  /var/lib/ticketflow/whatsapp
install -d -o root -g "$SERVICO" -m 750 /etc/ticketflow

etapa "configuração ($ENV_FILE)"
if [[ -f "$ENV_FILE" ]]; then
  echo "já existe: mantida como está"
else
  cat >"$ENV_FILE" <<FIM
# Desenvolvimento, com HTTPS autoassinado (criado por scripts/instalar-servico-dev.sh).
DATABASE_URL=postgresql+psycopg://chamados:chamados@localhost:5432/chamados
LOG_FORMAT=console
LOG_LEVEL=INFO
APP_BASE_URL=https://$IP
COOKIE_SECURE=true
# Sem SMTP_HOST, os e-mails vão para o log (o corpo, com LOG_EMAIL_BODY=true): journalctl -u $SERVICO
FIM
  chown root:"$SERVICO" "$ENV_FILE"
  chmod 640 "$ENV_FILE"
  echo "criado"
fi
# Instalações antigas deste script não tinham HTTPS.
sed -i -e "s|^APP_BASE_URL=http://.*|APP_BASE_URL=https://$IP|" \
  -e "s|^# Sem HTTPS o navegador recusa cookies Secure.$||" \
  -e "s|^COOKIE_SECURE=false|COOKIE_SECURE=true|" "$ENV_FILE"
# Os e-mails vão para o Mailpit, a menos que já haja outro SMTP configurado.
if ! grep -q '^SMTP_HOST=' "$ENV_FILE"; then
  cat >>"$ENV_FILE" <<FIM
# Mailpit (scripts/instalar-servico-dev.sh): os e-mails aparecem em https://$IP:8025.
SMTP_HOST=localhost
SMTP_PORT=1025
SMTP_STARTTLS=false
FIM
  echo "e-mails pelo Mailpit"
fi

etapa "backend e migrações"
# Sem --no-dev: o mesmo ambiente roda os testes do scripts/check.sh.
como_dono "cd backend && uv sync -q --frozen"
como_dono "cd whatsapp-bridge && npm ci --no-audit --no-fund --loglevel=error"
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
(cd backend && .venv/bin/chamados db upgrade)

etapa "certificado autoassinado (nginx e Mailpit)"
apt-get install -y -q --no-upgrade openssl
install -d -o root -g root -m 700 "$TLS_DIR"
if [[ ! -f "$TLS_DIR/ticketflow.crt" ]]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=TicketFlow ($IP)" \
    -addext "subjectAltName=IP:$IP,DNS:$(hostname),DNS:localhost" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -keyout "$TLS_DIR/ticketflow.key" -out "$TLS_DIR/ticketflow.crt" 2>/dev/null
  chmod 600 "$TLS_DIR/ticketflow.key"
  echo "certificado criado: $TLS_DIR/ticketflow.crt"
fi

etapa "Mailpit $MAILPIT_VERSAO (e-mails de desenvolvimento)"
if ! /usr/local/bin/mailpit version 2>/dev/null | grep -q "$MAILPIT_VERSAO"; then
  tmp="$(mktemp -d)"
  curl -fsSL -o "$tmp/mailpit.tar.gz" \
    "https://github.com/axllent/mailpit/releases/download/$MAILPIT_VERSAO/mailpit-linux-amd64.tar.gz"
  echo "$MAILPIT_SHA256  $tmp/mailpit.tar.gz" | sha256sum -c --quiet
  tar -xzf "$tmp/mailpit.tar.gz" -C "$tmp" mailpit
  install -m 755 "$tmp/mailpit" /usr/local/bin/mailpit
  rm -rf "$tmp"
  echo "instalado em /usr/local/bin/mailpit"
fi
# A tela do Mailpit fica na rede (para abrir do seu computador), mas com HTTPS e senha: os links
# de convite e de redefinição de senha passam por ela, e quem os lê entra na conta.
if [[ ! -f "$MAILPIT_SENHA" ]]; then
  (umask 077 && openssl rand -base64 18 >"$MAILPIT_SENHA")
fi
(umask 077 && echo "ticketflow:$(openssl passwd -apr1 -stdin <"$MAILPIT_SENHA")" >/etc/ticketflow/mailpit-auth)
cat >/etc/systemd/system/mailpit.service <<FIM
# Só na máquina de desenvolvimento (scripts/instalar-servico-dev.sh): recebe os e-mails do
# TicketFlow e os mostra numa tela; nenhum sai da máquina.
[Unit]
Description=Mailpit (e-mails de desenvolvimento do TicketFlow)
After=network.target

[Service]
DynamicUser=yes
StateDirectory=mailpit
# Lidos pelo root e entregues ao usuário dinâmico, que não lê o $TLS_DIR.
LoadCredential=auth:/etc/ticketflow/mailpit-auth
LoadCredential=crt:$TLS_DIR/ticketflow.crt
LoadCredential=key:$TLS_DIR/ticketflow.key
ExecStart=/usr/local/bin/mailpit --smtp 127.0.0.1:1025 --listen 0.0.0.0:8025 \
          --database /var/lib/mailpit/mailpit.db --ui-auth-file \${CREDENTIALS_DIRECTORY}/auth \
          --ui-tls-cert \${CREDENTIALS_DIRECTORY}/crt --ui-tls-key \${CREDENTIALS_DIRECTORY}/key
Restart=on-failure

[Install]
WantedBy=multi-user.target
FIM
systemctl daemon-reload
systemctl enable -q mailpit
systemctl restart mailpit

etapa "serviços systemd (modo de desenvolvimento)"
cp deploy/ticketflow.service /etc/systemd/system/
install -d "$DROPIN_DIR"
cat >"$DROPIN_DIR/desenvolvimento.conf" <<FIM
# Só na máquina de desenvolvimento (scripts/instalar-servico-dev.sh): atrás do nginx, e o
# uvicorn reinicia sozinho quando um .py muda.
[Service]
ExecStart=
ExecStart=$PWD/backend/.venv/bin/uvicorn chamados.main:create_app --factory \\
          --host 127.0.0.1 --port $API_PORTA --proxy-headers --forwarded-allow-ips 127.0.0.1 \\
          --reload --reload-dir $PWD/backend/src
FIM
cat >/etc/systemd/system/$SERVICO-css.service <<FIM
# Só na máquina de desenvolvimento (scripts/instalar-servico-dev.sh): o CSS das telas do
# servidor, gerado de novo a cada mudança nos templates (ADR 0011).
[Unit]
Description=TicketFlow (CSS das telas do servidor em modo de desenvolvimento, Tailwind)

[Service]
User=$DONO
ExecStart=$PWD/scripts/css.sh --watch
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
FIM
cp deploy/ticketflow-worker.service /etc/systemd/system/
install -d "/etc/systemd/system/$SERVICO-worker.service.d"
cat >"/etc/systemd/system/$SERVICO-worker.service.d/desenvolvimento.conf" <<FIM
# Só na máquina de desenvolvimento (scripts/instalar-servico-dev.sh): o worker reinicia sozinho
# quando um .py muda (o watchfiles manda SIGINT, e ele termina a tarefa em curso antes de sair).
[Service]
ExecStart=
ExecStart=$PWD/backend/.venv/bin/watchfiles --filter python --target-type command \\
          "$PWD/backend/.venv/bin/chamados worker" $PWD/backend/src
FIM
cp deploy/ticketflow-whatsapp.service /etc/systemd/system/
install -d "/etc/systemd/system/$SERVICO-whatsapp.service.d"
cat >"/etc/systemd/system/$SERVICO-whatsapp.service.d/desenvolvimento.conf" <<FIM
# Só na máquina de desenvolvimento (scripts/instalar-servico-dev.sh): a ponte reinicia sozinha
# quando um arquivo dela muda.
[Service]
WorkingDirectory=$PWD/whatsapp-bridge
ExecStart=
ExecStart=/usr/bin/node --disable-warning=ExperimentalWarning --watch bridge.js
FIM
# A interface pelo Vite saiu com a SPA (ADR 0011).
if [[ -f /etc/systemd/system/$SERVICO-frontend.service ]]; then
  systemctl disable -q --now "$SERVICO-frontend" || true
  rm -f /etc/systemd/system/$SERVICO-frontend.service
  echo "$SERVICO-frontend (Vite) desativado e apagado"
fi
systemctl daemon-reload
systemctl enable -q "$SERVICO" "$SERVICO-css" "$SERVICO-worker" "$SERVICO-whatsapp"
# Só inicia o do CSS, o worker e a ponte (não faz nada se já estiverem rodando); iniciar o worker
# não reinicia o ticketflow.
systemctl start "$SERVICO-css" "$SERVICO-worker" "$SERVICO-whatsapp"
if systemctl is-active -q "$SERVICO"; then
  echo "O serviço já estava rodando. Para usar a configuração nova (o worker reinicia junto):"
  echo "  sudo systemctl restart $SERVICO"
else
  systemctl start "$SERVICO"
  echo "Serviço iniciado."
fi

etapa "nginx nas portas 80 e 443"
apt-get install -y -q --no-upgrade nginx
cat >/etc/nginx/sites-available/$SERVICO <<FIM
# Só na máquina de desenvolvimento (scripts/instalar-servico-dev.sh). A produção usa o
# deploy/nginx.conf, com o certificado do certbot.

# Limite por token de API (o cabeçalho Authorization), na API e no MCP: o mesmo da produção.
limit_req_zone \$http_authorization zone=ticketflow_tokens:10m rate=10r/s;
map \$status \$ticketflow_retry_after {
    429     1;
    default "";
}

server {
    listen 80 default_server;
    server_name _;
    server_tokens off;  # sem a versão do nginx nas respostas e nas páginas de erro
    return 301 https://\$host\$request_uri;
}

server {
    listen 443 ssl http2 default_server;
    server_name _;
    server_tokens off;  # sem a versão do nginx nas respostas e nas páginas de erro
    ssl_certificate     $TLS_DIR/ticketflow.crt;
    ssl_certificate_key $TLS_DIR/ticketflow.key;

    # Anexos de até 25 MB (docs/11 §11.3), com folga para o envio multipart.
    client_max_body_size 30m;

    # Sem isto o nginx só comprime HTML: o CSS e o JavaScript (o Tiptap) iam inteiros.
    gzip on;
    gzip_proxied any;
    gzip_comp_level 5;
    gzip_types text/css text/javascript application/javascript application/json image/svg+xml;

    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "same-origin" always;
    add_header X-Frame-Options "DENY" always;
    add_header Retry-After \$ticketflow_retry_after always;

    limit_req zone=ticketflow_tokens burst=20 nodelay;
    limit_req_status 429;

    # O envio de arquivos do chat do WhatsApp: até 2 GB (o limite do WhatsApp), direto para o
    # uvicorn, sem guardar o arquivo inteiro antes no nginx, e com tempo para subir.
    location ~ ^/whatsapp/conversa/[^/]+/enviar$ {
        client_max_body_size 2g;
        proxy_request_buffering off;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
        proxy_pass http://127.0.0.1:$API_PORTA;
    }

    # O envio de arquivos do chat interno: até 10 GB, também direto para o uvicorn.
    location ~ ^/whatsapp/interno/[^/]+/enviar$ {
        client_max_body_size 10g;
        proxy_request_buffering off;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
        proxy_pass http://127.0.0.1:$API_PORTA;
    }

    # A API e as telas: tudo no uvicorn (ADR 0011).
    location / {
        proxy_pass http://127.0.0.1:$API_PORTA;
        proxy_read_timeout 60s;
    }
}
FIM
ln -sf /etc/nginx/sites-available/$SERVICO /etc/nginx/sites-enabled/$SERVICO
rm -f /etc/nginx/sites-enabled/default
nginx -t -q
systemctl enable -q --now nginx
systemctl reload nginx

cat <<FIM

TicketFlow em https://$IP
  certificado: $TLS_DIR/ticketflow.crt (instale como confiável para o navegador não avisar)
  e-mails:     https://$IP:8025 (Mailpit; usuário ticketflow, senha em $MAILPIT_SENHA)
  estado:      systemctl status $SERVICO $SERVICO-worker $SERVICO-css $SERVICO-whatsapp mailpit nginx
  log:         journalctl -u $SERVICO -u $SERVICO-worker -u $SERVICO-css -u $SERVICO-whatsapp -f
  Mudanças no código aparecem ao recarregar a página; migrações: cd backend && .venv/bin/chamados db upgrade
FIM
