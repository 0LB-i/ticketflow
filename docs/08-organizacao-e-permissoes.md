# 8. Organização, grupos e permissões

Este documento define **quem é quem** no sistema e **quem pode fazer o quê**. As regras daqui são a referência para o motor de permissões do backend e para os testes de permissão.

> **Papel Cliente (pedido do usuário, 2026-10-30):** a exceção ao modelo abaixo. Uma pessoa de uma empresa atendida pode ter conta com o papel **Cliente**, ligada a **uma** empresa do cadastro de clientes, só para ver o painel dela ([docs/14 §14.9](14-relatorios-e-indicadores.md#149-painel-do-cliente-pedido-do-usuário-2026-10-30)).

> **Modelo (decisão de 2026-10-10):** o TicketFlow é a **ferramenta de trabalho das equipes**. Só os membros das equipes têm conta: eles mesmos registram os chamados (as tarefas da equipe), distribuem entre si e acompanham. Os demais colaboradores da empresa **não** entram no sistema; quando uma tarefa é para alguém de fora, o chamado só registra o cliente e o contato (quem pediu), para os relatórios. Os setores atendidos saíram em 2026-10-23.

## 8.1 Conceitos

| Conceito | Nome no código | O que é | Exemplos |
|----------|----------------|---------|----------|
| **Grupo** | `team` | Equipe que registra e executa chamados. Cada grupo tem uma fila. | TI – Suporte; TI – Infraestrutura; RH – Departamento Pessoal |
| **Categoria** | `category` | **O que** é a tarefa. Árvore de até 3 níveis. | TI › Acessos › Novo acesso a sistema; TI › Equipamentos › Instalação |
| **Papel** | `role` | Conjunto de permissões **globais** do usuário | Colaborador, Agente de IA, Administrador, Auditor |
| **Atribuição contextual** | — | Permissão extra que vale só em um contexto | Supervisor *de um grupo* |

```mermaid
erDiagram
    roles ||--o{ users : "papel global (1 por usuário)"
    teams ||--o{ team_members : "membros"
    users ||--o{ team_members : "membro ou supervisor"
    categories ||--o{ categories : "subcategoria de"
    teams ||--o{ categories : "grupo padrão"
```

### Regras da estrutura

- Todo usuário tem **exatamente um papel global** e é membro de **pelo menos um grupo** (exceto o auditor, que pode não ter grupo, e o cliente, que não entra em grupos).
- Em cada grupo, o usuário é `member` ou `supervisor`. Um grupo pode ter vários supervisores.
- Um grupo tem: nome, categorias atendidas, forma de aviso de chamado novo e se está ativo.
- Uma categoria tem: grupo padrão, tipo padrão (incidente, requisição, tarefa), se exige aprovação do supervisor e se é **confidencial**.
- Grupos e categorias **não são apagados**, só desativados, para preservar o histórico e os relatórios.

## 8.2 Papéis globais

| Papel | Para quem | Resumo |
|-------|-----------|--------|
| **Colaborador** (`agent`) | As pessoas das equipes (até 2026-12-03, Agente) | Registra e trabalha os chamados dos **grupos de que é membro** |
| **Agente de IA** (`ai_agent`) | A conta de um assistente de IA (pedido do usuário, 2026-12-03) | O mesmo do Colaborador e mais o **token de API** (`api_token.own`): cria, ajusta e revoga os próprios tokens na tela Tokens de API, para a IA usar a API e o servidor MCP. Só ele e o Administrador têm token |
| **Administrador** (`admin`) | Responsáveis pelo sistema | Configura tudo; vê todos os chamados |
| **Auditor** (`auditor`) | Compliance, controle interno | **Leitura** de tudo (chamados e auditoria), sem alterar nada |
| **Cliente** (`client`) | Uma pessoa de uma empresa atendida | Nenhuma permissão: só o **painel** da empresa dela (`users.client_id`, obrigatória e só neste papel; qualquer cadastro, ativo ou inativo). Não entra em grupos (a API recusa com 422, e mudar para Cliente quem está num grupo, com 409); não usa a API (403, menos `/me`, a troca de senha e sair), os tokens de API nem o MCP; as outras telas levam ao painel |

### Atribuições contextuais (somam-se ao papel)

| Atribuição | Como se ganha | O que acrescenta |
|------------|---------------|------------------|
| **Supervisor de grupo** | `team_members.role = 'supervisor'` | No seu grupo: atribui chamados a qualquer membro, **aprova** chamados das categorias que exigem aprovação, vê relatórios do grupo e (Fase 2) adiciona e remove membros |

### Papéis personalizados (futuro)

Na v1.0 os papéis são fixos. Depois da v1.0, o administrador poderá criar papéis combinando permissões do catálogo abaixo (ex.: "Colaborador somente leitura"). Os papéis do sistema não podem ser editados nem excluídos.

## 8.3 Catálogo de permissões

As permissões são códigos fixos definidos no código (`core/permissions.py`). Um papel é uma lista desses códigos.

### Chamados

| Código | Permite |
|--------|---------|
| `ticket.create` | Registrar chamado em um dos próprios grupos (com `ticket.view_all`, o admin registra em qualquer grupo ativo; o responsável continua sendo membro do grupo) |
| `ticket.view_team` | Ver chamados dos grupos de que é membro |
| `ticket.view_all` | Ver todos os chamados (inclusive de outros grupos) |
| `ticket.comment` | Comentar (todos os comentários são visíveis a quem vê o chamado) |
| `ticket.edit` | Alterar título, descrição, categoria, tipo, cliente, contato e tags |
| `ticket.assign_self` | Assumir um chamado ("pegar para mim") |
| `ticket.assign_others` | Atribuir a outro membro do grupo |
| `ticket.transfer` | Transferir para outro grupo |
| `ticket.transition` | Mudar status (respeitando o [fluxo](10-chamados.md#105-status-e-fluxo)) |
| `ticket.approve` | Aprovar ou reprovar chamados que aguardam aprovação |
| `ticket.merge` | Mesclar duplicados e vincular chamados |
| `ticket.bulk` | Ações em massa |
| `ticket.hide_content` | Ocultar comentário ou anexo (com motivo; o conteúdo fica na auditoria) |
| `ticket.export` | Exportar listas de chamados (CSV) |

### Base de conhecimento, relatórios e administração

| Código | Permite |
|--------|---------|
| `kb.read` | Ler artigos |
| `kb.write` | Criar e editar artigos (rascunho) |
| `kb.publish` | Publicar e arquivar artigos |
| `report.view_team` | Relatórios dos próprios grupos |
| `report.view_all` | Relatórios de todos os grupos |
| `admin.users` | Usuários: criar, desativar, alterar papel |
| `admin.organization` | Grupos e membros |
| `admin.catalog` | Categorias, tipos e status (inclusive criar novos status) |
| `admin.settings` | Configurações gerais e identidade visual |
| `audit.view` | Log de auditoria (logins, mudanças de configuração e de permissão) |
| `api_token.own` | Ter token de API: criar, ajustar e revogar os próprios na tela Tokens de API (os de todos, com `admin.users`) |

Futuro: `admin.roles` (papéis personalizados), `admin.integrations` (webhooks) e `admin.ai` (endpoints e funcionalidades de IA).

**Expediente** (a hora extra dos relatórios, [docs/14 §14.7](14-relatorios-e-indicadores.md)): não tem permissão própria. O da instalação e os feriados ficam em Configurações (`admin.settings`); o de um grupo, no painel do grupo (`admin.organization`); o de uma pessoa, no painel do usuário (`admin.users`). Toda mudança vai para o `audit_log` com antes e depois (`settings.updated`, `team.work_hours_set`, `user.work_hours_set`).

### Permissões de cada papel padrão

| Permissão | Colaborador | Admin | Auditor |
|-----------|:-:|:-:|:-:|
| `ticket.create` | ✅ | ✅ | — |
| `ticket.view_team` | ✅ | ✅ | ✅ |
| `ticket.view_all` | — | ✅ | ✅ |
| `ticket.comment` | ✅ | ✅ | — |
| `ticket.edit` | ✅ | ✅ | — |
| `ticket.assign_self` | ✅ | ✅ | — |
| `ticket.assign_others` | ✅ | ✅ | — |
| `ticket.transfer` | ✅ | ✅ | — |
| `ticket.transition` | ✅ | ✅ | — |
| `ticket.approve` | 👤 | ✅ | — |
| `ticket.merge` | ✅ | ✅ | — |
| `ticket.bulk` | 👤 | ✅ | — |
| `ticket.hide_content` | 👤 | ✅ | — |
| `ticket.export` | 👤 | ✅ | ✅ |
| `kb.read` | ✅ | ✅ | ✅ |
| `kb.write` | ✅ | ✅ | — |
| `kb.publish` | 👤 | ✅ | — |
| `report.view_team` | 👤 | ✅ | ✅ |
| `report.view_all` | — | ✅ | ✅ |
| `admin.*` | — | ✅ | — |
| `audit.view` | — | ✅ | ✅ |
| `api_token.own` | — | ✅ | — |

**Legenda:** ✅ sim · — não · 👤 só para quem é **supervisor** do grupo do chamado

O papel Agente de IA tem as do Colaborador e mais `api_token.own`. O papel Cliente não tem nenhuma das permissões da tabela.

## 8.4 Regras de visibilidade de chamados

Um usuário **vê** um chamado se **pelo menos uma** condição for verdadeira:

| # | Condição |
|---|----------|
| 1 | É membro do **grupo atual** do chamado |
| 2 | É membro de um grupo que **já atuou** no chamado (antes de uma transferência) |
| 3 | É o **responsável** atual |
| 4 | *(Removida em 2026-11-16: era ser observador ou mencionado)* |
| 5 | Tem `ticket.view_all` e a categoria **não** é confidencial |
| 6 | É **administrador** ou **auditor**. O acesso a chamados confidenciais fica registrado na auditoria |
| 7 | Tem o papel **Cliente** e o chamado é da **empresa dele** (`tickets.client_id`), inclusive os confidenciais. Para esse papel, só esta regra vale |

Todos os comentários e anexos são visíveis a quem vê o chamado: não existe mais a separação entre comentário público e nota interna, porque não há solicitante de fora da equipe.

**Casos importantes:**

- **Categorias confidenciais** (ex.: RH › Folha de pagamento) ficam restritas às regras 1, 3 e 6. Grupos que atuaram antes de uma transferência deixam de ver, e `ticket.view_all` não basta.
- Depois de uma transferência, os membros do grupo anterior **continuam vendo** o chamado (regra 2), mas não podem mais alterá-lo.
- **Alterar** um chamado exige vê-lo **e** ser membro do grupo atual (ou admin), além da permissão específica. O responsável que é de outro grupo só comenta.

### Implementação

- Existe **uma única função** que gera o filtro de visibilidade: `ticket_visibility_filter(user) → cláusula SQL`. Ela é usada em **todos** os lugares que leem chamados: listas, detalhe, busca, relatórios, exportação e anexos. Quando entrarem, a busca semântica, a IA, os webhooks e o servidor MCP também vão usá-la.
- A decisão sobre uma ação é tomada por `can(user, action, ticket) → bool`, sempre nos *services*, nunca só no frontend. O frontend usa a lista de ações permitidas que a API devolve (`"allowed_actions": [...]` no detalhe do chamado) só para mostrar ou esconder botões.
- Os testes de permissão são **tabelados**: para cada linha das matrizes acima existe um caso de teste com usuários de cada perfil.

## 8.5 O que cada perfil pode alterar em um chamado

| Campo | Membro do grupo | Supervisor do grupo | Responsável de outro grupo |
|-------|-----------------|---------------------|---------------------------|
| Título, descrição, categoria, tipo | Sim | Sim | — |
| Cliente e contato | Sim | Sim | — |
| Grupo (transferência) | Sim, com motivo | Sim | — |
| Responsável | Assumir para si (todo chamado tem responsável: não volta para a fila) | Qualquer membro do grupo | — |
| Status | Conforme o fluxo | Conforme o fluxo + aprovar | — |
| Tags | Sim | Sim | — |
| Comentários | Sim | Sim | Sim |

Toda alteração gera um evento no histórico do chamado com autor, data, valor anterior e valor novo.

## 8.6 Administração delegada

| Quem | Pode administrar |
|------|------------------|
| **Administrador** | Tudo |
| **Supervisor de grupo** | (Fase 2) membros do grupo |

## 8.7 Origem dos dados de organização

- **Cadastro manual** pela tela de administração. Com até 50 usuários, não há importação por CSV.
- **Login SSO** (futuro, se a empresa adotar um diretório de contas): papel e grupos podem ser preenchidos a partir dos grupos do Entra ID / Google / Keycloak, conforme [Login e autenticação → mapeamento](09-login-e-autenticacao.md#96-mapeamento-de-grupos-do-provedor-de-identidade)

Cada vínculo de grupo guarda a origem (`source = 'manual' | 'idp'`). Vínculos vindos do provedor de identidade são sincronizados a cada login; vínculos manuais não são removidos pela sincronização.

## 8.8 Auditoria de organização e permissões

São registradas em `audit_log`: criação e desativação de usuários, mudança de papel, entrada e saída de grupos, mudança de supervisores e toda mudança de configuração. Cada registro guarda autor, data, IP, valor anterior e valor novo.
