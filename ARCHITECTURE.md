# Arquitetura do TicketFlow

Guia da **estrutura do código como ela é hoje**: onde fica cada coisa, como as peças conversam e quais regras não podem ser quebradas. Leia antes de mexer no projeto e atualize este documento quando a estrutura mudar (módulo novo, camada nova, regra nova).

- **Por que** cada tecnologia foi escolhida e o que está **planejado** para depois: [docs/03-arquitetura.md](docs/03-arquitetura.md) e os [ADRs](docs/adr/).
- **O que** o sistema faz (regras de negócio): [docs/08](docs/08-organizacao-e-permissoes.md), [docs/10](docs/10-chamados.md) e os demais documentos em [docs/](docs/).

Situação em 2026-10-13: Fase 0, Sprint 2, Sprint 3, as Configurações (F1-S3-11), o cadastro de clientes (ligado aos chamados) e, da Sprint 4, as filas, a busca e os anexos prontos. A seção 10 lista o que ainda não existe.

Em 2026-10-21 entraram o outbox, a fila de tarefas e o worker (F1-S4-03, seção 3.12) e, por eles, as notificações por e-mail dos chamados (F1-S4-04, 3.13).

Em 2026-10-23 entraram os tokens de API (com a tela Tokens de API e a `Idempotency-Key`, 3.1) e o servidor MCP para assistentes de IA (3.14).

Em 2026-11-12 entrou a agenda, com os compromissos ligados a um chamado e o aviso no menu (3.7.3).

Na branch `chat-whatsapp` (fora da `main`, em teste), o chat do WhatsApp: os números ligados pelo QR code, a ponte em Node e as conversas (3.15); e, na mesma tela, o chat interno entre as pessoas do TicketFlow (3.15.1).

---

## 1. Visão geral

```
navegador ── HTTPS ──► nginx ──► uvicorn (ticketflow.service) ──► PostgreSQL 17 (ou 16)
                                   │
                                   ├─ /api/*    API REST (FastAPI)
                                   ├─ /mcp      servidor MCP para assistentes de IA (modules/mcp_server)
                                   └─ /*        telas do servidor (Jinja2 + HTMX, web/) e /static

chamados worker (ticketflow-worker.service) ──► PostgreSQL: outbox → fila de tarefas, rotinas diárias
        │
        └─ socket Unix ──► ponte do WhatsApp (ticketflow-whatsapp.service, Node + Baileys) ──► WhatsApp
```

- **Um programa**, um **monólito modular** em Python (FastAPI), que na produção roda em vários workers do uvicorn. Por isso nada fica na memória de um processo: sessões, presença no chamado e limite de login ficam no banco. Ele serve a API e também a interface web, **na mesma origem**: sem CORS e com o cookie de sessão funcionando sem configuração extra ([ADR 0010](docs/adr/0010-producao-systemd.md)). As telas são renderizadas pelo próprio FastAPI (3.11); não há build de interface (o Node só roda a ponte do WhatsApp, 3.15).
- **Um banco**, o PostgreSQL, que guarda tudo: dados, sessões, auditoria, histórico, configurações, o logotipo, o outbox e a fila de tarefas. Não há Redis, fila externa nem armazenamento de objetos.
- **Regras só no backend:** as telas chamam as funções da API ou os services e só montam o HTML; toda regra de negócio e toda decisão de permissão ficam nos módulos.
- **Uma instalação por empresa** ([ADR 0005](docs/adr/0005-instalacao-por-empresa.md)): não existe `tenant_id`.

Os anexos ficam em disco, em `FILES_DIR` (3.5.1). Um segundo processo, o **worker** (`chamados worker`), consome o outbox e a fila de tarefas e roda as rotinas diárias (3.12). Um terceiro, a **ponte do WhatsApp** (`whatsapp-bridge/`, em Node), mantém os números ligados pelo QR code; o worker grava o que chega por ela (3.15).

## 2. Mapa do repositório

```
.
├── ARCHITECTURE.md        este guia
├── README.md              apresentação e "como rodar"
├── CLAUDE.md              regras de trabalho (commits na main, não reiniciar o serviço)
├── CHANGELOG.md           notas para quem administra uma instalação
├── update.sh              atualização de uma instalação de produção (seção 8)
├── install.sh             instalação de produção num Ubuntu 24.04 novo, direto do GitHub (sem
│                          testes, bench, docs e scripts de desenvolvimento: checkout esparso)
├── docs/                  requisitos, regras de negócio, telas, manual do servidor, ADRs
├── backend/               API (Python 3.12, FastAPI, SQLAlchemy 2, Alembic)
│   ├── pyproject.toml     dependências (uv) e configuração de ruff, mypy, pytest, coverage
│   ├── migrations/        Alembic: env.py e versions/ (a base 0047 e as que vierem depois)
│   ├── src/chamados/      código (seção 3); as telas do servidor ficam em web/ (3.11)
│   ├── tests/             pytest por área: unidade, api, telas, banco, worker (seção 7)
│   └── bench/             benchmark: tempo e precisão com 50 mil chamados (seção 7.1)
├── scripts/               check.sh, install-hooks.sh, instalar-servico-dev.sh, css.sh,
│                          vendor-tiptap.sh (o único uso de Node, só para trocar a versão do Tiptap),
│                          preparar-maquina-dev.sh (Ubuntu 24.04 novo pronto para desenvolver)
├── whatsapp-bridge/       ponte do WhatsApp (Node 22 + Baileys, 3.15): bridge.js, content.js, media.js, queue.js
│                          e os testes (node --test); as dependências no package-lock.json
└── deploy/                units do systemd (app, worker e a ponte do WhatsApp) e nginx.conf
```

Convenção de nomes ([ADR 0001](docs/adr/0001-registro-de-decisoes.md)): **código, banco e API em inglês** (`ticket`, `assignee`); **documentação, mensagens, testes e comentários em português**. No JavaScript das telas (`web/static/js/`), variáveis, funções e atributos `data-*` também estão em português (`escolherCliente`, `data-envia-ao-mudar`).

---

## 3. Backend (`backend/src/chamados/`)

```
chamados/
├── main.py              create_app(): monta a API em /api/v1 e as telas do servidor
├── config.py            Settings (pydantic-settings): variáveis de ambiente e .env
├── cli.py               comando `chamados` (db, admin create, token, attachments purge, worker, openapi)
├── core/                peças sem domínio, usadas por todos os módulos
│   ├── errors.py        respostas de erro RFC 9457, traduzidas pelo idioma da requisição
│   ├── i18n.py          idiomas (pt-BR, en), Accept-Language e catálogo de mensagens
│   ├── permissions.py   catálogo de permissões, papéis, Actor e can()
│   ├── text.py          texto dos formulários: optional_text() e required_text()
│   ├── timezone.py      LOCAL_TZ: o fuso da máquina (TZ ou /etc/localtime; sem eles, UTC)
│   ├── logging.py       structlog em stdout (journald); json em produção
│   ├── security_headers.py  middleware ASGI: Permissions-Policy e COOP em todas as respostas
│   └── health.py        GET /api/health (aplicação + banco)
├── db/
│   ├── base.py          Base declarativa + convenção de nomes das constraints
│   ├── engine.py        engine assíncrona (psycopg 3)
│   ├── session.py       sessão por requisição: dependência DB
│   └── models.py        importa todos os modelos (Alembic e relacionamentos por nome)
├── modules/             um pacote por área de domínio (3.3)
└── web/                 telas renderizadas no servidor: Jinja2, HTMX, Tailwind (3.11)
```

### 3.1 Caminho de uma requisição

```
HTTP ─► rota (router.py) ─► dependências ─► service.py / regras ─► modelos SQLAlchemy ─► PostgreSQL
            │                  │
            │                  ├─ DB: AsyncSession da requisição (db/session.py)
            │                  ├─ CurrentAuth: sessão + usuário + Actor (identity/deps.py)
            │                  └─ require(P.X): permissão global exigida pela rota
            └─ schemas Pydantic na entrada e na saída (response_model)
```

1. `main.create_app()` cria a aplicação, registra os tratadores de erro, inclui os routers de cada módulo sob `/api/v1`, devolve 404 em JSON para qualquer `/api/*` desconhecido e, por último, monta `/static` e as telas do servidor (3.11); um endereço desconhecido fora de `/api` mostra a página de erro. O lifespan cria a engine e o servidor MCP e, por último, roda `gc.collect()` + `gc.freeze()`: os objetos da subida, que vivem até o fim do processo, saem da varredura do coletor, cujas coletas completas (~60 ms) caíam numa requisição qualquer e pesavam no p95 das telas pesadas (DES-06). Cada worker do uvicorn faz o próprio.
2. **Autenticação** (`identity/deps.py`, `get_auth`): com `Authorization: Bearer`, vale o token de API (abaixo); sem ele, lê o cookie de sessão, confere o CSRF em métodos que alteram dados, **relê o usuário e os grupos a cada requisição**, numa consulta só (`load_session`; mudanças de papel valem na hora), e monta o `Actor`. Com a senha provisória (`must_change_password`), só três rotas funcionam até a troca. O `Auth` leva `session` **ou** `token` (os services só usam `user` e `actor`); o que só faz sentido na interface (sair, trocar a senha) pede `require_session()`.
   - **Token de API** (`api_tokens`, docs/05): age em nome de um usuário, com as permissões e a visibilidade dele; sem cookie e sem CSRF. Cada token tem uma lista de permissões `área.ação` (`api_tokens.permissions`; catálogo em `identity/token_access.py`: Chamados, Clientes, Usuários, Grupos, Categorias e status, Relatórios, Configurações e Auditoria, cada uma com as ações que fazem sentido entre ver, criar, editar e excluir). `_token_auth` confere a permissão que a rota pede (`token_access.ROUTES`, por método e caminho da rota no módulo); rota fora da tabela recusa qualquer token, e o teste `test_toda_rota_da_api_tem_a_permissao_do_token` obriga a incluir as novas. As listas de apoio (`GET /me`, `/teams`, `/categories`, `/statuses`, `/resolution-codes`, `/clients/options`, `/work-hours`) qualquer token lê; `PATCH /me` e as rotas de tokens, nenhum. O token nunca faz mais que o dono: depois da tabela, valem o `require(P.X)` da rota, as regras do chamado e a visibilidade. No banco fica só o SHA-256; o valor (`tf_…`) aparece uma vez, na criação: pela tela `/admin/tokens` (rotas `/admin/api-tokens`) ou pelo `chamados token create`. Criar, mudar as permissões e revogar ficam em `identity/tokens.py` (`issue_api_token`, `set_api_token_permissions`, `revoke_api_token`), com a auditoria (`api_token.created`, `.updated`, `.revoked`). Só quem tem `admin.users` cria (no próprio nome), vê os tokens ativos de todos, muda as permissões (o valor continua o mesmo) e revoga qualquer um; nenhum token entra nessas rotas. Usuário inativo ou excluído, token revogado ou vencido: 401. Desativar ou excluir a pessoa também revoga os tokens dela (`revoke_user_api_tokens`, com a auditoria): reativar a conta não traz de volta um token que pode ter vazado. Trocar a senha não revoga.
   - **`Idempotency-Key`** (`identity/idempotency.py`, um middleware ASGI, porque só ele vê a resposta inteira): num `POST` em `/api/` com `Authorization` e a chave, a primeira resposta de sucesso (2xx) fica em `idempotency_keys` e volta igual, com `Idempotent-Replayed: true`, para a mesma chave do mesmo token, sem executar de novo. Mesma chave com outro corpo: 422; a primeira ainda em andamento: 409 (parada há mais de 5 min, a nova assume); erro não fica guardado. Opcional; só age com um token válido (sem ele, a requisição segue e o app responde 401, então um token revogado não recebe a resposta guardada); pela interface (sessão) e nas rotas `/api/v1/auth/`, ignorada; o `Set-Cookie` nunca é guardado.
3. **Rota → service:** rotas simples (cadastros) fazem o trabalho no próprio `router.py`; quando há regra de negócio, a rota delega a um `service.py`. Não existe camada de *repository*: os services usam o SQLAlchemy diretamente. Nos chamados, a montagem das respostas de leitura (lista, detalhe, tarefas, histórico) fica em `queries.py`, sem objetos HTTP de resposta: a API, as telas e as integrações que vierem a usam igual.
4. **Transação:** cada operação faz um único `commit` no fim. Histórico (`ticket_events`) e auditoria (`audit_log`) entram na **mesma transação** da mudança.
5. **Erros:** qualquer `HTTPException(status, "mensagem em português")` vira Problem Details (`{"type", "title", "status", "detail"}`) em `core/errors.py`, com `title` e `detail` traduzidos para o idioma do `Accept-Language` (3.6). Erros de validação viram 422 com a lista `errors`; exceções não tratadas viram 500 e vão para o log. Os services também sinalizam a recusa de uma regra com `HTTPException` (o status já diz o tipo: 403, 404, 409, 412, 422); é o erro de domínio do projeto, de propósito, sem uma hierarquia própria de exceções. Quem chama um service sem HTTP traduz a mensagem: as telas com `Page.api_message()`, e um adaptador novo (ex.: um servidor MCP) faz o mesmo com `core.i18n.translate`.

### 3.2 Configuração (`config.py`)

Variáveis de ambiente (em produção, `/etc/ticketflow/env`; em desenvolvimento, `backend/.env`):

| Variável | Padrão | Uso |
|----------|--------|-----|
| `DATABASE_URL` | `postgresql+psycopg://chamados:chamados@localhost:5432/chamados` | Banco |
| `LOG_LEVEL`, `LOG_FORMAT` | `INFO`, `json` | Logs (`console` em desenvolvimento) |
| `APP_BASE_URL` | `http://localhost:8000` | Endereço usado nos links dos e-mails |
| `COOKIE_SECURE` | `true` | Cookie só em HTTPS (desligar sem HTTPS) |
| `SESSION_IDLE_HOURS`, `SESSION_MAX_DAYS` | `8`, `7` | Expiração das sessões |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_STARTTLS`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | sem `SMTP_HOST` | Sem SMTP, o destinatário e o assunto dos e-mails vão para o log |
| `LOG_EMAIL_BODY` | `false` | Sem SMTP, também o corpo vai para o log (com os links de convite e de redefinição, que dão acesso à conta): só no desenvolvimento (`.env.example`) |
| `FILES_DIR` | `/var/lib/ticketflow/files` | Anexos (só o usuário do serviço acessa; o backup, fora do programa, copia junto com o banco) |
| `WHATSAPP_DIR` | `/var/lib/ticketflow/whatsapp` | Pasta da ponte do WhatsApp: o socket `bridge.sock`, as sessões (`sessions/<id>`), a fila (`queue.sqlite`) e os arquivos do chat (`media/`). A mesma variável vale para a ponte (3.15) |

### 3.3 Módulos

| Módulo | Arquivos | Responsabilidade | Rotas |
|--------|----------|------------------|-------|
| `identity` | `models` (User, UserSession, AuthToken, ApiToken, IdempotencyKey), `router` (login, `/me`), `admin_router` (usuários), `admin_tokens` (tokens de API), `deps`, `sessions`, `passwords`, `tokens` (segredos e tokens de API), `profile` (a foto do perfil), `idempotency` (middleware da `Idempotency-Key`), `ratelimit`, `service` (convites e e-mails), `schemas` | Login, sessões e CSRF, senhas (Argon2id), convite e redefinição, força bruta, usuários, idioma e perfil da pessoa | `/auth/*`, `/me`, `/users`, `/admin/api-tokens` |
| `organization` | `models` (Role, Team, TeamMember), `router` | Papéis, grupos e membros | `/teams` |
| `catalog` | `models` (Category, TicketStatus, ResolutionCode), `router` | Árvore de categorias (até 3 níveis; sem tela desde que saíram dos chamados), status por `kind`, códigos de resolução | `/categories`, `/statuses`, `/resolution-codes` |
| `clients` | `models` (Client), `router`, `documents` (CPF, CNPJ alfanumérico, telefone, CEP) | Cadastro de clientes pessoa física e jurídica, com contato e endereço; sem exclusão (inativa) | `/clients` |
| `tickets` | `models`, `schemas`, `router`, `service`, `queries` (leituras montadas nos schemas de saída), `rules`, `visibility`, `presence` (quem mais está vendo) | Chamados, comentários, atribuição (um ou mais responsáveis), transferência, transições e histórico | `/tickets/*` |
| `system` | `models` (SystemSetting, WorkSchedule), `router`, `service`, `work_hours` (expediente e vigências), `company` (dados da empresa e as linhas do cabeçalho dos PDFs) | Configurações da instalação: idioma padrão, cores, logotipos, dados da empresa, expediente, filtros da tela de Relatórios; idioma efetivo de um usuário | `/branding`, `/admin/settings`, `/work-hours` |
| `audit` | `models` (AuditLog), `service` (`record()`), `router` | Auditoria de login e administração | `/admin/audit-log` |
| `attachments` | `models` (Attachment), `router`, `service` (vínculo, lista, limpeza), `files` (tipos aceitos, limites, nome saneado), `storage` (disco) | Anexos dos chamados: envio em duas etapas, download com a permissão do chamado | `/uploads`, `/attachments/{id}` |
| `reports` | `models` (ReportExport), `schemas`, `service` (escopo, dados do período, horas fora do expediente), `builder` (os blocos e as abas prontas), `history` (o Histórico e a cascata da aba Clientes), `model_pdf` (ReportLab: PDF de uma aba e o da API), `csv_export`, `client_panel` (o painel do papel Cliente), `router` | Relatórios de horas: por pessoa, cliente e dia, horas extras, PDF e CSV; as abas prontas feitas de blocos (3.7.2); o painel do papel Cliente (3.4.1) | `/reports`, `/reports/options`, `/reports/pdf`, `/reports/csv` |
| `appointments` | `models` (Appointment, AppointmentAttendee), `service` | Agenda: compromissos, participantes, o chamado ligado e o aviso de 15 minutos antes (3.7.3) | — (só a tela `/agenda`) |
| `notifications` | `email` (`Mailer`), `handlers` (quem recebe o quê), `messages` (textos), `tasks` (envio pelo worker) | E-mail por SMTP ou para o log; notificações dos chamados (3.13) | — |
| `mcp_server` | `server` (ferramentas, `running()` no lifespan, rota `Endpoint`) | Servidor MCP para assistentes de IA, com o token de API da pessoa (3.14) | `/mcp` (fora de `/api`) |
| `whatsapp` | `models` (WhatsAppChannel, WhatsAppChannelManager, WhatsAppChat, WhatsAppMessage), `service` (acesso, envio, o que chega da ponte, administração dos números), `bridge` (cliente da ponte pelo socket Unix), `consumer` (os eventos da ponte, dentro do worker) | Chat do WhatsApp (3.15) | — (só as telas `/whatsapp` e `/admin/whatsapp`) |
| `internal_chat` | `models` (InternalChat, InternalChatMember, InternalMessage), `service` (quem aparece, conversas, envio, ticks, responder, encaminhar, apagar, fixadas) | Chat interno entre as pessoas do TicketFlow (3.15.1) | — (só a tela `/whatsapp/interno`) |
| `quick_replies` | `models` (QuickReply), `service` (as da pessoa: listar, criar, editar, apagar) | Mensagens rápidas de cada pessoa no chat, chamadas por `//atalho` (3.15) | — (só a janela do chat, `/whatsapp/rapidas`) |
| `jobs` | `models` (OutboxEvent, Job), `service` (outbox, fila, repasse, agenda, limpeza), `worker` (loop, tarefas, rotinas, handlers) | Outbox de eventos, fila de tarefas e o processo `chamados worker` (3.12) | — |

Os módulos podem importar modelos e services uns dos outros (por exemplo, `tickets` usa `catalog`, `organization` e `identity`), mas **a decisão de permissão de um chamado só acontece em `tickets`** e **o registro na auditoria só por `audit.service.record()`**.

A lista completa de rotas, com os schemas, está em `/api/openapi.json` e sai em arquivo por `chamados openapi`; a documentação interativa (Swagger) fica desligada, porque carrega scripts de uma CDN na mesma origem das telas. As convenções da API (paginação por cursor, `public_id`, Problem Details) estão em [docs/05](docs/05-api.md).

### 3.4 Permissões: três peças

As regras do [docs/08](docs/08-organizacao-e-permissoes.md) estão em três lugares, cada um com um papel:

| Peça | Arquivo | Responde | Usada em |
|------|---------|----------|----------|
| `can(actor, P.X, team_id)` | `core/permissions.py` | "Este papel tem esta permissão (no grupo, se ela depende de supervisão)?" | `require(P.X)` nas rotas de administração; dentro de `allowed_actions` |
| `allowed_actions(actor, TicketState)` | `tickets/rules.py` | "O que esta pessoa pode fazer **neste** chamado agora?" (editar, assumir, transferir, concluir…) | Todo service de chamado (`service.require(auth, ticket, "acao")`) e o campo `allowed_actions` do detalhe |
| `ticket_visibility_filter(actor)` | `tickets/visibility.py` | "Quais chamados esta pessoa vê?" (cláusula SQL) | **Toda** leitura de chamados: lista, detalhe, comentários, histórico |

- `Actor` (dataclass imutável) leva `user_id`, papel, grupos, grupos supervisionados e `manages_clients` (membro do grupo marcado, `teams.manages_clients`, o Administradores da instalação: dá `client.view` e `client.manage`, 3.7.1). É montado a cada requisição em `identity/deps.py`.
- As permissões marcadas com 👤 no docs/08 (`SUPERVISOR` em `permissions.py`) valem só para quem supervisiona o grupo do chamado.
- `rules.py` é **puro** (sem banco), por isso os testes são tabelados: perfil × situação → ações esperadas.
- O detalhe responde **403** quando o chamado existe mas não é visível e **404** quando não existe. O acesso de admin ou auditor a um chamado confidencial, fora das regras 1, 3 e 4, vai para a auditoria.
- A interface **nunca decide**: ela só mostra ou esconde botões conforme `allowed_actions` e `me.permissions`.
- **As permissões em vigor vêm do código** (`ROLES` em `core/permissions.py`, pelo código do papel do usuário). A tabela `roles` também guarda a lista de cada papel (cópia gravada pela migração base, em `SYSTEM_ROLES`; um teste confere), mas ainda não é lida: ela prepara os papéis personalizados de depois da v1.0.

### 3.4.1 Papel Cliente

Quem é de uma empresa atendida ([docs/08 §8.2](docs/08-organizacao-e-permissoes.md#82-papéis-globais)): o papel `client` (`CLIENT_ROLE`), sem nenhuma permissão, com a empresa em `users.client_id` (`Actor.client_id`). O bloqueio fica em três pontos, e não em cada rota:

- **Telas:** `get_logged_page` leva a pessoa para `/painel` (`CLIENT_PANEL`) em qualquer tela fora de `ALLOWED_TO_CLIENTS` (o painel, trocar a senha, sair, idioma e Meu perfil). `page.is_client` deixa no menu só o Painel e tira a busca.
- **API:** `get_auth` responde 403 fora das rotas que a senha provisória também deixa (`/me`, trocar a senha, sair), e `load_api_token` não aceita o token de quem tem o papel (a API, o MCP e a `Idempotency-Key` passam por ele).
- **Chamados:** `ticket_visibility_filter` dá ao papel só os chamados com `client_id` da empresa dele, todos (regra 7).

O cadastro (`identity/admin_router`) exige a empresa no papel e a apaga nos outros; o papel não entra em grupos (no registro e no `PUT` de membro, 422; mudar para Cliente quem está num grupo, 409). A tela é `web/client_panel.py`, com os números de `reports/client_panel.py` (docs/14 §14.9).

### 3.5 Chamados (`modules/tickets/`)

- **Identificação:** `id` interno (bigint), `public_id` (UUID, exposto) e `number` (sequência `ticket_number_seq`, começa em 1000). As rotas aceitam o número ou o UUID (`/tickets/1234`).
- **Status:** a tabela `ticket_statuses` tem um `kind` fixo (`open`, `waiting`, `delivered`, `closed`, `canceled`, `approval`); `delivered` é o Entregue, a revisão do supervisor. As regras usam só o `kind`, e cada mudança vai para o status padrão do `kind` de destino.
- **Transições:** `rules.TRANSITIONS` define, para cada ação (`wait`, `resume`, `close`, `reopen`, `cancel`), de quais `kind` se sai, para qual se vai, quem pode e se exige comentário ou código de resolução. O comentário da transição é gravado como comentário do chamado; o de conclusão leva `is_solution`.
- **Sem prioridade:** chamados não têm prioridade, impacto nem urgência (removidos antes da migração base). Eventos antigos com essas mudanças continuam no histórico.
- **Status personalizados:** o admin cria (nome + `kind`: open, waiting, delivered, closed, canceled), renomeia, ordena (`PUT /statuses/order`) e remove em Configurações (`admin.settings`). O `kind` não muda depois de criado. Cada `kind` precisa de ao menos um status; ao remover, os chamados vão para o padrão do mesmo `kind`, e se o removido era o padrão o próximo da lista assume. O primeiro status criado de um `kind` vira o padrão. Ações em `audit_log` (`ticket_status.*`).
- **Status no formulário:** além das transições do fluxo, a ação `set_status` (quem tem `ticket.transition` no grupo) escolhe qualquer status no registro (`status_id`, padrão Pendente) e na edição, sem comentário nem código de resolução. `_apply_status` acerta `closed_at` e `canceled_at` e conta a reabertura ao sair de um `closed`. Com `finished_at` (qualquer data, menos no futuro) junto de um `status_id` concluído ou cancelado, diferente do atual, essa é a data gravada, e ela vai no evento; o quadro a usa no mês passado. Sem mudar o status, o `finished_at` corrige a data do chamado já concluído ou cancelado (`closed_at` ou `canceled_at`, com as mesmas permissões da mudança de status), com evento `ticket.updated`; no detalhe, o campo "Concluído em" (ou "Cancelado em") fica abaixo do status, com a data da mudança, e o Salvar envia a `POST /chamados/{n}/conclusao`. Data informada (na mudança ou na correção) antes do `created_at`, do `started_at` ou do `done_at` de tarefas: `_pull_back` leva todos para ela (o trabalho do mês passado registrado depois conta no mês da conclusão), com o evento `ticket.dates_pulled_back` (`to` e, em `before`, as datas de antes; as das tarefas por id). Corrigida para depois, nada volta. Tarefa nova ou editada num chamado concluído ou cancelado também não fica depois da conclusão (`_not_after_finish`). O evento é `ticket.status_changed` sem `action`. Para um status `closed`, a ação também exige `set_status_closed`, que só o supervisor do grupo e o admin têm (o agente entrega, e o supervisor conclui); no registro, um `status_id` `closed` também exige ser supervisor do grupo ou admin.
- **Categoria:** opcional e fora dos formulários do chamado (continua na API e no cadastro). Sem categoria, o grupo é obrigatório e o tipo é `incident`; `category_id: null` no PATCH tira a categoria.
- **Início:** `started_at` é quando o trabalho começou. Sem valor no registro, vale a hora do registro; a pessoa pode informar outra (nunca no futuro, com 5 minutos de folga para o relógio) e alterar depois, com evento no histórico. Na interface, o campo de data e hora acompanha a hora atual até ser mudado.
- **Cliente e contato:** para quem é o trabalho. `client_id` é **obrigatório** no registro e só aceita cliente ativo (um cliente inativado depois continua nos chamados antigos); no PATCH troca, mas `null` é recusado (422). A obrigação fica só na API: o banco aceita chamados antigos sem cliente (os relatórios os agrupam como "sem cliente"). O **contato** (quem pediu) é texto livre e fica em `beneficiary_name`, a antiga "pessoa atendida". Na interface, o campo de cliente (`client_picker` em `web/templates/_fields.html`) busca em `/clientes/opcoes`, que chama `GET /clients/options` (qualquer pessoa logada; só clientes ativos, só o id e o nome, busca pelo nome ou nome fantasia).
- **Histórico:** fica só no banco e em `GET /tickets/{id}/events`; a linha do tempo da tela mostra só o registro e os comentários (decisão do usuário, 2026-10-13). Cada mudança chama `service.add_event()`, que grava em `ticket_events` com `payload` (antes/depois, com id **e nome** das referências na data do evento) e, na mesma transação, no `outbox` (3.12). Feita fora da interface, a mudança leva `via` no payload (`"api"`, por um token de API; `Auth.via`); pela interface, não há `via`. A tabela **só aceita inserção**: uma trigger da migração base recusa `UPDATE` e `DELETE`. O comentário novo não vai para o histórico, mas vai para o outbox (`comment.created`, gravado por `_comment()`).
- **Responsável obrigatório:** todo chamado tem responsável (`tickets.assignee_id` NOT NULL); não há fila de não atribuídos nem "devolver à fila". O registro exige `assignee` (`"me"` ou um membro ativo do grupo); é nos próprios grupos, e quem tem `ticket.view_all` (admin) registra em qualquer grupo ativo, mas só fica como responsável se for membro dele; `POST /assign` só troca de responsável, e a transferência exige `assignee_id`, um membro ativo do grupo de destino.
- **Quem sai não leva chamados abertos:** excluir ou desativar um usuário (todos os grupos) e tirá-lo de um grupo (só os chamados daquele grupo) chamam `service.release()` na mesma transação: nos chamados abertos (`open`/`waiting`/`delivered`), quem era um dos responsáveis sai da lista; no lugar do principal fica o próximo da lista ou, sem ninguém, um supervisor ativo do grupo (o primeiro em ordem alfabética), que recebe o e-mail de atribuição. O evento é `ticket.assignees_changed`, com quem fez a ação de administração. Sem supervisor, o chamado continua com a pessoa, e a tela de administração mostra os números (`service.still_assigned`).
- **Mais de um responsável:** `tickets.assignee_id` é o responsável principal e `ticket_co_assignees` guarda os demais (no registro, `co_assignee_ids`; depois, `PUT /assignees` com a lista inteira, por quem tem `assign_others`; quem entra é sempre membro ativo do grupo). No `PUT`, quem já era responsável e saiu do grupo pode ficar ou sair, o principal continua se estiver na lista, senão o primeiro assume; o evento é `ticket.assignees_changed` (`added`, `removed` e, se o principal mudou, `assignee`). Para regras, visibilidade (regra 3), fila Meus, aviso de novidade e o filtro por responsável, todos contam igual (`visibility.assigned_to`). Transferir tira os demais; trocar o principal os mantém. A interface envia quem registra como principal, se estiver na lista, senão a primeira pessoa; na lateral do chamado, "Atribuir a" acrescenta uma pessoa ou o grupo todo, e cada responsável tem um botão para sair (menos o último).
- **Grupos que atuaram:** `ticket_teams` recebe o grupo na criação e a cada transferência; alimenta a regra 2 da visibilidade.
- **Tarefas (comentários):** o autor edita (texto, tempo, `done_at`) e remove (`DELETE`, só marca `deleted_at`; evento `comment.deleted` com o texto e o tempo) a qualquer momento. Toda leitura de comentários (lista, tempo gasto, busca, novidades, anexos do detalhe) ignora os removidos; a lista ordena por `done_at`.
- **Tempo gasto:** cada comentário (andamento) pode ter `time_spent_minutes` (opcional, 1 a 60 000), no comentar, na mudança de status (vai no comentário da transição; sem comentário, 422) e na edição (o valor anterior vai em `before_time_spent_minutes` do `comment.edited`). O detalhe traz `time_spent_minutes` (total) e `time_by_person` (soma por autor, `service.time_by_person`), mostrados na lateral.
- **Sem observadores nem menções:** removidos em 2026-11-16 (migração `0050`). "@Nome" num texto é só texto: não avisa nem dá acesso. Os eventos antigos (`watcher.added`, `watcher.removed`) continuam no histórico.
- **Lista:** ordenação padrão (mais novo primeiro) com paginação por cursor (base64 de data e id). Ordenada por uma coluna (`sort`, `service.SORTS`: o cabeçalho da tela), o cursor passa a ser a posição (base64 do offset), porque o valor da coluna muda; textos com a colação `und-x-icu`, igual em qualquer servidor, e o tempo gasto somado de uma vez (um `GROUP BY`), não chamado a chamado. Filtros: `team`, `assignee` (`me` ou o id), `status` (kinds) e `q`. A tela pagina por número (`?pagina=N`, com `offset` e o total de `count_tickets`, que usa os mesmos filtros de `_list_filters`); o tamanho da página vem das Configurações (`ticket_list`, 3.7).
- **Total de horas na lista:** cada item traz `time_spent_minutes` (`service.time_spent()`, subconsulta da soma das tarefas não removidas).
- **Status em massa:** `POST /tickets/bulk/status` (`numbers`, `status_id`; até 200). Cada chamado passa por `load` (visibilidade), pela ação `bulk` (`ticket.bulk`: supervisor do grupo ou admin) e por `_change_status` (as mesmas regras do `set_status`, inclusive a revisão). Os que falham voltam em `failed`, com o motivo traduzido; os demais mudam numa transação só.
- **Filas:** o parâmetro `view` da lista (`service.view_filter`): `mine` (sou o responsável, `open`/`waiting`/`delivered`), `waiting` (meus grupos, `waiting`/`delivered`) e `all` (tudo o que vejo). `GET /tickets/counts` conta as duas primeiras e os em andamento numa consulta só.
- **Novidade:** comentário de outra pessoa depois da minha última visita (`has_news` em cada item da lista, mostrado como ícone ao lado do título). A visita fica em `ticket_reads` e é gravada pelo `GET /tickets/{id}` (`service.mark_read`). A reabertura exige comentário, por isso também vira novidade.
- **Busca (`q`):** `search_vector` (colunas geradas, índice GIN) em `tickets` (título peso A, descrição peso B) e em `ticket_comments`, na configuração `pt_br` (português sem acentos). Cada palavra vira prefixo (`impress:*`) e todas precisam aparecer. Também acha pelo número (`1234` ou `#1234`), pelo nome do cliente e pelo contato (`unaccent` + `ILIKE`). Passa pelo filtro de visibilidade como qualquer leitura.
- **`ETag` (concorrência):** `service.etag()` é um hash dos campos que o `PATCH` altera (`EDIT_FIELDS` + `status_id`): tarefas e responsáveis não o mudam. Sai no header `ETag` do `GET /tickets/{id}` e do `PATCH`, e no campo `etag` do detalhe. O `PATCH` com `If-Match` relê esses campos com a linha travada (`FOR UPDATE`) e responde **412** se mudaram; sem `If-Match`, grava como antes (opcional, para não quebrar integrações). `If-Match: *` passa.
- **Quem mais está vendo:** `presence.touch()`, na tabela `ticket_presence` (UNLOGGED: dado passageiro): quem abriu ou perguntou nos últimos 45 s. No banco, e não na memória, porque a API roda com vários workers (seção 8); as linhas vencidas saem a cada pergunta. Tarefas novas desde a última que a tela mostrava: `service.comments_since()` (de outras pessoas, não removidas).

### 3.5.1 Anexos (`modules/attachments/`)

- **Duas etapas** ([docs/11 §11.4](docs/11-anexos-e-arquivos.md#114-fluxo-de-envio-em-duas-etapas)): `POST /uploads` (multipart, campo `file`) guarda o arquivo sem dono e devolve o id; o registro, o comentário, a mudança de status e a edição (da descrição ou de um comentário) recebem `attachment_ids` e chamam `attachments.service.link()`. Só quem enviou vincula, e uma vez só; o que já está no mesmo lugar é ignorado (a edição manda de novo as imagens que o texto já tinha).
- **Enviar** exige `ticket.comment` ou `ticket.create`; o vínculo passa pelo `allowed_actions` da ação (comentar, editar…). **Baixar** (`GET /attachments/{id}`) passa por `tickets.service.load`, ou seja, pela visibilidade do chamado; um envio ainda sem dono só quem enviou baixa. Download de chamado confidencial vai para a auditoria.
- **Tipos** (`files.py`): lista fechada de extensões, conferidas pelos primeiros bytes (PNG, JPEG, PDF, ZIP dos formatos Office/ODF…; os de texto não podem ter byte nulo). O `content_type` gravado vem da extensão conferida, nunca do navegador. Zip, 7z, Office com macro, executáveis, html e svg são recusados.
- **Limites:** 25 MB por arquivo (413), 10 por envio, 200 MB por chamado e 2 GB de envios ainda não vinculados por pessoa (`MAX_PENDING_PER_USER`, 413 sem gravar nada): sem ele, alguém logado enviaria sem parar, sem salvar, e encheria o disco antes da limpeza de 24 h. A soma usa o índice parcial `attachments_orphans_idx`; dois envios ao mesmo tempo podem passar um pouco do limite, sem trava.
- **Disco** (`storage.py`): `FILES_DIR/attachments/AAAA/MM/<uuid>`, gravado num temporário e renomeado; o nome original (saneado) e o SHA-256 ficam só no banco.
- **Download:** `inline` para imagens e PDF, `attachment` para o resto, com `X-Content-Type-Options: nosniff` e `Content-Security-Policy: sandbox`.
- **Limpeza:** a rotina diária `attachments.purge` do worker (3.12) apaga os envios sem dono há mais de 24 h; `chamados attachments purge` faz o mesmo à mão.
- O detalhe do chamado traz `attachments` (do registro e de todos os comentários, com `comment_id`); a interface mostra cada anexo no seu comentário e todos na lateral.

### 3.6 Idiomas (backend)

- Idiomas: `pt-BR` (padrão) e `en` (`core/i18n.py`).
- **Mensagens:** são escritas em português no código. `core/errors.py` traduz `title` e `detail` pelo catálogo `EN` quando o `Accept-Language` pede inglês; nas telas, `Page.api_message()` traduz pelo idioma da pessoa. Um teste percorre o código (AST) e falha se alguma mensagem de `HTTPException` não estiver no catálogo.
- **E-mails:** textos em `identity/service.EMAILS` (convite, redefinição, bloqueio) e em `notifications/messages.TEXTS` (chamados), por idioma. O idioma é o de quem recebe: `users.locale` ou o padrão do sistema (`system.service.user_locale`).

### 3.7 Configurações (`modules/system/`)

- Tabela `settings` com chave e valor (jsonb). Sem a linha, vale o padrão. Chaves: `locale`, `colors` (`brand`, `neutral`, `background`), `logo` e `report_logo` (o do aplicativo e o dos PDFs de relatório; imagem em base64, tipo e sha256), `company` (os dados da empresa), `report_filters` (os filtros que a tela de Relatórios mostra; sem a linha, todos; `GET`/`PUT /admin/settings/report-filters`), `ticket_list` (`page_size`: quantos chamados cada página de `/chamados` mostra, 25, 50, 75 ou 100, ou nulo: todos numa página só; sem a linha, 25; `GET`/`PUT /admin/settings/ticket-list`) e `work_hours` (só os feriados: `holidays`, que valem para todos).
- **Expediente** (`work_hours.py`, docs/14 §14.7): dias (`weekdays`, 0 = segunda), início e fim e o intervalo opcional (`break_start`–`break_end`, dentro do horário e fora do expediente), em vigências (`work_schedules`, a partir de `valid_from`; nulo, desde sempre) da instalação, de um grupo ou de uma pessoa; sem dias e horário, a vigência devolve a pessoa ou o grupo ao de cima. Precedência num dia: o da pessoa > o do grupo (de quem está em **um só** grupo ativo com expediente, pela participação atual: não há histórico de participação) > o da instalação (padrão seg–sex 08:00–18:00 com intervalo 12:00–13:30). `Calendar` (lido por `load_calendar`, uma vez por requisição: as vigências e as participações nos grupos que têm alguma) responde o expediente de (pessoa, dia) (`source`: de onde vem, e `conflict`, os grupos de quem está em dois ou mais) e a janela do dia em UTC (`window`, em cache: uma faixa, ou duas com o intervalo entre elas). Gravar uma vigência (`save_vigency`) substitui a da mesma data, e uma igual à anterior não fica gravada; `set_schedule` grava a de um grupo ou de uma pessoa com a auditoria (`team.work_hours_set`/`user.work_hours_set`, antes e depois). `GET /work-hours` (todos) responde o da instalação de hoje, com os feriados; `PUT /admin/settings/work-hours` grava uma vigência da instalação a partir de `valid_from` (sem ele, hoje) e os feriados (`settings.updated`).
- `GET /branding` é **público**: a tela de login também usa as cores, o logotipo e o idioma.
- O logotipo é servido por `GET /branding/logo?v=<hash>` (o dos relatórios, por `/branding/report-logo`), com cache permanente (o endereço muda quando a imagem muda). Só PNG, JPEG e WebP, conferidos pelos primeiros bytes; SVG é recusado porque pode conter scripts.
- O backend guarda só as **três cores**; a paleta inteira é derivada em `web/palette.py` (4.2).
- **Dados da empresa** (`company.py`): razão social e CNPJ obrigatórios, o resto opcional, normalizados como os dos clientes (`clients/documents.py`, que também formata CNPJ, telefone e CEP para exibir, nas telas e no PDF). `GET`/`PUT /admin/settings/company` (auditoria `settings.company_changed`, só os campos). `letterhead()` dá as linhas do cabeçalho dos PDFs de relatório (`model_pdf._heading`, à direita do logotipo), lidas por `get_letterhead` em quem gera o PDF (a tela e a API).

### 3.7.1 Clientes (`modules/clients/`)

- Pessoa física (`person`: CPF, RG, nascimento) ou jurídica (`company`: CNPJ, nome fantasia, inscrições estadual e municipal, pessoa de contato). Os campos do outro tipo ficam nulos.
- Obrigatórios: nome completo e CPF (PF) ou razão social, nome fantasia e CNPJ (PJ), mais CEP, cidade e UF (a API confere; o banco aceita cadastros antigos sem eles). O CPF/CNPJ é validado e único (restrição no banco); o nome também não repete (a API compara sem maiúsculas, acentos e espaços a mais).
- Documentos, telefones e CEP são gravados sem pontuação; a interface formata (`web/formatting.py` na tela e `static/js/clientes.js` enquanto se digita). O CNPJ aceita o formato alfanumérico (julho de 2026): mesmo cálculo dos dígitos, com o valor de cada caractere = ASCII − 48.
- A validação fica no router (`_clean`), com mensagens do catálogo de idiomas. O formulário envia o cadastro inteiro (`PUT`).
- Permissões: `client.view` e `client.manage`, que nenhum papel tem: valem só para membros do grupo marcado (`teams.manages_clients`, o Administradores da instalação; ativo; `Actor.manages_clients`, montado em `identity/deps.py`), mesmo com papel Administrador. Só a migração `0048` marca o grupo (não há tela nem campo na API), e renomeá-lo não tira o acesso. Os demais só escolhem o cliente pelo nome (`GET /clients/options`). A auditoria registra só **quais campos** mudaram, sem os dados pessoais.
- Contrato (opcional): `contract_type` mensal, anual ou chamado avulso (`on_demand`); `contract_hours`, as horas contratadas por mês ou por ano, obrigatórias no mensal e no anual e vazias no avulso (restrições no banco). Na tela, o bloco Contrato fica abaixo dos dados, e as horas só aparecem no mensal e no anual. Os relatórios separam as horas no plano das excedentes (3.7.2).
- Ligação com os chamados: `tickets.client_id` (3.5).

### 3.7.2 Relatórios (`modules/reports/`)

- Regras de negócio em [docs/14 §14.7](docs/14-relatorios-e-indicadores.md#147-relatórios-de-horas-pedido-do-usuário-2026-10-15) e §14.8. Tudo é calculado na hora, sem tabela de resumo: só `report_exports` (o Histórico) é gravada, e guarda os parâmetros, nunca números.
- **Arquivos:** `service` (filtros, escopo, as consultas do período, o plano do cliente, o expediente usado e `build`, os números da API), `builder` (o catálogo de visuais, agrupamentos e medidas, `ReportConfig`/`Block`, as abas prontas `BUILTINS`, os períodos relativos, a comparação e `run`, que calcula um bloco), `history` (o Histórico e a cascata da aba Clientes), `model_pdf` (só desenha), `csv_export` e `router` (a API).
- **Escopo:** `service.resolve` confere os filtros (grupo ou pessoa fora do alcance: 403) e `_own_or_supervised` restringe as linhas (`report.view_all` vê tudo; os demais, o próprio trabalho e o dos grupos supervisionados), sempre junto com `ticket_visibility_filter`.
- **Dados do período:** `service.facts(db, auth, f, want, known)` consulta só o que `want` pede: as linhas de cada `Part` e as somas de cada medida por `Group`. Horas, tarefas e contagens de chamados somam no banco (`GROUPING SETS`, `count(*) FILTER`); a hora extra, em Python (`outside_minutes`), só nas tarefas que podem tê-la (`_may_have_overtime` filtra no SQL pelas janelas do expediente); os registrados, concluídos, cancelados e em aberto vêm numa consulta só. Quem chama pede o que usa (`builder.needs(blocos)`), e o `builder.run` recusa (`ValueError`) uma parte ou soma que não veio, em vez de contar zero. `known` (`Lookups`: o expediente e os status) é lido uma vez por requisição.
- **Catálogo fechado:** nada vira SQL; cada agrupamento tem uma expressão fixa. As derivadas (`DERIVED`) são a diferença entre duas somas; sem uma delas, `None`.
- **Abas prontas:** as abas de Relatórios são as de `builder.BUILTINS`, escritas no código (não há modelos salvos nem editor). Uma aba nova é uma entrada nova ali, com a chave no `reports_state.TABS` e o nome e a descrição nos catálogos (`relatorios.abas.*`, `relatorios.descricoes.*`); o que ela precisar e o motor não tiver (um visual, um agrupamento, uma medida) entra no `builder` junto.
- **Plano do cliente:** `service.plan_usage` lê os contratos com horas e as tarefas desses clientes desde o início do mês (ou do ano) do plano, sem escopo nem filtros, e dá os minutos de cada tarefa além do plano (`TaskFact.excess`). As horas descontadas (`Filters.discount`) abatem as primeiras horas do período; o período comparado vai sem elas. A API (`GET /reports` e o CSV `clients`) dá por cliente as horas no plano e as excedentes (`ClientRow`), sem o desconto.
- **Tempo até a conclusão:** `lead` e `net_lead` só quando a conclusão é depois do registro; com o registro puxado para ela (ou depois dela), ficam vazios e fora das medianas e do CSV.
- **Hora extra:** `service.outside_minutes(done_at, minutos, calendário, pessoa)`: conta o que fica fora da janela do expediente da pessoa em cada dia que a tarefa atravessa (no fuso da máquina), no intervalo, nos dias que não são de trabalho e nos feriados. O `Report.work_hours` da API continua sendo um expediente só (o da instalação no último dia do período).
- **Textos:** os módulos não dependem dos catálogos de `web/`. A tela formata e traduz, e o `model_pdf` só desenha o que recebe; o PDF e o CSV da API, que não passam pela tela, têm os próprios textos (`model_pdf.HOURS_TEXTS`/`USE_TEXTS`, `csv_export.TEXTS`).
- **PDF:** ReportLab com a Liberation Sans embutida (`modules/reports/fonts/`, licença OFL, sem pacotes do sistema): as medidas da Helvetica, com o sinal de menos, o Δ e o latim de outras línguas, grego e cirílico (emoji e ideogramas, não). Gerado numa thread; gráficos em vetor, com as cores do modo claro da paleta. Um desenho não se divide entre as páginas: as barras vão em pedaços de até `BARS`. O frame não tem o respiro dos lados, e os blocos ocupam a largura entre as margens (`Page.width`). Só a célula que não cabe numa linha vira `Paragraph` (um por célula levava segundos numa tabela longa).
- **CSV:** UTF-8 com BOM; em português, `;` e vírgula decimal; os tempos em horas decimais e em minutos; texto que começa como fórmula (`=`, `+`, `-`, `@`) ganha um apóstrofo.
- **Auditoria:** todo PDF e CSV, da API e da tela, vai para `report.exported` (`router.record_export`), com o período e os filtros.

### 3.7.3 Agenda (`modules/appointments/`)

- **Quem vê:** cada compromisso tem o dono (`owner_id`) e os participantes (`appointment_attendees`, o dono também, sempre). A pessoa vê os compromissos em que participa; os outros respondem 404, como os que não existem. Só o dono altera e remove (403 para os demais); quem participa vê a janela só para leitura. Não há API nem auditoria: é a agenda de cada um, e remover apaga de vez.
- **Período:** `starts_at` e `ends_at` (`ends_at > starts_at`, restrição no banco). O dia inteiro (`all_day`) vai da meia-noite do primeiro dia à do dia seguinte ao último, no fuso da máquina (`all_day_period`); o formulário mostra o último dia.
- **Chamado:** opcional (`ticket_id`). Ligar passa por `tickets.service.load` (403/404 se a pessoa não vê o chamado); ao mostrar, `linked_tickets` lê o título com o `ticket_visibility_filter` de quem está vendo: o participante que não vê o chamado vê só o número. A busca do campo (`/agenda/chamados`) é a `list_tickets` da fila Todos, com `q`.
- **Participantes:** só usuários ativos, não excluídos e fora do papel Cliente (422 para os outros). A tela oferece os colegas ativos de todos os grupos.
- **Aviso:** acende `ALERT_BEFORE` (15 min) antes do início e fica até o fim do compromisso ou até a pessoa abrir a agenda (`take_alerts` grava `alert_seen_at` de quem abriu). Mudar o horário apaga o `alert_seen_at` de todos, e o aviso acende de novo. O dia inteiro não avisa. `alert_count` conta os acesos (a bolinha do menu).

### 3.8 Auditoria × histórico

| | `audit_log` | `ticket_events` |
|--|-------------|-----------------|
| O quê | Login, falhas de login, bloqueios, administração (usuários, grupos, categorias, configurações), acesso a confidencial | Tudo o que acontece **em um chamado** |
| Gravado por | `audit.service.record()` | `tickets.service.add_event()` |
| Lido por | `GET /admin/audit-log` (`audit.view`) | `GET /tickets/{id}/events` (quem vê o chamado) |

### 3.9 Banco e migrações

- **A fonte da verdade do schema são as migrações** (`backend/migrations/versions/`); o [docs/04](docs/04-modelo-de-dados.md) e o `esboco-schema.sql` são o desenho das tabelas que ainda não existem.

| Migração | Conteúdo |
|----------|----------|
| `0047` (base) | O schema inteiro em 2026-11-09, no estado final das 47 migrações anteriores (0001 a 0047): as extensões `citext`, `unaccent` e `pg_trgm` e a configuração de busca `pt_br`; todas as tabelas dos modelos, com as tabelas UNLOGGED `ticket_presence` e `login_ip_failures`, a sequence `ticket_number_seq` (número do chamado, a partir de 1000) e a trigger que deixa `ticket_events` só com inserção; os dados iniciais: os 4 papéis do sistema (`SYSTEM_ROLES`), os 5 status padrão, os 4 códigos de resolução, o administrador `admin`/`admin` com troca obrigatória da senha, no grupo Administradores, e o expediente da instalação (seg–sex, 08:00–18:00). O downgrade apaga tudo. As migrações anteriores estão no git até o commit `4ee5ada` (`git show 4ee5ada:backend/migrations/versions/`) |
| `0048` | `teams.manages_clients`: a marca do grupo que dá `client.view` e `client.manage` (3.7.1), posta no grupo chamado Administradores (sem maiúsculas nem espaços nas pontas) |
| `0049` | `appointments` e `appointment_attendees`: a agenda (3.7.3) |
| `0050` | Sem observadores nem menções: apaga `ticket_watchers` e tira `ticket.watch` dos papéis (`REMOVED_PERMISSIONS`, que o teste dos papéis desconta da lista da base). O downgrade recria a tabela vazia |
| `0051` | `api_tokens.permissions` (`text[]`) no lugar de `scope`: os tokens existentes ficam com o mesmo acesso (`read` → ver chamados e relatórios; `write` → também criar, editar e excluir nos chamados). O downgrade volta a `write` quem tem alguma permissão além de ver |
| `0052` | `users.phone`, `job_title`, `avatar` e `avatar_hash`: o perfil da pessoa (Meu perfil) |

- **Depois da base:** as próximas migrações se encadeiam a partir dela (a `0048` tem `down_revision = "0047"`, e assim por diante) e entram nesta tabela. Um banco que já estava na 0047 da cadeia antiga continua em dia (o id é o mesmo); um banco numa revisão anterior precisa primeiro chegar à 0047 com uma versão do código anterior à base.
- **Convenções:** `bigint GENERATED ALWAYS AS IDENTITY` + `public_id uuid` nas entidades expostas; `timestamptz` sempre; nomes de constraint previsíveis (`db/base.py`); nada é apagado nos cadastros (só desativado: `is_active`).
- **Compatibilidade:** só recursos do PostgreSQL **16 e 17** (`check.sh --completo` testa nos dois).
- **Sem JIT:** a engine do app (`db/engine.py`) conecta com `jit=off`. O filtro de visibilidade (vários `OR EXISTS`) infla o custo estimado, e o JIT levava ~0,7 s para compilar consultas que rodam em ~30 ms (medido pelo benchmark, 7.1). A configuração do servidor não muda; o motivo e as alternativas estão no [ADR 0012](docs/adr/0012-postgresql-sem-jit.md).
- **Prazos:** a mesma engine (do app, do worker e do CLI) conecta com `statement_timeout=60s` e `idle_in_transaction_session_timeout=5min`, fixos no código: uma consulta travada (plano ruim, espera de trava) não segura para sempre uma conexão do pool nem as travas dela (o `FOR UPDATE` do `PATCH` com `If-Match`, o advisory lock do login). 60 s é folga sobre a consulta mais lenta medida (o relatório de 12 meses, ~1,2 s no benchmark e ~4,4 s sob carga). A transação parada tem 5 min porque o PDF dos relatórios é gerado numa thread com a transação aberta (`web/reports_downloads.py`; o de 148 páginas leva ~8 s) e o ZIP da aba Clientes geral faz um PDF por cliente na mesma transação (`web/reports_all_clients.py`); o prazo conta cada pausa separadamente. O erro de prazo cai no 500 de sempre. As migrações (`migrations/env.py`) têm engine própria, sem prazo: um índice numa tabela grande pode levar minutos.
- **Nova migração:** gerar com o autogenerate do Alembic a partir dos modelos, **revisar à mão** (sequences, triggers, cargas iniciais e índices parciais não são detectados) e conferir que o `downgrade` funciona. O teste `test_migrations` desce até a base e sobe de novo.

### 3.10 Comando `chamados` (`cli.py`)

| Comando | Faz |
|---------|-----|
| `chamados db upgrade [rev]` / `downgrade rev` / `current` | Migrações |
| `chamados admin create --email … --name …` | Cria um administrador e mostra o link para definir a senha (recuperação de acesso) |
| `chamados token create --user … --name … [--read-only] [--days 365]` / `list` / `revoke id` | Tokens de API: cria (mostra o valor uma vez; ver, criar, editar e excluir nos chamados e ver os relatórios, ou com `--read-only` só ver), lista os ativos e revoga; criar e revogar vão para a auditoria (`api_token.*`) |
| `chamados attachments purge` | Apaga os envios não vinculados há mais de 24 h, à mão (o worker já faz isso todo dia) |
| `chamados worker` | O worker (3.12): fica no ar até receber SIGTERM ou Ctrl+C |
| `chamados openapi [-o arquivo]` | Exporta o contrato OpenAPI, para integrações (5) |

### 3.11 Telas do servidor (`web/`, ADR 0011)

```
web/
├── __init__.py          router das telas (fora do OpenAPI), incluído em main.py
├── page.py              Page (sessão opcional, idioma, marca, can(), render), LoggedPage (exige
│                        login), Redirect, safe_next(), check_csrf(), flash()
├── auth.py              login, sair, esqueci a senha, convite, redefinição, troca obrigatória, idioma
├── tickets.py           / (vai para a lista), lista de chamados com as filas, status em massa
├── board.py             quadro (kanban): uma coluna por status; arrastar o cartão muda o status
├── agenda.py            agenda: mês, semana e dia, a janela do compromisso, a busca de chamado e o aviso do menu
├── ticket.py            registro, detalhe, ações da lateral, tarefas e a busca de clientes
├── clients.py           cadastro de clientes (lista e formulário)
├── admin.py             usuários e grupos (e membros), com o painel lateral
├── settings.py          Configurações: idioma, cores (prévia pelo HTMX), status, expediente, filtros dos relatórios
├── company.py           Empresa: dados da empresa (cabeçalho dos PDFs) e os dois logotipos
├── work_hours.py        expediente nas telas: vigências em texto, o que vale hoje, o formulário
├── reports.py           relatórios: a tela (abas prontas, filtros, blocos, menu Baixar)
├── reports_state.py     relatórios: o que vem da URL (Params: aba, período, filtros) e o estado
├── reports_blocks.py    relatórios: cada bloco formatado para a tela e o PDF
├── reports_downloads.py relatórios: PDF da aba, CSV de um bloco, lista de chamados
├── reports_all_clients.py relatórios: a aba Clientes geral (o relatório detalhado de cada cliente, o ZIP)
├── tokens.py            meus tokens de API: criar (o valor aparece só na resposta), listar, revogar
├── client_panel.py      o painel do papel Cliente (/painel), a única tela dele (3.4.1)
├── profile.py           Meu perfil (/perfil): nome de exibição, cargo, telefone, foto e troca da senha
├── admin_tokens.py      tokens de API de todas as pessoas (admin.users): filtro por pessoa, revogar
├── whatsapp.py          chat do WhatsApp (/whatsapp): as conversas, a conversa aberta, o envio, responder e encaminhar (3.15)
├── internal_chat.py     chat interno (/whatsapp/interno): as pessoas, a conversa, responder, encaminhar, apagar (3.15.1)
├── quick_replies.py     mensagens rápidas (/whatsapp/rapidas): a janela do menu Anexar, nas duas abas do chat (3.15)
├── admin_whatsapp.py    números do WhatsApp (admin.organization): cadastro, grupo, responsáveis, QR code
├── errors.py            páginas de erro fora de /api (error.html), no lugar do JSON da API
├── formatting.py        datas, "há 3 dias", duração, tamanho e os campos de data e hora (fuso da máquina)
├── markdown.py          render_markdown(): markdown-it-py, sem HTML bruto (filtro `markdown`)
├── i18n.py              translate(): os catálogos de web/locales/ (4.3)
├── palette.py           paleta derivada das 3 cores (4.2)
├── templating.py        ambiente Jinja2, static() (endereço com a data do arquivo) e CachedStaticFiles
├── locales/             pt-BR.json e en.json, com as mesmas chaves (4.3)
├── templates/           base.html, card.html (cartão sem menu), app.html (menu e cabeçalho),
│                        profile.html (Meu perfil), _ui.html (macros), _fields.html (campos das telas de chamado), error.html, clients/, admin/,
│                        _icons.html, auth/, tickets/, board/, agenda/ (index.html, _alert.html: o aviso do menu, _ticket_options.html: as opções do campo de chamado), client_panel/, tokens/, reports/ (index.html, history.html, tickets.html, all_clients.html: a aba Clientes geral, _tabs.html: a barra de abas com o Histórico, _blocks.html: os blocos da tela, _period.html: o campo de período, _client_options.html: as opções do filtro de cliente, e _charts.html: gráficos em SVG)
└── static/              favicon.svg, img/whatsapp/ (fundos do chat), css/input.css (→ app.css gerado), js/ (tema.js, app.js, chamado.js, clientes.js,
                         configuracoes.js, quadro.js, agenda.js, vendor/htmx, vendor/tiptap), fonts/
```

- **Sem regra na tela:** a rota da tela chama a função da rota da API (`identity.router.login(...)`), o service ou, nos chamados, `tickets/queries.py`, e só monta o HTML. Se a função da rota pede `Response` ou `Request` só para cabeçalhos, a tela chama o service, sem objeto vazio. Os erros da API (`HTTPException`) viram a mensagem na tela, traduzida por `Page.api_message()`.
- **Marca:** `get_page` lê o idioma, as cores e os logotipos (`system/router.py`, `load_branding`) da memória do processo, guardados por 10 s (`BRANDING_TTL`); as rotas que os mudam leem de novo na hora (`fresh=True`) e os outros workers do uvicorn os veem em até 10 s. Os testes esquecem a marca a cada teste (`forget_branding`, no `conftest.py`).
- **Sessão:** `get_page` lê o cookie de sessão, cujo nome vem de `cookie_names(settings)` (`identity/sessions.py`: `__Host-tf_sessao` com `COOKIE_SECURE`, `tf_sessao` sem) (`load_session` + `session_auth`, as mesmas peças do `get_auth` da API). `LoggedPageDep` exige login (sem sessão, `/login?volta=…`) e, com a senha provisória, só abre `/trocar-senha` e `/sair`.
- **Permissão das telas de administração:** as rotas de administração da API conferem a permissão numa dependência (`require(P.X)`), que **não roda** quando a tela chama a função direto. Por isso a tela usa `requires(P.X)` (`page.py`), que confere a mesma permissão antes; as ações de chamado não precisam, porque a regra fica no service (`allowed_actions`). O `tests/telas/test_web_permissoes.py` garante isso: acha as funções da API protegidas por `require`, as telas que as usam (direto ou por outra função do módulo; dentro de `if page.can("x")` a permissão x já conta) e falha se a tela não tiver o `requires` correspondente, ou se uma tela em `/admin/` não exigir a permissão da área (`AREAS`). Módulo novo de telas ou de API entra nas listas do teste.
- **Idioma:** o da pessoa ou o padrão do sistema; nas telas sem login, o padrão. `t("chave", nome=…)` nos templates. O catálogo é lido de novo quando o JSON muda (o `--reload` do uvicorn só olha os `.py`).
- **Atualização:** os templates, os catálogos e o `app.css` novos valem assim que o `update.sh` termina; o código Python, só depois do `systemctl restart`. Reinicie logo depois da atualização.
- **CSRF:** formulário que altera dados manda `csrf_token` (o valor do cookie de CSRF, `__Host-tf_csrf` ou `tf_csrf`, lido pelo servidor: o cookie é HttpOnly) num campo escondido, conferido por `check_csrf()` com o hash da sessão. O JavaScript que precisa do token (o envio de anexos, `chamado.js`) o lê da `<meta name="csrf">` do `base.html`, que só existe com sessão. O login não precisa (ainda não há sessão).
- **Avisos:** `page.flash(response, ("success", texto))` antes de redirecionar; a próxima tela os mostra no canto (`toasts()` do `app.html`) e apaga o cookie `tf_aviso`. Os de sucesso somem em 5 s, contados de novo depois que o mouse e o foco saem deles.
- **Botões por permissão:** `page.can("ticket.create")` só mostra ou esconde (menu lateral, Novo chamado, seleção em massa); quem decide é a rota.
- **JavaScript (`static/js/app.js`):** comportamento por atributos `data-*`, sem build: menus em `<details data-menu>`, `<dialog>` (`data-abre-dialogo`), formulário que aplica ao mudar (`data-envia-ao-mudar`; as datas não, porque o Chrome as muda a cada parte digitada: o período do início nos filtros da lista de chamados, que não têm botão Aplicar, é um botão `data-periodo` com `de` e `ate` escondidos, que abre um calendário só: o primeiro clique marca o começo, o segundo o fim e aplica; no rodapé, Limpar e Hoje), avisos, a seleção do status em massa e a trava do envio duplo (um formulário POST já enviado não sai de novo até a resposta, ou por 5 s se ela não vier; `data-travado` no formulário e `aria-disabled` nos botões de envio, inclusive os de fora com `form="id"`). Também abre o calendário dos campos de data e a lista de horários dos campos de hora e do tempo gasto (`data-sugestoes`, que tira o `<datalist>` do navegador): os campos continuam os nativos (digitar e o valor enviado não mudam), mas a janela é um popover nosso, centralizado sob o campo, porque a do navegador não aceita CSS; na tela de toque fica a do sistema. Os `<select>` usam `appearance: base-select` (Chrome 135+) para a lista seguir o mesmo visual (`input.css`). O HTMX busca trechos (`hx-select` sobre a página inteira que a rota devolve, sem templates parciais), como a prévia das cores nas Configurações.
- **Redirecionamento:** `raise Redirect(url)` em qualquer ponto (inclusive nas dependências) vira 303; num pedido do HTMX, vira `HX-Redirect` (a página inteira troca, ex.: login com a sessão expirada num trecho pedido pelo HTMX). Sem sessão, só um GET guarda a página em `volta`; um POST volta para a tela inicial depois do login.
- **Erros:** fora de `/api`, `HTTPException` e erro de validação viram uma página (`web/errors.py`, `error.html`) em vez do JSON da API (ex.: o token CSRF de uma aba antiga). Os formulários sem sessão (login, senhas) recusam envio de outro site (`reject_cross_site`, pelo `Sec-Fetch-Site`). Endereços de volta passam por `safe_next()`, que só aceita caminhos deste site.
- **Cores:** `palette.stylesheet()` gera a folha das cores personalizadas, embutida no `<head>` (`<style id="tf-cores">`; a CSP aceita estilo embutido, não script). Pela mesma CSP (sem `'unsafe-eval'`), o filtro `[...]` do `hx-trigger` não funciona na produção: o htmx o monta com `Function()`, e o filtro some sem aviso (no dev, sem CSP, parece funcionar); a condição vai num listener num arquivo `.js` (ex.: `htmx:confirm` no `whatsapp.js`). O tema claro/escuro fica no navegador (`tf-tema`, 4.2), aplicado pelo `tema.js` antes da primeira pintura.
- **Largura e telas grandes:** as telas de lista, detalhe e relatório usam a mesma largura máxima, `max-w-pagina` (120 rem, token do `input.css`), para o conteúdo não mudar de lugar entre elas; os formulários (registro, Configurações, Empresa, cadastro de cliente) continuam mais estreitos. Num monitor 4K com a escala do sistema em 100% ou 125%, o `input.css` aumenta a fonte da raiz (125% ou 150%) e, como tudo é medido em rem, a tela inteira cresce por igual. As colunas do Kanban dividem a largura (de 18 a 28 rem) e rolam para o lado quando não cabem.
- **CSS:** `scripts/css.sh` roda o Tailwind standalone (`pytailwindcss`, versão fixa no script) sobre `static/css/input.css` e procura classes só em `templates/` e `static/js/`. O `app.css` não vai para o git: o `update.sh` o gera, e em desenvolvimento o `ticketflow-css.service` (ou `scripts/css.sh --watch`) o gera de novo a cada mudança. **Cache:** o `/static` é servido por `CachedStaticFiles`: o endereço de `static()` (`?v=` com a data do arquivo em ns) fica um ano no navegador (`immutable`), sem nova pergunta a cada tela; por isso todo arquivo de `static/` citado num template passa por `static()`. As fontes, citadas pelo CSS sem versão, ficam no cache comum (ETag); a latina é pré-carregada no `base.html`.
- **Pré-carregamento do menu:** as telas com sessão levam o cabeçalho `Speculation-Rules` (`page.py`), que aponta para `/pre-carregamento.json` (`web/__init__.py`): o Chrome pede a tela de um link marcado com `data-pre-carrega` assim que o mouse encosta nele (`eager`, ~10 ms no Chrome 141+), antes do clique: os do menu lateral (`side_nav()`) e, na lista de chamados, as abas, a ordem das colunas, as páginas e os Limpar. Só prefetch, sem prerender (os blocos dos relatórios não rodam à toa; o `no-store` também o impediria). Os links que abrem um chamado não entram: abrir grava a visita (`mark_read`) e audita o confidencial. As regras vão pelo cabeçalho porque a CSP não aceita script embutido.
- **Editor e Markdown:** descrição e tarefas são **Markdown** no banco. O `static/js/chamado.js` monta o Tiptap (empacotado num arquivo só em `static/js/vendor/`, gerado por `scripts/vendor-tiptap.sh`, que é o único passo com Node e só roda para trocar a versão) sobre o `<textarea>` do macro `editor()`, que continua levando o texto; sem JavaScript, fica o `<textarea>`. Imagem colada ou arrastada sobe para `POST /api/v1/uploads` e entra no texto como `![nome](/api/v1/attachments/<id>)`; a rota junta aos do "Anexar" (campos `attachment_ids`) os ids do texto que ainda são envios da pessoa (`_uploads_in_text`); uma imagem citada, copiada da descrição ou de outra tarefa, já está vinculada e só fica no texto. A exibição é do filtro `markdown` (`web/markdown.py`): `html: False`, links em outra aba, sem `javascript:`, e só imagens desse endereço (uma de fora aparece como texto, para não rastrear quem abre o chamado).
- **Campos com comportamento** (`_fields.html` + `chamado.js`, por atributos `data-*`): data e hora que acompanham o relógio até o ajuste (`*_ajustado`), tempo hh:mm com a lista de horários sugeridos (`<datalist>`, mostrada pelo `app.js`), anexos que sobem na hora (a 1ª etapa do docs/11 §11.4), pessoas em etiquetas e o cliente buscado por HTMX (`/clientes/opcoes`). Os relatórios também carregam o `chamado.js`, pelas etiquetas dos filtros (sem editor, o Tiptap não vem).
- **Trechos por HTMX sem templates parciais:** a rota devolve a página inteira e o `hx-select` escolhe o trecho: os responsáveis do grupo escolhido no registro (`/chamados/novo?grupo=`), a tarefa em edição ou a confirmação da remoção (`/chamados/{n}?editar=` / `?remover=`), o título e a descrição em edição (`?titulo=editar` e `?descricao=editar`, para quem tem `edit`; salvam em `POST /chamados/{n}/titulo` e `/descricao`, esta com as imagens coladas) e os membros do grupo de destino da transferência (`?team_id=`), e os relatórios (`#relatorio`). As parciais são a lista de clientes (`tickets/_client_options.html` e, no filtro dos relatórios, `reports/_client_options.html`) e o trecho de presença (`tickets/_presence.html`), perguntado a cada 20 s: renderizar a página inteira com essa frequência seria pesado.
- **Painel lateral das telas de administração:** lista ou árvore, botão **Novo** e edição no macro `side_panel()` (`_ui.html`), um `<dialog>` aberto pelo endereço (`?novo=1`, `?editar=<id>`). Os links (`panel_link()`) trocam só o `#painel` pelo HTMX e põem o endereço na barra; o `app.js` abre o painel quando ele chega (`data-abre-ao-carregar`) e, ao fechar, volta o endereço ao da lista (`data-volta`). Salvar recarrega a lista com o aviso; erro devolve a página com o painel aberto e o que foi digitado.
- **Expediente nas telas** (`web/work_hours.py`, macros em `admin/_expediente.html`): Configurações mostra as vigências da instalação e grava uma nova a partir de uma data, com os feriados (`set_work_hours`); os painéis de grupo e de usuário têm a seção Expediente: as vigências, o que vale hoje e de onde vem (`Calendar.source`: próprio, do grupo X ou da instalação), o aviso de quem está em dois ou mais grupos com expediente (a lista de usuários marca essas pessoas) e "Nova vigência a partir de", com a opção "sem expediente próprio" (POST `…/expediente`, que chama `work_hours.set_schedule`). No painel do usuário os campos ficam dentro do formulário dele e apontam o formulário do expediente por `form="…"` (um formulário não fica dentro de outro).
- **Prévia das cores (Configurações):** o formulário pede a própria página com as três cores digitadas (`hx-get` com `hx-params`, sem o token CSRF na URL) e troca só a `#previa`; a paleta sai do `palette.py`, sem outra cópia em JavaScript.
- **Relatórios** (`reports*.py`, `templates/reports/`): `/relatorios` sai sem os números, com um esqueleto que pede `/relatorios/blocos` (a mesma página com os blocos, `hx-select="#blocos"`). `reports_state.load_state` lê a URL (`Params`) e monta o `State`: a aba aberta, os filtros (sem nenhum na URL, o mês atual e, na aba Clientes, os concluídos), as opções e os `Lookups`. `reports_blocks.scope` chama o `facts` uma vez para os blocos da aba (e outra no período comparado); `block_view` formata cada bloco, e o mesmo resultado serve à tela e ao PDF (`reports_downloads._pdf_blocks`). Os gráficos são macros em SVG (`_charts.html`), sem JavaScript, só com os tokens de série. O formulário, as abas e os links de detalhar trocam o `#relatorio` pelo HTMX (`hx-select`, `hx-push-url`), e o `chamado.js` descarta a resposta que chega depois de outra escolha. O comportamento de cada parte da tela está no docs/14 §14.7 e §14.8.
- **Ações do chamado:** cada botão da lateral é um formulário (POST com `csrf_token`) que chama a função da API e volta ao chamado com o aviso (`_act`). Erro numa tarefa nova ou na edição devolve a página com o texto preenchido (422), sem perder o que foi escrito.
- **Kanban (`/quadro`):** os chamados de que a pessoa é responsável (principal ou não) e, do supervisor, também os dos grupos que supervisiona, com o filtro por responsável; o admin vê todos (`tickets.service.board`). Concluídos e cancelados só de um mês, escolhido no topo, à esquerda do responsável (mês atual ou passado, no horário da máquina; `?mes=passado`): os concluídos pelo `closed_at` e os cancelados pelo `canceled_at`. No mês passado, o topo ganha à esquerda (o mês e o responsável não saem do lugar) os campos "Concluir em" e "Cancelar em" (`?concluir_em=`, `?cancelar_em=`; só dias do mês passado, o último de início), e o cartão solto numa dessas colunas (`data-data-de`) leva o dia do campo em `conclusao_data`, que a rota de status repassa como `finished_at` na hora do momento (sem `conclusao_hora`). Mudar um campo não recarrega o quadro: o `quadro.js` só o põe no endereço, que vira a `volta`. No máximo 500 cartões (os mais antigos, com aviso), mostrados do mais novo para o mais antigo. Uma coluna por status na ordem das Configurações, os cancelados por último (fundo `bg-danger/20`); cada coluna vai, no mínimo, até o pé da tela. O cartão mostra o título (sem o número), o cliente (empresa pelo nome fantasia, se houver; as outras telas usam a razão social), o responsável principal com "+N" para os outros (todos os nomes no `title`) e a data da última alteração com, à direita, o tempo gasto nas tarefas (`text-primary`) e leva, escondido, o formulário de status do detalhe com `volta` para o quadro e os status permitidos em `data-destinos` (as mesmas regras do seletor do detalhe); o `quadro.js` só aceita soltar nessas colunas, preenche o status e envia, sem confirmação (também para cancelar). Mudar o status só se faz arrastando (sem teclado nem toque; para isso, o detalhe do chamado).
- **Agenda (`/agenda`):** `?visao=mes|semana|dia` e `?data=`; a semana começa no domingo, como o calendário dos campos de data, e o mês ocupa semanas inteiras. Na semana e no dia, os compromissos do dia inteiro ficam numa faixa no topo e os outros numa grade de horas (no dia, as 24 horas; na semana, das 7h às 19h, esticada até o compromisso mais cedo e o mais tarde), que rola por dentro e abre na 7h ou no primeiro compromisso, se for antes (`data-rolar-ate`, `static/js/agenda.js`). Os compromissos são posicionados por `style` (topo e altura em %) e usam 85% da largura, cada um com no máximo 16rem (a coluna do dia é larga), para sobrar onde clicar e criar outro no mesmo horário; os que se sobrepõem dividem esses 85% (`_place`). No dia, o cartão também mostra quem participa (quem criou primeiro), se houver mais alguém. **Arrastar no dia:** no compromisso de quem criou, inteiro no dia (`Item.whole`, não o pedaço de um que atravessa a meia-noite), as bordas de cima e de baixo (`data-alca`) mudam o início e o fim de 15 em 15 minutos; ao soltar, o `agenda.js` envia o `#form-horario` para `POST /agenda/{id}/horario` (o dia e os minutos desde a meia-noite, o fim até 1440), que chama `service.reschedule` (só o dono; o aviso acende de novo) e volta ao dia. Novo e editar abrem numa janela no meio da tela (um `<dialog>` com `data-abre-ao-carregar`, como o painel lateral das outras telas), trocada no `#painel` (`?novo=1&inicio=`, `?editar=<id>`, pelo HTMX); as horas somem com Dia inteiro marcado, só por CSS (`group-has-[…:checked]`). O campo de chamado usa o comportamento da busca de cliente do `chamado.js` (`data-cliente`, com os escondidos marcados `data-escolhido` e `data-escolhido-nome`). **Aviso:** o menu fixo (`side_nav(alerts=True)`, não a gaveta) pede `/agenda/aviso` ao carregar e a cada 60 s (`_alert.html`, `outerHTML`), e o `app.js` põe o número no começo do título da aba; sem sessão, a rota responde 286 como a presença. Abrir a agenda (sem `HX-Request`) apaga o aviso e mostra os compromissos dele no topo; por isso o link da agenda fica fora do pré-carregamento do menu.
- **Colisão (docs/10 §10.6):** os formulários de status e cliente levam o `etag` em `versao`, repassado como `If-Match`; no 412, a tela volta atualizada com o aviso `chamado.mudou`. O cabeçalho do detalhe inclui `_presence.html` (`hx-get` em `/chamados/{n}/presenca?desde=…`, `every 20s` e `visibilitychange`): quem mais está vendo e quantas tarefas novas chegaram. Com a aba escondida o pedido é cancelado (`chamado.js`): quem esconde a aba sai da lista em até 45 s (abrir o chamado numa aba de fundo ainda conta por esse tempo). Sem sessão, essa rota é a exceção ao redirecionamento: responde 286 com `HX-Reswap: none` (o HTMX para de perguntar e não troca nada), em vez de levar ao login e apagar o texto do editor. Essa rota passa pela visibilidade, mas não grava a visita nem audita. O "Adicionar tarefa" leva `visto_ate` (a data da última tarefa mostrada): se chegou tarefa de outra pessoa depois, não grava e devolve a página com ela à vista e o texto preservado (422); o envio seguinte passa.
- **Telas:** `/login`, `/sair`, `/esqueci-senha`, `/convite/{token}`, `/redefinir-senha/{token}`, `/trocar-senha`, `/idioma`, `/`, `/chamados` (com `/chamados/status-em-massa`), `/chamados/novo`, `/chamados/{n}` (e as ações em `/chamados/{n}/...`), `/quadro`, `/agenda` (com `/agenda/novo`, `/agenda/{id}`, `/agenda/{id}/horario`, `/agenda/{id}/remover`, `/agenda/chamados` e `/agenda/aviso`), `/clientes/opcoes`, `/admin/clientes` (com `/novo` e `/{id}`), `/admin/usuarios`, `/admin/tokens` (com `/{id}` e `/{id}/revogar`), `/admin/grupos`, `/admin/empresa` (com `/logo` e `/logo-relatorios`, e o `/remover` de cada), `/admin/configuracoes` (com as ações de cada um; o expediente em `/admin/usuarios/{id}/expediente`, `/admin/grupos/{id}/expediente` e `/admin/configuracoes/expediente`), `/relatorios` (com `/relatorios/blocos`, `/relatorios/clientes`, `/relatorios/csv`, `/relatorios/pdf`, `/relatorios/chamados`, `/relatorios/historico` e `/relatorios/clientes-geral`, com `/zip`), `/perfil` (com `/perfil/foto`, `/perfil/foto/remover` e `/perfil/senha`) e `/painel`.

### 3.12 Worker, outbox e fila de tarefas (`modules/jobs/`)

Fila própria no PostgreSQL ([ADR 0003](docs/adr/0003-postgresql.md); a biblioteca Procrastinate foi avaliada e descartada em 2026-10-21: schema fora do Alembic, pool próprio e sem outbox).

```
ação no chamado ─► add_event() ─► ticket_events + outbox   (mesma transação: rollback desfaz os dois)
                                                │
chamados worker, a cada volta:                  ▼
  1. relay()     outbox ─► HANDLERS ─► jobs     (lote com SKIP LOCKED; tarefas e processed_at juntos)
  2. schedule()  rotinas do dia ─► jobs         (dedup_key: uma por dia, mesmo com dois workers)
  3. run_next()  jobs ─► TASKS                  (uma tarefa por vez, menos as SLOW; sem trabalho, espera 2 s)
```

- **Outbox** (`outbox`): `event_type` e `payload` (`ticket_id`, `actor_user_id`, `via` quando veio de fora da interface e, em `data`, o payload do evento). Os de chamado vêm do `add_event()`; o `comment.created`, só do comentário comum (`add_comment`): o comentário de uma ação vai no evento dela (`comment_id`). Por que não ler o `ticket_events`: ele só aceita inserção (não dá para marcar o que foi processado) e um cursor por `id` pularia eventos de transações que fazem commit fora de ordem.
- **Repasse** (`service.relay`): cada evento vai ao handler do seu tipo (`worker.HANDLERS`, hoje os de `notifications/handlers.py`), que cria as tarefas com `service.enqueue()`. Um handler que falha é desfeito (savepoint), o erro fica em `outbox.error` e no log, e os outros eventos seguem. Evento sem handler só é marcado.
- **Tarefas** (`jobs`, `worker.TASKS`): `async def tarefa(db, settings, args)`, numa sessão própria (faz o próprio commit). Enquanto roda, a linha fica travada (`FOR UPDATE SKIP LOCKED`): outro worker a pula, e se o processo cair a transação é desfeita e a tarefa volta sozinha para a fila. Não há status "rodando". A entrega é "pelo menos uma vez".
- **Falha:** volta para a fila com espera de 30 s, 2 min, 8 min e 32 min (`retry_delay`), com o erro em `last_error`; na 5ª (`max_attempts`) fica `failed` e vai para o log, e o `worker.GAVE_UP` da tarefa, se houver, roda com os mesmos args (ex.: `whatsapp.send` marca a mensagem como não enviada).
- **Rotinas** (`worker.ROUTINES`, no horário da máquina): `attachments.purge` às 03:00 e `jobs.cleanup` às 03:30 (apaga tarefas `done` e eventos processados há mais de 7 dias, `failed` há mais de 30 e as `Idempotency-Key` com mais de 24 h). A `dedup_key` (`attachments.purge:2026-10-21`) é única: dois workers não agendam a mesma rotina, e um worker que sobe depois do horário a roda na hora. No lugar do advisory lock sugerido no docs/03, porque ele sozinho não lembraria se a rotina do dia já rodou.
- **WhatsApp:** ao lado do loop, o worker roda o consumidor da ponte do WhatsApp (`whatsapp/consumer.py`, 3.15), numa tarefa asyncio própria: uma tarefa demorada da fila não atrasa as mensagens. O envio que não chegou à ponte vira a tarefa `whatsapp.send`; o número que conecta, a `whatsapp.avatars` (as fotos); a mensagem para todos os grupos, na hora dela, a `whatsapp.broadcast` (3.15: Mensagens automáticas). As tarefas demoradas (`worker.SLOW`, hoje o `whatsapp.send`: subir um vídeo grande leva até 30 min) rodam numa segunda fila, também ao lado do loop (`slow_lane`, `run_next(only=…)`; a principal, com `skip=…`), e os e-mails não esperam por elas. Essa fila tem engine própria, com 40 min de transação parada (`SLOW_IDLE_IN_TRANSACTION`; as outras conexões, 5 min): ela segura a trava da tarefa enquanto o vídeo sobe.
- **Encerramento:** SIGTERM (o `systemctl stop`) ou SIGINT terminam a tarefa em curso e saem. Um erro de banco derruba o processo, e o systemd o sobe de novo (`Restart=on-failure`).
- **Serviço:** `ticketflow-worker.service` acompanha o `ticketflow.service` (`PartOf` e `WantedBy=ticketflow.service`): sobe, para e reinicia junto com ele, mas é um processo à parte. Rodar dentro do uvicorn foi descartado: o `--reload` e os reinícios da API cortariam tarefas no meio, e um travamento de um derrubaria o outro.

### 3.13 Notificações por e-mail (`modules/notifications/`)

Regras em [docs/10 §10.10](docs/10-chamados.md#1010-notificações). Os handlers (`handlers.HANDLERS`, registrados no worker) transformam cada evento do outbox em e-mails, já montados no idioma de quem recebe, e cada e-mail vira uma tarefa `notifications.send_email` (`tasks.py`), que só envia (`Mailer.deliver`: a falha do SMTP sobe e a fila tenta de novo).

| Evento | Motivo → quem recebe |
|--------|----------------------|
| `ticket.created` | `assigned` (responsáveis), `new_in_team` (membros do grupo, se `teams.notify_on_new = 'email_all_members'`) |
| `ticket.assigned`, `ticket.assignees_changed` | `assigned` (quem entrou) |
| `ticket.transferred` | `assigned` (novo responsável), `transferred` (membros do grupo de destino) |
| `ticket.status_changed` | Entrando num status `closed`: `closed` (quem registrou); saindo de um, menos para outro `closed` ou um `canceled`: `reopened` (responsáveis). As demais mudanças não avisam ninguém |
| `comment.created` | `comment` (responsáveis) |

- **Um e-mail por pessoa por ação:** vale o primeiro motivo da lista do handler (atribuição, o resto). Quem causou o evento, quem está inativo, foi excluído ou não tem e-mail não recebe.
- **Texto simples**, com o comentário do evento (o da ação ou o comentário novo), se houver, e o link `APP_BASE_URL/chamados/<número>`. Assunto: `[#1234] Título: motivo`.
- Ainda sem preferências por pessoa (F2-S6-01): todos recebem tudo da tabela.
- Convite, redefinição e bloqueio continuam enviados na hora (`Mailer.send`, que só registra a falha no log).

### 3.14 Servidor MCP (`modules/mcp_server/`)

Assistentes de IA (Claude Code e outros clientes MCP) consultam e operam os chamados como ferramentas. Plano maior em [docs/06](docs/06-integracao-ia.md).

- **Transporte:** Streamable HTTP em `/mcp`, sem estado (`stateless_http`) e com respostas em JSON: cada POST é independente, sem sessão MCP no servidor. SDK oficial `mcp` (2.x, `MCPServer`).
- **Quem age:** o dono do token de API (3.1), com `Auth(via="mcp")`: as mesmas permissões, a mesma visibilidade e o histórico com `via: "mcp"`. A rota (`Endpoint`) recusa sem token válido (401, `WWW-Authenticate: Bearer`); cada ferramenta confere o token de novo, na própria sessão do banco (`call(ctx, permissão)`): as de leitura pedem `tickets.view`, `create_ticket` pede `tickets.create`, as outras de escrita `tickets.edit`; `list_options` e `search_clients` são listas de apoio (`ANY`).
- **Ferramentas:** leitura (`list_tickets`, `get_ticket` com as tarefas, `get_ticket_history`, `list_options` com status e grupos, `search_clients`) e escrita (`create_ticket`, `add_task` (com `done_at`, a data em que foi feita), `update_ticket` (título, descrição, cliente e contato, só os informados; o `etag` do `get_ticket` vira o `If-Match`), `change_status`, que é o `set_status`, `assign_ticket` com `mode` `main` (o `POST /assign`) ou `add` (mais um responsável, o `PUT /assignees`), `transfer_ticket` e `cancel_ticket`, a única com `destructiveHint`; cancelar um já cancelado devolve o estado, sem erro; o `change_status` recusa um status cancelado e indica o `cancel_ticket`, para não ser o atalho sem confirmação). Erro de validação volta como "Dados inválidos: <campos>", sem os valores. Elas chamam os services e `tickets/queries.py`, como a API; a `HTTPException` vira `ToolError`, traduzida para o idioma da pessoa. O `get_ticket` audita o acesso a confidencial, mas não grava a visita (o aviso de novidade continua para a pessoa).
- **Repetição:** as de escrita que registram algo (`create_ticket`, `add_task`) aceitam `request_id`: a mesma chamada devolve o primeiro resultado, guardado em `idempotency_keys` com a chave `mcp:<request_id>` (mesmo dono e a mesma regra do 3.1, inclusive a retomada de uma chamada parada há mais de 5 min). `change_status` repetido não muda nada.
- **Instância por lifespan:** o SDK só deixa rodar o gerenciador de sessões uma vez por instância; `running(app)` cria o servidor no lifespan do app (os testes reabrem o lifespan a cada teste), e a rota fixa `/mcp` repassa para `app.state.mcp_app`.
- **DNS rebinding:** a proteção do SDK fica desligada (`TransportSecuritySettings`). Ela confere o `Host` e o `Origin` contra uma lista, e aqui não protegeria nada a mais: o ataque usa o navegador da vítima, que manda os cookies do site, mas não o `Authorization`, e sem token a rota responde 401. Ligada, a lista de endereços teria de acompanhar cada instalação (o do `APP_BASE_URL`, o IP, o 127.0.0.1).
- **Conectar:** a tela `/admin/tokens` mostra o comando do Claude Code (`claude mcp add --transport http ticketflow <APP_BASE_URL>/mcp --header "Authorization: Bearer tf_…"`).

### 3.15 Chat do WhatsApp (`modules/whatsapp/`, `whatsapp-bridge/`)

Na branch `chat-whatsapp`, em teste. Os funcionários conversam com os clientes pelos números da empresa, ligados ao TicketFlow como um aparelho conectado (o WhatsApp Web), pelo QR code: vale o WhatsApp comum e o app Business. A conexão é a **Baileys**, não oficial: o número pode ser banido, e uma mudança do WhatsApp pode exigir atualizar a biblioteca.

```
WhatsApp ◄──► ponte (Node, Baileys) ── fila em disco (queue.sqlite) ── socket Unix ──► worker: grava, depois confirma
                    ▲                                                                       │
                    └────────── envio (tela; sem a ponte, a tarefa whatsapp.send) ◄─────────┘
```

- **A ponte** (`whatsapp-bridge/bridge.js`, `ticketflow-whatsapp.service`): um processo para todos os números, cada um com a sessão em `WHATSAPP_DIR/sessions/<public_id>`. Atende só no socket `WHATSAPP_DIR/bridge.sock`, sem porta e sem senha: a pasta é do usuário do serviço. Rotas: `GET /channels` (estado e o QR code em SVG), `POST /channels/:id/start|logout|send|send-media|revoke|edit|avatars|info|group-subject|group-add|group-picture` (o `send` e o `send-media` com `quoted` e `forwarded`), `GET /events` (long-poll) e `POST /events/ack`. Não reinicia com o app (reiniciar o app não derruba a conexão com o WhatsApp). **Cache na memória**, por número: os dados dos grupos (`groupMetadata`, todos de uma vez ao conectar com `groupFetchAllParticipating`, atualizados por `groups.update`/`groups.upsert`, apagados por `group-participants.update` e pelas nossas mudanças; 30 min) e o recado dos contatos (30 min). O painel, o nome do grupo nas mensagens, os ticks do grupo e o envio ao grupo (`cachedGroupMetadata`) leem dele: perguntar ao WhatsApp leva ~0,2 s. Sem a entrada (ou vencida), `groupMeta` busca e guarda, numa pergunta só por grupo para quem chegar junto; a Baileys não guardaria a resposta da busca dela. A estrutura segue a ponte do Hermes Agent (MIT).
- **Passkey:** desde junho de 2026, o WhatsApp pode exigir a passkey da conta para ligar um aparelho (Baileys#2672), e a Baileys não responde a esse pedido. A ponte detecta (`passkey_prologue_request`), para e a tela explica (apagar a chave de acesso da conta no celular e conectar de novo). QR codes expirados sem leitura param a ponte (estado `new`); ao reiniciar, ela só retoma os números já pareados.
- **Nada se perde:** o que chega vai para a fila em disco da ponte (o SQLite do Node) e só sai dela depois que o worker grava e confirma (`ack`). Se o worker cair antes do commit, ou a gravação falhar (o consumidor registra o erro e tenta de novo, sem morrer), a ponte entrega de novo, e o índice único `(chat_id, wa_id)` não deixa entrar duas vezes. Um evento que o banco nunca aceita (ex.: texto com NUL) não trava o lote: o consumidor grava um por um e descarta só ele (`INVALID`, com o log). Por isso as mensagens ficam no banco: os servidores do WhatsApp não as guardam, e o histórico chega uma vez só, no pareamento (`syncFullHistory`).
- **O que chega** (`service.ingest`): `message` (cria a conversa, grava a mensagem, conta as não lidas; as do histórico, não), `media` (o arquivo baixado), `status` (os ticks), `names` (nomes dos contatos e assuntos dos grupos), `avatar` (a foto) e `revoke` (apagada para todos, 3.15: Apagar para todos), `edit` (editada, 3.15: Editar), `connection` (o estado e o número; conectado, enfileira `whatsapp.avatars`). Os LIDs (contatos sem o número à vista) viram o número quando a Baileys o conhece (`content.js`, e o par guardado na sessão quando a mensagem vem sem o número, `withPhones`), para a conversa ser uma só; `lids` (os pares LID→número: ao conectar, os que a ponte ainda não mandou desde que subiu, e os novos que chegam com as mensagens) junta a conversa que ficou pelo LID com a do número.
- **Envio** (`service.send_text`): a mensagem é gravada (`pending`) com o id já gerado (`new_wa_id`), e a cópia que a ponte devolve é ignorada pelo índice. Com `sign_messages`, vai com o nome de quem respondeu em negrito na primeira linha (`*Ana:*`); no banco e na tela, o texto fica sem a assinatura e o nome aparece em cima do balão. Sem a ponte, a tarefa `whatsapp.send` tenta de novo; esgotadas as tentativas, a mensagem fica `failed`. O `sent` só substitui o `pending` (o tick que chegou durante o envio fica).
- **Responder, copiar e encaminhar** (o menu de cada mensagem, a seta ao passar o mouse): **responder** (`responde` no envio, a caixa acima do campo como no chat interno) grava o id do WhatsApp da respondida (`reply_to_wa_id`, migração `0062`; só se for da mesma conversa) e a ponte manda a citação (`quoted`, `content.sendOptions`: a chave, no grupo com quem mandou, e a prévia com o texto ou o tipo, `service.PREVIEW`). O que chega respondendo traz o `reply_to` (`contextInfo.stanzaId`); o balão mostra a citação quando a respondida está guardada (`service.replied`, uma consulta) e leva até ela (`#m-<id>`). **Copiar** é só do navegador (`data-copiar`, com o aviso "Copiado"; sem HTTPS, pelo `execCommand`). **Encaminhar** (`POST …/mensagem/<id>/encaminhar`, a janela com as outras conversas do número, sem as bloqueadas, e o campo que filtra; volta para `volta`): uma cópia por conversa (`forwarded`), pela fila, sem a assinatura e marcada como encaminhada no WhatsApp (`contextInfo.isForwarded`); o arquivo não é copiado (a nova aponta para o mesmo; os da pasta media nunca saem). Só o texto e o que tem o arquivo baixado (`service.forwardable`). A que chega encaminhada também aparece com "Encaminhada".
- **Anexar** (o clipe abre o menu, `attach_menu` em `whatsapp/_macros.html`, nas duas abas): **arquivo** (o seletor do navegador), **contato** (a janela `contact_dialog`: um dos contatos do número, as conversas individuais com o telefone à vista, `service.contacts`, com o campo que filtra; ou o nome e o telefone digitados, `typed_contact`, só os dígitos, de 10 a 15; `POST …/contato`) , a **localização atual** (`navigator.geolocation`, só com HTTPS e com a permissão da pessoa; o formulário escondido `location_form`, `POST …/localizacao`, `coordinates`) e as **mensagens rápidas** (abaixo). Migração `0063`: `latitude`, `longitude` e `contact_phone` (o nome no `body`) nas mensagens das duas tabelas. A ponte monta o vCard (`content.vcard`, com o `waid`, e o WhatsApp mostra o botão de conversar) e o `locationMessage` (`sendContent`); o que chega traz o telefone do vCard (`vcardPhone`) e as coordenadas. O balão mostra o cartão do contato (Copiar copia o telefone) e o da localização, com o link para o mapa (Google Maps, numa aba nova). Vão sem a assinatura (não têm texto) e encaminham com os dados.
- **Apagar para todos** (`deleted_at`, migração `0065`): só quem mandou pelo TicketFlow (a do celular e a de outra pessoa, não; 403), já enviada e até 2 dias depois do envio (`REVOKE_WINDOW`; o WhatsApp aceita uns 2 dias e meio), pelo menu da mensagem (`service.can_delete`; `POST …/mensagem/<id>/apagar`, sem confirmação, devolve a conversa). A ponte apaga no WhatsApp (`POST /channels/:id/revoke`, `sendMessage` com `delete`); sem ela, não apaga. O texto e os dados saem da mensagem (`_erase`) e fica o aviso ("Você apagou esta mensagem"); o arquivo continua na pasta media, só sem a mensagem. O cliente que apaga a dele no WhatsApp: o `protocolMessage` de apagar vira o evento `revoke` (`content.messageEvent`), e a mensagem aparece como apagada.
- **Editar** (`edited_at`, migração `0066`): só o texto que a pessoa mandou pelo TicketFlow, já enviado e até 15 minutos depois do envio (`EDIT_WINDOW`, o limite do WhatsApp; `service.can_edit`). "Editar" no menu da mensagem põe o texto no campo de escrever, com a faixa "Editando" (`data-editar`; o X ou o Esc desistem e limpam o campo), e o envio leva `edita`: `service.edit_message` em vez de uma mensagem nova. A ponte edita no WhatsApp (`POST /channels/:id/edit`, `sendMessage` com `edit`), com a assinatura de novo; sem ela, não edita. O balão mostra "Editada". O cliente que edita a dele no WhatsApp: o `protocolMessage` de edição vira o evento `edit` (o texto novo); a nossa que volta com a assinatura fica sem ela.
- **Mensagens automáticas** (só o administrador, a seção `#automaticas` de `/admin/whatsapp/<id>`; migração `0068`; auditoria `whatsapp_channel.auto_reply`, `whatsapp_broadcast.created`, `.canceled`): a **resposta fora do expediente** (`auto_reply_enabled`, `auto_reply_text`, `auto_reply_pause` em minutos; `service._auto_reply`, no `ingest`) vai para a mensagem de cliente que chega numa conversa individual (nunca em grupo, nem na bloqueada nem no histórico) fora do expediente do grupo do número ou, sem ele, do da instalação, com os feriados (`work_hours.in_team_hours`), e de novo só passada a pausa desde a última (`whatsapp_chats.auto_replied_at`); só para o que chegou há até 10 min (`AUTO_REPLY_FRESH`: o acúmulo da ponte parada não dispara avisos velhos). Vai pela fila, sem assinatura, marcada `automatic` (o balão diz "Resposta automática"). A **mensagem para todos os grupos** (`whatsapp_broadcasts`, `create_broadcast`): agora ou numa data e hora, para os grupos que o TicketFlow conhece (os que já tiveram mensagem), menos os bloqueados; a tarefa `whatsapp.broadcast` (`run_broadcast`, na hora, com `jobs.enqueue_at`) põe uma mensagem em cada grupo, com o nome de quem criou, e cada `whatsapp.send` só roda na sua vez (`interval_seconds`, de 3 a 600, entre um grupo e outro, para o WhatsApp não tratar como disparo em massa). O agendado cancela até sair. As duas levam, se quiser, uma foto, um vídeo ou um áudio (migração `0069`; `store_media`, em `media/auto/<número>/…`, até os 30 MB do nginx; outro tipo, 422): o texto vira a legenda e, no áudio (sem legenda no WhatsApp), vai antes, numa mensagem só dele (`_outgoing`); com o arquivo, o texto é opcional.
- **Mensagens rápidas** (`modules/quick_replies`, tabela `quick_replies`, migração `0064`; `web/quick_replies.py`): os textos prontos de cada pessoa (só ela vê), com um atalho único por pessoa (até 30 letras, números, `-` ou `_`, em minúsculas). Valem nas duas abas. No menu Anexar, a janela `#rapidas` (`whatsapp/_rapidas.html`, que cada ação troca inteira: `POST /whatsapp/rapidas`, com `id` edita; `POST /whatsapp/rapidas/<id>/apagar`; a de outra pessoa dá 404). Ao digitar `//` no campo de escrever (no começo ou depois de um espaço), o `whatsapp.js` mostra as opções acima dele (`#sugestoes-rapidas`), lidas da janela (`li[data-rapida]`), filtradas pelo que vem depois (primeiro as que começam assim); setas escolhem, Enter ou Tab trocam o `//…` pelo texto (num listener de captura, antes do Enter que envia), Esc fecha. O texto entra no campo e vai como uma mensagem comum.
- **Arquivos** (`service.send_files`, `media.js`): ficam em `WHATSAPP_DIR/media`, que o app e a ponte dividem (`out/<conversa>/…` os enviados, `in/<número>/<id>` os recebidos); no banco, o caminho relativo (`media_path`), o tipo e o tamanho. O envio vai **sempre pela fila** (`whatsapp.send`): subir um arquivo grande ao WhatsApp leva minutos. Um arquivo por mensagem, com a legenda (e a assinatura) no primeiro; o áudio vai sem legenda. A ponte baixa o que chega numa fila própria, um de cada vez, sem segurar as mensagens (evento `media` depois), e desiste do download parado há 60 s (`idleGuard`); baixa num `.part` e só troca no fim (o mesmo arquivo pode vir de novo, no histórico de outro pareamento, e a falha não apaga o que já estava); do histórico, só até 5 MB. Sem limite de tamanho além do do WhatsApp (o nginx aceita 2 GB só na rota de envio do chat, sem buffer); a reserva de disco (10% livre, no app e na ponte) recusa o envio (507) e para os downloads. `GET /whatsapp/conversa/<id>/arquivo/<msg>` passa pelo acesso da conversa; só foto, vídeo e áudio dos tipos da lista `INLINE` abrem na tela, o resto só baixa (`application/octet-stream`).
- **Fotos** (`avatar_path`, `avatar_checked_at`): a miniatura do contato ou do grupo (`profilePictureUrl`, "preview"), em `media/avatars/<número>/<jid>.jpg`. A ponte olha uma de cada vez, com 1 s de pausa e no máximo uma vez por dia cada, de quem manda mensagem e das conversas que a tarefa `whatsapp.avatars` pede quando o número conecta (as nunca olhadas ou olhadas há mais de 3 dias, até 500); o evento `avatar` leva o caminho, ou nulo sem foto (ou escondida pela privacidade: aí fica a inicial). `GET /whatsapp/conversa/<id>/foto` passa pelo acesso da conversa; a URL leva `?v=` de quando foi olhada.
- **Ticks** (`content.receiptOf`): a ponte lê as confirmações do WhatsApp direto (o nó `<receipt>`), sem o `messages.update` da Baileys, que repassa como "lida" também as leituras dos nossos próprios aparelhos (`read-self`): o tick ficava azul antes de o destinatário ler. Ficam só as de outra pessoa: sem tipo = `delivered` (✓✓), `read`/`played` = `read` (✓✓ azul); `sent` (✓) quando a ponte envia. No grupo, como no WhatsApp: ✓✓ quando todos os outros participantes receberam e azul quando todos leram (a conta fica na memória da ponte). O app acha a mensagem pelo id no número (o aviso pode vir pelo LID e a conversa estar pelo número), só as nossas, e o estado só avança (`RANK`). No histórico, o estado vem das confirmações gravadas na mensagem (`userReceipt`).
- **Acesso:** os membros do grupo do número (`whatsapp_channels.team_id`) veem e respondem todas as conversas dele. Os responsáveis (`whatsapp_channel_managers`; `WhatsAppChannel.managers` é `lazy="raise"`: só a administração os carrega, em `all_channels` e `channel_by_id`) vão decidir quem tem acesso a cada conversa (fase 2); hoje, eles **bloqueiam** conversas (`whatsapp_chats.blocked_at`, `blocked_by_id`; o menu da conversa na lista, a seta à esquerda do alfinete que aparece ao passar o mouse e mostra só as opções que a pessoa pode usar; `POST /whatsapp/conversa/<id>/bloquear`, que volta para onde a tela estava): a conversa some da lista, da busca e da tarefa das fotos de todos que atendem o número, e o que chega continua guardado, sem contar como não lido. Só esconde no TicketFlow: o WhatsApp não muda. A administração do número lista as bloqueadas e desbloqueia (`POST /admin/whatsapp/<id>/desbloquear/<conversa>`). Bloquear e desbloquear vão para a auditoria (`whatsapp_chat.blocked`, `.unblocked`). A administração dos números exige `admin.organization`, com a auditoria (`whatsapp_channel.created`, `.updated`, `.disconnected`).
- **Telas:** `/whatsapp` no jeito do WhatsApp Web, ocupando a área inteira (o bloco `main_class` do `app.html`), com as abas Todas e Não lidas (`?filtro=`; a conversa aberta fica na lista mesmo depois de lida; clicar de novo na aba aberta inverte a ordem, `?ordem=recentes|antigas`, com a seta na aba). As fixadas (`whatsapp_pins`, de cada pessoa, só no TicketFlow) ficam no topo em qualquer ordem e passam pelo filtro; o alfinete fixa e desafixa (`POST /whatsapp/conversa/<id>/fixar`) e arrastar muda a ordem delas (`POST /whatsapp/fixadas/ordem`); as duas avisam a lista (`HX-Trigger: whatsapp-lista`), que se atualiza na hora. A busca do topo, nesta tela, é do WhatsApp (o bloco `busca` do `app.html`; `?q=`): as conversas pelo nome ou número e, embaixo, as mensagens pelo texto (até 50, sem diferença de acentos, `service.search_messages`; sem índice por enquanto, percorre as mensagens do número). Busca sozinha meio segundo depois de parar de digitar (`hx-trigger` com `delay:500ms`, trocando só a lista; `hx-sync="this:replace"` cancela a busca anterior que ainda não voltou).
- **Painel lateral** (`whatsapp/_painel.html`, o nome da conversa no topo abre; `GET /whatsapp/conversa/<id>/dados`): do contato, o telefone, o nome no WhatsApp e o recado (`fetchStatus`); do grupo, a descrição, a criação e os participantes (`groupMetadata`, com o número pelo LID quando a Baileys sabe, os nomes que o TicketFlow conhece e quem é admin). Sem a ponte, abre com o que está no banco. O **nome de exibição** (`whatsapp_chats.display_name`, `POST …/nome-exibicao`) é só do TicketFlow e vale na lista, no topo e na busca. No grupo, o que muda no WhatsApp para todos: o nome (`POST …/grupo/nome`, `groupUpdateSubject`), os participantes por número ou escolhendo um contato do número que ainda não está no grupo (`ChatInfo.contacts`; `POST …/grupo/participantes`; cada um volta com o `status` do WhatsApp: 403 = a privacidade só aceita convite) e a foto (`POST …/grupo/foto`, JPG/PNG/WebP, `updateProfilePicture` com a `sharp`; o arquivo passa pela pasta media e é apagado). O WhatsApp recusa quem não é admin quando o grupo exige: a ponte responde 403 e a tela explica. A conversa aberta pergunta a cada 3 s (`?versao=`: a última mensagem, os ticks, os arquivos baixados, as apagadas e a última edição; 204 sem mudança; `service.current_version` faz a conta de `service.version` numa consulta agregada, sem carregar as mensagens) e a lista, a cada 5 s (`GET /whatsapp/lista?lista=`, `list_version`: as conversas, as não lidas, as fixadas, os nomes, as fotos e o dia; 204 sem mudança; `service.list_state` dá numa consulta só a impressão das conversas, um md5 no banco, e os números das abas, sem montar a lista; a conversa aberta, para marcá-la, vai em `aberta`, do `#conversa-aberta` por `hx-include`); a fase 2 troca por SSE. Abrir uma conversa pela lista troca só o `#conversa` (`hx-boost`): com `HX-Target` `conversa` ou `mensagens` (`CONVERSATION_TARGETS`), o servidor manda só a conversa (`whatsapp/_trecho.html`: `_conversa.html`, mais a busca do topo, as abas e o painel fechado por `hx-select-oob`), sem montar a lista; havendo não lidas, avisa a lista (`HX-Trigger: whatsapp-lista`). O `whatsapp.js` marca a aberta na lista e prepara a conversa de novo (`iniciar()`). **Pré-carga:** com o mouse parado 80 ms sobre uma conversa da lista (ou o botão apertado), o `whatsapp.js` já pede o trecho (`HX-Preloaded: true`, `PRELOADED`: esse GET não marca como lida) e o guarda por 10 s; o clique usa o que veio (`htmx.swap`, com o mesmo `select`/`selectOOB` do `hx-boost`, e o endereço no histórico) e marca como lida por `POST …/lida`, que avisa a lista. Sem pré-carga, o clique segue o `hx-boost`; com a pré-carga falha (ex.: a sessão expirou), abre a página inteira. O que a troca não carrega: o menu de cada mensagem (a seta com `data-msg-*`; o menu vem do `<template id="menu-mensagem">` no primeiro clique), os emojis (`<template id="emojis">`, uma vez na página) e as listas das janelas Contato e Encaminhar (`GET …/contatos` e `…/destinos`, quando a janela abre; `data-carrega-ao-abrir`). `static/js/whatsapp.js`: Enter envia, os emojis (o botão da carinha ao lado do clipe, `emoji_picker` e `emoji_template` em `whatsapp/_macros.html`: os mais usados, por categoria; entram onde está o cursor, `data-emoji`, nas duas abas), os arquivos escolhidos (pelo clipe ou arrastados sobre as mensagens, `#area-mensagens`) aparecem em miniatura (foto e vídeo; o resto, o ícone e a extensão), arrastar as fixadas (a lista não se atualiza enquanto isso), o progresso do envio, a rolagem fica no fim (ou onde a pessoa estava) e o erro do envio aparece. `/admin/whatsapp/<id>` mostra o QR code enquanto a ponte o oferece (o trecho se atualiza a cada 2 s).
- **Testes:** `tests/telas/test_web_whatsapp.py` e `tests/worker/test_whatsapp.py`, com uma ponte falsa (a dependência `bridge_dep` das telas); `whatsapp-bridge/*.test.js` (`node --test`, no `scripts/check.sh` quando a ponte muda). As configurações dos testes apontam `whatsapp_dir` para uma pasta temporária: o teste nunca fala com a ponte de verdade.

### 3.15.1 Chat interno (`modules/internal_chat/`)

Na branch `chat-whatsapp`, em teste. Conversas de duas pessoas do TicketFlow, sem passar pelo WhatsApp, na mesma tela: as abas **WhatsApp** e **Interno** no topo da lista (`sources()` em `whatsapp/_macros.html`), cada uma com quantas conversas têm mensagem não lida (`whatsapp.service.unread_chats`, sem as bloqueadas, e `internal_chat.service.unread_chats`), nas duas telas; os dois números entram no `list_version` de cada tela, que se atualiza a cada 5 s. Quem não tem número do WhatsApp nos grupos vai direto de `/whatsapp` para `/whatsapp/interno`, sem a aba WhatsApp.

- **Quem aparece:** todas as pessoas ativas e não excluídas, sem o papel Cliente (`service._staff`), menos a própria; o Cliente nem entra (a tela fica fora de `ALLOWED_TO_CLIENTS`). A lista (`list_people`, uma consulta: a conversa pelo par, a última mensagem por LATERAL, as não lidas e o lado da outra pessoa para os ticks) traz as fixadas no topo, depois as conversas da mais recente (ou da mais antiga, a seta da aba) e, por último, quem ainda não conversou, pelo nome. A foto é a do perfil (`GET /whatsapp/interno/foto/<pessoa>?v=<hash>`).
- **Tabelas** (migração `0059`): `internal_chats` (uma por par, `user_a_id < user_b_id`, criada na primeira mensagem ou ao fixar, `open_chat`), `internal_chat_members` (o lado de cada pessoa: `last_read_id`, `last_delivered_id` e `pin_position`) e `internal_messages` (texto, um arquivo com a legenda, um contato ou a localização, migração `0063`; `reply_to_id`, `forwarded`, `deleted_at`, `edited_at`, migração `0067`). O contato é uma pessoa com telefone no cadastro ou o digitado (`send_contact`); a localização, a atual (`send_location`), pelo mesmo menu Anexar do WhatsApp.
- **Ticks** (`status_of`): ✓ enviada; ✓✓ quando a outra pessoa abriu o chat interno (`mark_delivered`, a cada tela e atualização dela); ✓✓ azul quando abriu a conversa (`mark_read`, que também tira das não lidas). Sem `pending`/`failed`: a mensagem é gravada direto no banco.
- **Arquivos:** em `FILES_DIR/chat/<conversa>/…` (`files_root`), um por mensagem, a legenda no primeiro, com a mesma reserva de disco do WhatsApp (`disk_ok`, 507); `GET /whatsapp/interno/mensagem/<id>/arquivo` só para as duas pessoas da conversa (as outras recebem 404), e só os tipos de `INLINE` abrem na tela. O nginx aceita até 10 GB em `/whatsapp/interno/<pessoa>/enviar` (o WhatsApp continua em 2 GB, o limite dele), sem buffer; no caminho, o arquivo passa pela pasta temporária do serviço (`PrivateTmp`, no mesmo disco) antes de ser copiado: um envio de 10 GB ocupa uns 20 GB até terminar.
- **Editar** (`edita` no envio, `service.edit_message`): só o texto que a pessoa mandou, até 15 minutos depois do envio (`EDIT_WINDOW`, como no WhatsApp; `can_edit`); a outra pessoa recebe 403. A mesma faixa "Editando" e o mesmo `whatsapp.js` da aba WhatsApp (3.15: Editar); o balão mostra "Editada".
- **Responder** (`responde` no envio): a mensagem citada aparece no balão e leva até ela (`#m-<id>`); de outra conversa ou apagada, vai sem a citação. **Encaminhar** (`POST …/mensagem/<id>/encaminhar`, a janela com as pessoas): uma cópia marcada "Encaminhada" para cada uma, apontando para o mesmo arquivo. **Apagar para todos** (`POST …/mensagem/<id>/apagar`, só quem mandou; 403 para a outra pessoa): o texto e o arquivo saem e fica o aviso; o arquivo só sai do disco quando nenhuma encaminhada aponta para ele. As duas voltam para `volta`, só endereços do chat interno.
- **Tela** (`whatsapp/interno.html`, `web/internal_chat.py`): os mesmos ids da tela do WhatsApp, então o `whatsapp.js` serve às duas (Enter envia, arquivos em miniatura e arrastados, a rolagem, arrastar as fixadas); ele também mostra a mensagem respondida acima do campo (`data-responder`; Esc ou o X desistem), copia o texto (`data-copiar`), abre a janela de encaminhar (`data-encaminhar`) e não atualiza as mensagens com o menu de uma delas aberto. A conversa aberta pergunta a cada 3 s (`?versao=`: a última mensagem, as apagadas e o que a outra pessoa leu e recebeu) e a lista a cada 5 s (`?lista=`); 204 sem mudança. A busca do topo procura pessoas pelo nome e mensagens pelo texto, sem diferença de acentos.
- **Testes:** `tests/telas/test_web_chat_interno.py`.

---

## 4. Telas, tema e idiomas

A interface é toda renderizada pelo servidor (3.11, [ADR 0011](docs/adr/0011-interface-web-no-servidor.md)).

### 4.1 Telas

| Rota | Tela | Acesso |
|------|------|--------|
| `/login`, `/esqueci-senha`, `/convite/{token}`, `/redefinir-senha/{token}` | Entrar, senha esquecida, convite e redefinição (`card.html`) | Público |
| `/trocar-senha` | Troca obrigatória da senha provisória | Logado |
| `/chamados` | Filas em abas com contadores (Meus, Aguardando, Todos), filtro de grupo (status e responsável na aba Todos), total de horas e lápis (abre o chamado) em cada linha e, para supervisor e admin, seleção de vários chamados com mudança de status (janela flutuante no pé da tela). Aba e filtros na URL (`?aba=todos&grupo=…&status=…&responsavel=…&q=…`); sem aba, abre em Meus (ou em Todos, para quem não tem grupo). É a tela inicial: `/` redireciona para cá | Logado |
| `/chamados/novo` | Registro | `ticket.create` |
| `/chamados/{número}` | Detalhe: linha do tempo, tarefas, ações da lateral | Quem vê o chamado (403/404 na própria tela) |
| `/admin/clientes` | Lista com busca (nome, CPF/CNPJ, e-mail), no menu Administração | `client.view` (grupo marcado, `teams.manages_clients`) |
| `/admin/clientes/novo`, `/admin/clientes/{id}` | Cadastro em três colunas (dados, contato, endereço); sem `client.manage`, só leitura | `client.manage` / `client.view` |
| `/admin/usuarios`, `/admin/grupos` | Cadastros, com o painel lateral | `admin.users` / `admin.organization` |
| `/admin/tokens` | Tokens de API (só no menu lateral): criar no próprio nome, com nome, validade (30, 90 ou 365 dias, ou sem validade) e a tabela de permissões (área × ver, criar, editar, excluir; `admin/_token_permissoes.html`); o valor aparece uma vez, na resposta da criação, sem redirecionar. Os tokens ativos de todas as pessoas (inclusive os vencidos e os de quem está inativo), com o resumo das permissões, o último uso, o filtro por pessoa e os botões Editar e Revogar | `admin.users` |
| `/admin/tokens/{id}` | As permissões de um token, na mesma tabela; o valor continua o mesmo | `admin.users` |
| `/relatorios` | As abas prontas (Produtividade, Clientes, Horas extras, Chamados), cada uma uma lista de blocos (cartões, barras, colunas, linha, tabela, lista de tarefas) com o CSV de cada um e os links de detalhar; comparar com o período anterior; filtros de período (relativo, mês ou datas), grupo, pessoa, cliente e status (vários valores); menu Baixar (PDF e CSV da aba, CSV de todas as tarefas). A lista de chamados de um número em `/relatorios/chamados`; o Histórico (os PDFs da aba Clientes com um cliente só, de cada pessoa) em `/relatorios/historico`; a Clientes geral (só o período e o status; ao gerar, o relatório detalhado de cada cliente com horas, com o PDF detalhado dele e o ZIP com o de todos) em `/relatorios/clientes-geral`. O filtro de grupo/pessoa só aparece com opções (`GET /reports/options`) | Logado (a API limita os números) |
| `/admin/configuracoes` | Idioma, cores, status dos chamados, expediente e os filtros que a tela de Relatórios mostra | `admin.settings` |
| `/agenda` | Compromissos por mês, semana ou dia; a janela de novo e editar, no meio da tela (título, início e fim ou dia inteiro, chamado, participantes, descrição); os que começam em breve no topo. O item do menu tem a bolinha vermelha com os compromissos que começam em até 15 minutos | Logado (cada um vê os compromissos em que participa) |
| `/perfil` | Meu perfil (menu do usuário): a foto (PNG, JPEG ou WebP até 5 MB; `identity/profile.py` a recorta no centro e grava um WebP 256×256 em `users.avatar`, lido só por `/perfil/foto`, com o `avatar_hash` no endereço e um ano no cache), que o menu mostra no lugar da inicial (macro `avatar()`); nome de exibição, cargo e telefone (`PATCH /me`); a conta, só leitura (nome completo, e-mail, papel, grupos); e a troca da senha com a atual (`POST /me/password`, encerra as outras sessões) | Logado (também o papel Cliente) |
| `/painel` | Painel da empresa, só leitura e sem filtros: as horas do plano, trabalhadas e excedentes, os chamados do mês por status e o tempo total de cada um ([docs/14 §14.9](docs/14-relatorios-e-indicadores.md#149-painel-do-cliente-pedido-do-usuário-2026-10-30)). As outras telas levam quem tem o papel Cliente para cá | Papel Cliente |

Os itens do menu lateral (`side_nav()` em `_ui.html`) aparecem conforme `page.can(permissão)`. O botão "Novo chamado" e a busca global ficam no cabeçalho (`app.html`): `1234` ou `#1234` abre o chamado, texto abre a aba Todos com `q`. Endereço desconhecido fora de `/api` mostra a página de erro (`error.html`).

### 4.2 Tema e cores

- `static/css/input.css` define os tokens `--tf-*` em `:root` (claro) e `.dark` (escuro); o Tailwind os expõe como cores (`@theme inline`). Os macros de `_ui.html` usam só esses tokens (`bg-surface`, `text-muted`, `bg-primary`…), **nunca cores diretas** ([docs/17](docs/17-identidade-visual.md)).
- O modo escuro é a classe `dark` no `<html>`, aplicada pelo `static/js/tema.js` antes da primeira pintura (escolha guardada no navegador em `tf-tema`; menu do tema no `app.js`). Os tokens escuros (o `.dark` do `input.css`, o `html.dark` da folha do `palette.py`, a variante `dark:` e o `color-scheme`) valem só em `@media screen`: a impressão sai sempre no tema claro.
- O fundo das mensagens do WhatsApp (Clara, a de quem não escolheu, Escura, Verde, Verde-petróleo, Laranja ou Grafite) é escolhido no menu do usuário e guardado no navegador como o tema (`tf-fundo-whatsapp`): o `tema.js` põe `data-fundo-whatsapp` no `<html>` antes da primeira pintura, e o `input.css` dá a cada valor a cor (`bg-conversa`) e os desenhos (`fundo-whatsapp`): blocos SVG de 960 px que se repetem (`static/img/whatsapp/`), iguais nos dois temas.
- **Cores personalizadas:** `web/palette.py` deriva os tokens que dependem da identidade a partir das 3 cores das Configurações, em OKLCH, mantendo o matiz e ajustando o tom até cumprir os contrastes da WCAG AA ([docs/17 §17.3](docs/17-identidade-visual.md#173-contraste-wcag-21-aa)). Com as cores padrão, usa a paleta original escolhida à mão (`DEFAULT_PALETTE`). A folha vai embutida no `<head>` (`<style id="tf-cores">`).
- **Séries dos gráficos:** `chart-1` é a `primary` (no `input.css`, `var(--tf-primary)`); `chart-before` (o período anterior) é a `primary` mais clara e menos saturada, derivada no `palette.py` com 3:1 sobre `surface` e `bg`. O PDF da aba usa as do modo claro (`model_pdf.Series`).
- Cores de status e do botão destrutivo **não** dependem das 3 cores.
- **Sombra dos blocos:** todo bloco da página (tabela, painel, seção de formulário, cartão; o `rounded-lg border border-border bg-surface`) leva `shadow-md`, para dar profundidade. O que flutua sobre a página (menus, avisos, janelas e a barra do status em massa) usa `shadow-lg` ou `shadow-xl`.

### 4.3 Idiomas

- Os catálogos ficam em `web/locales/pt-BR.json` e `web/locales/en.json`, com **as mesmas chaves e os mesmos marcadores** (`{nome}`); o `tests/unidade/test_web_i18n.py` confere.
- **Nenhum texto fixo** nos templates: tudo via `t("chave", nome=…)`. Sem a chave no idioma, vale o português; sem ela em nenhum, aparece a própria chave.
- O idioma é o da pessoa ou o padrão do sistema (3.11). Datas e números são formatados no servidor (`web/formatting.py`); o fuso é o da máquina (`core/timezone.py`: o `TZ` do ambiente ou o `/etc/localtime`, lido ao subir), e a página o passa ao `chamado.js` em `<meta name="fuso">`.

---

## 5. Contrato da API

- A API JSON (`/api/v1`) continua para integrações e agentes de IA; os assistentes que falam MCP usam `/mcp` (3.14), com o mesmo token. O contrato sai dos modelos Pydantic: `/api/openapi.json` e `chamados openapi -o arquivo` (3.10).
- Campos novos são aditivos. Mudança incompatível só numa nova versão da API (`/api/v2`), conforme o [docs/05](docs/05-api.md).
- As telas chamam as funções das rotas, os services e `tickets/queries.py` direto (3.11), sem HTTP: os testes das telas (`test_web_*.py`) cobrem esse uso.

## 6. Segurança (resumo do que está implementado)

| Tema | Como |
|------|------|
| Senhas | Argon2id; mínimo de 8 caracteres; lista de senhas comuns (`identity/senhas_comuns.txt`) |
| Sessão | Cookie `__Host-tf_sessao` (HttpOnly, SameSite=Lax, Secure, Path=/, sem Domain: outro sistema no mesmo domínio não o grava); com `COOKIE_SECURE=false` (sem HTTPS), `tf_sessao`, sem o prefixo, que exige Secure (`cookie_names()`); só o hash fica no banco; expira por inatividade e por prazo máximo; desativar o usuário encerra as sessões |
| Tokens de API | `Authorization: Bearer`; só o hash no banco; permissões por área (`token_access`), sempre limitadas às do dono; a administração só com a permissão marcada, e as rotas de tokens nunca; validade de 30, 90 (padrão) ou 365 dias, ou sem validade, na tela (365 no `chamados token create`); criação, edição das permissões e revogação pela administração (`/admin/tokens`), pelo `chamados token revoke` e ao desativar ou excluir a pessoa |
| Limite de requisições | Por token de API (o `Authorization`), no nginx (`limit_req`): 10/s com rajada de até 20, depois `429` com `Retry-After`. Vale para `/api` e `/mcp`; as telas, sem o cabeçalho, ficam de fora |
| CSRF | Token sincronizado: cookie `__Host-tf_csrf` (ou `tf_csrf` sem HTTPS; HttpOnly, como o de sessão) conferido com o hash da sessão; nas telas, a página traz o token num campo escondido (`csrf_token`) e na `<meta name="csrf">`, de onde o envio de anexos o manda no header `X-CSRF-Token` |
| Força bruta | Limite por IP na tabela `login_ip_failures` (UNLOGGED; vale para todos os workers, com uma trava por IP para as tentativas simultâneas) + espera progressiva e bloqueio da conta para o IP que errou, pelas tentativas marcadas com o `user_id` (`ratelimit.py`): um IP atacando não bloqueia o dono. A recusa da conta em espera leva o tempo de uma conferência do Argon2, como a de uma conta inexistente (o tempo não revela quais contas existem); a falha sem conta não guarda na auditoria o texto digitado (pode ser a senha) |
| Permissões | Sempre no backend (3.4); a interface só esconde botões |
| Conteúdo | Markdown sem HTML bruto; logotipo sem SVG e conferido pelos bytes; `X-Content-Type-Options: nosniff`; anexos com `Cache-Control: no-store` (como as telas com sessão) |
| Cabeçalhos | CSP, HSTS, X-Frame-Options e Referrer-Policy no nginx (`deploy/nginx.conf`), sem a versão do nginx (`server_tokens off`). No app (`core/security_headers.py`, middleware ASGI puro, em todas as respostas, inclusive `/static`, anexos e `/mcp`; chega às instalações pela atualização): `Permissions-Policy` (câmera, microfone, pagamento e USB desligados; a localização, só o próprio site: o chat manda a localização atual, 3.15) e `Cross-Origin-Opener-Policy: same-origin` |
| Rastro | `audit_log` e `ticket_events` (só inserção) |

## 7. Testes e verificação

| Onde | Ferramenta | Como |
|------|------------|------|
| `backend/tests/` | pytest + **PostgreSQL real** (`TEST_DATABASE_URL`, banco `chamados_test`) | Uma pasta por área (abaixo). O banco de teste só desce até a base e sobe de novo quando `migrations/` muda (a marca fica no comentário da `alembic_version`); cada teste começa com as tabelas vazias (`DELETE`, na ordem das FKs dos modelos) e os status da migração. O app sobe uma vez por sessão. Com `pytest -n` (xdist), cada worker usa o próprio banco (`chamados_test_gw0`, `_gw1`…), que o `conftest.py` cria na primeira vez (o usuário precisa de `CREATEDB`). Auxiliares no `conftest.py` (`criar_usuario`, `entrar`, `grupo`, `criar_categoria`, `criar_cliente`, a fixture `cenario`, `outra_sessao`, `consultas`, `FakeMailer`) e no `apoio.py` (os usados por mais de uma pasta: `registrar`, `criar_token`, `rodar`…) |
| `web/static/js/` | ainda sem teste automático | O JavaScript das telas foi conferido à mão no jsdom durante a migração; a cobertura entra com os testes ponta a ponta (Playwright, F1-S5-04) |

| Pasta | O que testa | Tempo |
|-------|-------------|-------|
| `tests/unidade/` | Regras puras, sem banco nem app: `test_permissions` (matriz do docs/08), `test_regras_chamados` (ações × situação), expediente, relatórios (blocos e PDF), paleta, formatação, fuso, catálogos de idioma | ~2 s |
| `tests/api/` | API REST, services e servidor MCP, com banco (inclusive `test_visibilidade`, as 6 regras) | ~40 s |
| `tests/telas/` | Telas do servidor, pelo HTML que devolvem (`test_web_*.py`). **Todo teste que passa por uma tela fica aqui** | ~30 s |
| `tests/banco/` | Migrações sobem e descem; comandos `chamados db`; prazos da engine | ~7 s |
| `tests/worker/` | Outbox, fila, worker, notificações por e-mail e o consumidor da ponte do WhatsApp | ~10 s |

Durante a tarefa, roda-se a pasta (ou o arquivo) do que mudou: `uv run pytest tests/telas`. Uma pasta grande ou a suíte inteira vão mais rápido em paralelo: `uv run pytest -n auto` (com `--cov`, a cobertura mais que dobra o tempo de cada teste).

`scripts/check.sh` faz o papel do CI ([docs/12 §12.3](docs/12-processo-de-desenvolvimento.md#123-verificação-local-no-lugar-do-ci)):

| Modo | Roda |
|------|------|
| `--rapido` (hook de pre-commit) | ruff nos arquivos do commit; procura segredos |
| padrão | + mypy e os testes (em paralelo, `-n auto`) que a mudança desde o último commit afeta, no PostgreSQL 17: só docs, `deploy/`, `scripts/`, `.md` ou `bench/` → nenhum; só `web/` (e esses) → `tests/unidade` e `tests/telas`; só testes → as pastas deles; qualquer outra coisa (ou nada mudou) → todos, com cobertura (mínimo de 80%) |
| `--completo` | + todos os testes no PostgreSQL 17, com cobertura, e no 16; auditoria de dependências |

### 7.1 Benchmark (`backend/bench/`)

Mede o que as pessoas fazem no dia a dia com a massa do RNF-01 ([docs/02](docs/02-requisitos.md#requisitos-não-funcionais): p95 < 300 ms nas leituras com 50 mil chamados) e confere se a resposta está **certa**. Fica fora do pytest e do `check.sh` (leva minutos); roda-se à mão, antes e depois de mexer numa consulta, numa tela pesada ou num índice:

```
cd backend
uv run python -m bench                  # todos os cenários
uv run python -m bench --filtro busca   # só os que têm "busca" no nome (sem diferenciar maiúsculas)
uv run python -m bench --refazer        # gera a massa de novo
uv run python -m bench.carga            # 5 pessoas ao mesmo tempo, com 1 e com 4 workers
```

| Arquivo | O que faz |
|---------|-----------|
| `massa.py` | Gera a massa em SQL, no banco `chamados_bench` (`BENCH_DATABASE_URL`): 50 mil chamados em 3 anos, ~200 mil tarefas, 60 pessoas em 8 grupos, 3 mil clientes, categorias em 3 níveis (com uma confidencial), transferências, um chamado com 150 tarefas e ~44 mil compromissos na agenda (de 3 anos atrás a 3 meses à frente da geração; o agente com 4 por dia útil). É a mesma a cada vez (`setseed`) e só é refeita quando as migrações, a `VERSAO` dela ou o `--chamados` mudam (a marca fica no comentário da `alembic_version`, como no banco de teste). Planta palavras e um cliente que a busca precisa achar |
| `cenarios.py` | Cada cenário: a pessoa (admin, supervisora, agente), a requisição, a meta (300 ms nas leituras, nas telas e nas escritas; 2 s no PDF e no CSV; 30 s no ZIP da aba Clientes geral, de um dia) e a **conferência**: a resposta contra um oráculo em SQL escrito à parte, inclusive a visibilidade do docs/08 §8.4. Mudou uma regra de visibilidade, de fila ou de busca: o oráculo muda junto. Inclui o que cada aba aberta pergunta sozinha (o aviso da agenda, a cada 60 s, e a presença no chamado, a cada 20 s): o custo delas soma com o número de pessoas e de abas |
| `carga.py` | Teste de carga: 5 pessoas ao mesmo tempo, sem pausa entre os cliques (a admin no relatório de 12 meses, as outras em listas, busca, quadro, chamado e tarefas), num **uvicorn de verdade** que ele sobe num socket Unix (sem porta, sem colidir com o serviço) e derruba no fim; compara números de workers (`--workers 1,4`). Mostra quanto as ações leves esperam pela pesada. Cada requisição numa conexão nova, como o nginx faz com o uvicorn |
| `__main__.py` | Sobe o app no próprio processo (`TestClient`, sem uvicorn), entra com cada pessoa, aquece, mede até 30 vezes (no máximo ~10 s por cenário), conta as consultas SQL por requisição e confere. Imprime p50, p95, máximo, a meta e a diferença do p95 para a execução anterior (guardada em `bench/resultados/`, fora do git). Sai com erro se algum cenário passar da meta ou responder errado |

As escritas usam uma pessoa e um grupo só delas ("Escritas"): não mudam as filas que os outros cenários medem. Os tempos dependem da máquina; compare execuções na mesma máquina, sem os testes rodando ao mesmo tempo.

## 8. Execução

| Ambiente | Como |
|----------|------|
| **Desenvolvimento, terminais** | PostgreSQL nativo (17 na 5432, 16 na 5433; numa máquina nova, `scripts/preparar-maquina-dev.sh`); `uv run uvicorn chamados.main:create_app --factory --reload` (porta 8000) e `scripts/css.sh --watch` (o CSS das telas). Ver o [README](README.md#como-rodar-desenvolvimento) |
| **Desenvolvimento, e-mails** | O `instalar-servico-dev.sh` instala o Mailpit (`mailpit.service`): SMTP em `127.0.0.1:1025`, tela em `https://IP:8025`, com senha (usuário `ticketflow`, senha em `/etc/ticketflow/mailpit-senha`), porque os links de convite e redefinição passam por ela, e `SMTP_HOST=localhost` no `/etc/ticketflow/env`. Por terminais, sem `SMTP_HOST`, os e-mails vão para o log, com o corpo (`LOG_EMAIL_BODY=true` no `.env.example`) |
| **Desenvolvimento, worker** | Com o serviço: o `instalar-servico-dev.sh` instala o `ticketflow-worker.service` (o da produção, que acompanha o `ticketflow`) com um drop-in que o roda pelo `watchfiles`, reiniciando o worker quando um `.py` de `backend/src` muda. Por terminais: `uv run chamados worker` (com o `backend/.env`), em primeiro plano; Ctrl+C encerra |
| **Desenvolvimento, serviço** | `sudo scripts/instalar-servico-dev.sh`: modo de desenvolvimento, sem build, atrás do nginx em `https://IP` (80 redireciona para 443; certificado autoassinado em `/etc/ticketflow/tls`). O nginx manda tudo para o `ticketflow.service` (a unit da produção com um drop-in: uvicorn em `127.0.0.1:8001` com `--reload` em `backend/src`). O `ticketflow-css.service` gera o CSS das telas (`scripts/css.sh --watch`) e o `ticketflow-worker.service`, o worker (com o `watchfiles`). Aplica as migrações e, de instalações antigas, desativa e apaga o `ticketflow-frontend.service` (Vite) |
| **Produção** | Ubuntu 24.04, systemd (`deploy/*.service`), uvicorn com 4 workers (para 8 núcleos), nginx com HTTPS, PostgreSQL 17. Instalação por `install.sh [DOMINIO]` (os passos 2 a 9 do manual, com certificado autoassinado e domínio padrão `ticketflow.local`, a trocar depois no nginx; o checkout esparso deixa de fora `ARCHITECTURE.md`, `CLAUDE.md`, `docs/`, `backend/tests`, `backend/bench` e os scripts de desenvolvimento, e o `update.sh` respeita o filtro). Atualização por `update.sh` na raiz (`--force` descarta as mudanças locais e volta à `main`). O backup não faz parte do programa: fica com quem administra o servidor. Passo a passo no [manual do servidor](docs/18-manual-do-servidor.md) |

Quem reinicia o serviço é sempre a pessoa responsável, nunca um script ou o Claude Code ([CLAUDE.md](CLAUDE.md)). Na máquina de desenvolvimento não é preciso: o `--reload`, o `watchfiles` do worker e o `ticketflow-css.service` pegam as mudanças, que aparecem ao recarregar a página. Na produção, templates e CSS mudam assim que o `update.sh` termina; o código Python, só depois do `systemctl restart`.

---

## 9. Regras da arquitetura

1. **Toda leitura de chamados passa por `ticket_visibility_filter`**: nas buscas, nos relatórios, nos anexos, em tudo o que vier.
2. **Toda ação em chamado passa por `allowed_actions`** (`service.require`). Rota nova de chamado sem essa checagem é defeito.
3. **Toda alteração de chamado** (campos, status, responsável, grupo, edição e remoção de tarefa) **gera um evento** em `ticket_events` e no `outbox` (`add_event()` grava os dois), na mesma transação. O histórico nunca é alterado. Os comentários novos já são o próprio registro e vão só para o outbox.
4. **Administração e login vão para o `audit_log`** com antes e depois.
5. **Cadastros não são apagados**, só desativados.
6. **A interface não decide permissões**; usa `allowed_actions` e `page.can()` só para mostrar botões. Tela do servidor que chama rota de administração da API exige a permissão com `requires(P.X)`.
7. **Nada de cor direta** nos templates: só tokens. Nada de texto fixo: só i18n, nos dois idiomas.
8. **A API é contrato para integrações**: campos novos são aditivos; mudança incompatível só em `/api/v2` (5).
9. **Mensagens de erro da API em português**, com a tradução no catálogo de `core/i18n.py`.
10. **Só SQL que roda no PostgreSQL 16 e 17.**
11. **Migração revisada e reversível**; o schema muda só por migração.

## 10. O que ainda não existe

| Peça | Onde entra | Referência |
|------|------------|------------|
| Ocultar anexo, lista de tipos configurável pelo admin, miniaturas, antivírus | `attachments` | Sprint 5 e depois, [docs/11](docs/11-anexos-e-arquivos.md) |
| Ocultar comentário, testes ponta a ponta (Playwright) | — | Sprint 5 |
| Tela da auditoria | A API `GET /admin/audit-log` já existe | Sprint 5 |
| MFA, sessões, aprovações, sino de notificações | — | Fase 2 |
| Webhooks, IA (o sistema chamando modelos: triagem, resumo, sugestão) | `jobs` (webhooks), um módulo `ai` | Depois da v1.0, [docs/06](docs/06-integracao-ia.md) |

## 11. Receitas

**Nova rota de API**
1. Schema de entrada e saída (Pydantic) no módulo; rota no `router.py` com `CurrentAuth` ou `require(P.X)`.
2. A permissão que a rota pede de um token em `identity/token_access.py` (`ROUTES`), ou `None` se nenhum token pode usá-la; uma área ou ação nova também entra em `AREAS` e nos textos `tokens.areas`/`tokens.acoes`.
3. Regra de negócio no `service.py`; se for chamado, `service.require(auth, ticket, "acao")` e `add_event()`.
4. Mensagem de erro em português → tradução no catálogo `EN` de `core/i18n.py`.
5. Testes de integração **e de permissão** (quem pode e quem não pode).

**Nova tabela ou coluna**
1. Modelo em `modules/<módulo>/models.py`; se o módulo é novo, importar em `db/models.py`.
2. Migração por autogenerate, revisada à mão, com `downgrade`.
3. Os testes esvaziam toda tabela que tem modelo (`db/models.py`); uma tabela sem modelo faz a sessão de testes falhar.

**Nova ação num chamado**
1. Incluir a ação em `rules.allowed_actions` (e em `TRANSITIONS`, se mudar o status).
2. Linha nova nos testes tabelados de `tests/unidade/test_regras_chamados.py`.
3. Service + rota + evento (o histórico fica no banco e na API; a tela não mostra eventos).

**Nova tela** (3.11)
1. Rota em `web/<área>.py` com `PageDep` ou `LoggedPageDep`, chamando a função da API ou o service (nenhuma regra na tela); router incluído em `web/__init__.py`. Se chama rota de administração da API, `requires(P.X)`.
2. Template em `web/templates/<área>/`, estendendo `app.html` (com menu) ou `card.html`; só os macros de `_ui.html` e tokens de cor. Campos de um modo que não está em uso vão num `<fieldset disabled>`.
3. Textos em `web/locales/pt-BR.json` **e** `en.json`.
4. Classes novas do Tailwind: `scripts/css.sh` (ou o `ticketflow-css.service`) gera o `app.css` de novo.
5. Teste em `tests/telas/test_web_<área>.py`, conferindo o HTML, os redirecionamentos e as permissões (inclusive quem tenta entrar sem a permissão).

**Nova tarefa ou rotina do worker** (3.12)
1. Função `async def tarefa(db, settings, args)` que faz o próprio `commit`; registrada em `worker.TASKS` com um nome `modulo.acao`.
2. Rotina diária: o nome também em `worker.ROUTINES`, com o horário (da máquina). Evento que vira tarefa: um handler `async def handler(db, settings, event)` em `worker.HANDLERS` que chama `service.enqueue()`.
3. A tarefa pode rodar mais de uma vez (entrega "pelo menos uma vez"): ela precisa aguentar isso.
4. Teste chamando `service.run_next` com a tarefa (veja `tests/worker/test_fila.py`).

**Nova ferramenta MCP** (3.14)
1. Função `@server.tool(annotations=READ ou WRITE)` em `mcp_server/server.py`, com descrição (docstring) e `Field(description=…)` nos parâmetros: é o que o modelo lê.
2. Dentro de `async with call(ctx, "tickets.view" ou outra permissão do token) as (db, auth, locale)`, só service ou `tickets/queries.py` (nenhuma regra na ferramenta). Se registra algo, `request_id` com `once()`.
3. Teste em `tests/api/test_mcp.py` (`ferramenta()` e `erro()`), inclusive quem não pode.

**Nova permissão**
1. Código em `P` (`core/permissions.py`) e nos papéis (`ROLES`); se depende de supervisão, em `SUPERVISOR`.
2. Migração que atualiza `roles.permissions` dos papéis do sistema; o teste `test_papeis_da_migracao_batem_com_o_catalogo` compara `ROLES` com o `SYSTEM_ROLES` da base e passa a levar em conta essa migração.
3. Linha nova na matriz de `test_permissions.py` e no [docs/08](docs/08-organizacao-e-permissoes.md#83-catálogo-de-permissões).
