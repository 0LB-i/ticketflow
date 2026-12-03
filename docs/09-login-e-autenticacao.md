# 9. Login e autenticação

## 9.1 Formas de acesso

| Forma | Para quem | Fase |
|-------|-----------|------|
| **E-mail + senha** (login local) | Todos | 1 |
| **SSO via OIDC** (Microsoft Entra ID, Google Workspace, Keycloak, Okta…) | Todos os usuários | Futuro |
| **MFA por TOTP** (aplicativo autenticador) | Obrigatório para administradores no login local; opcional para os demais | 2 |
| **Token de API** | Integrações e agentes de IA (não é login de pessoa; ver [API](05-api.md#tokens-de-api)) | Feito (2026-10-23) |
| LDAP / Active Directory direto | Só se a empresa não tiver OIDC | Futuro |
| Passkeys (WebAuthn) | Alternativa a senha + TOTP | Futuro |

> **Primeira instalação:** não há diretório de contas centralizado (Microsoft 365, Google Workspace ou AD). O login é **só por e-mail e senha**; as seções 9.5 e 9.6 ficam registradas para o futuro.

Quando o SSO existir, o administrador poderá ligar **"SSO obrigatório"**: o login local passa a valer só para administradores e para usuários marcados como exceção.

## 9.2 Primeiro acesso à instalação

1. A empresa instala o sistema no servidor ([ADR 0010](adr/0010-producao-systemd.md)). A instalação já traz um **administrador padrão**: usuário `admin`, senha `admin` (decisão de 2026-10-10).
2. Logo depois de instalar, alguém da TI entra com `admin` / `admin`. O sistema leva direto para a tela **"Troque a senha provisória"**, e até a troca a API recusa qualquer outra ação, exceto sair.
3. Na tela de usuários, o administrador cadastra um e-mail para o usuário `admin` (para poder receber links de redefinição) e, se quiser, cria administradores nominais.
4. O administrador configura grupos e categorias e cadastra os usuários, que recebem um convite por e-mail.

Detalhes do administrador padrão:

- É criado pela migração base, na instalação. Não tem e-mail, então entra pelo nome de usuário: o campo do login aceita **e-mail ou usuário**.
- Tem o papel Administrador, como qualquer outro, e é membro do grupo padrão **Administradores**, criado pela mesma migração. A regra "sempre um administrador ativo" vale para ele também.
- **Enquanto a senha não for trocada, a instalação está exposta:** `admin`/`admin` é a primeira combinação que qualquer pessoa tenta. A troca deve ser feita antes de liberar o acesso ao servidor pela rede ([18.3](18-manual-do-servidor.md#10-primeiro-acesso-e-verificação)).
- Alternativa por linha de comando, que também serve para recuperar o acesso se todos os administradores perderem a senha: `chamados admin create --email ... --name ...` cria outro administrador e mostra um link para definir a senha (válido por 24 h).

## 9.3 Login local

```mermaid
sequenceDiagram
    actor U as Usuário
    participant S as Tela de login (servidor)
    participant A as API
    participant DB as PostgreSQL
    U->>S: e-mail e senha
    S->>A: POST /api/v1/auth/login (e-mail ou usuário)
    A->>DB: busca usuário, verifica hash Argon2id
    alt credenciais inválidas
        A-->>S: 401 "E-mail ou senha inválidos" (mensagem genérica)
    else MFA exigido
        A-->>S: 200 {"mfa_required": true} + sessão parcial
        U->>S: código de 6 dígitos
        S->>A: POST /api/v1/auth/mfa/verify
    end
    A->>DB: cria sessão (user_sessions)
    A-->>S: Set-Cookie: sessão (HttpOnly, Secure, SameSite=Lax) + cookie CSRF
    S->>A: GET /api/v1/me
    A-->>S: usuário, papel, grupos, permissões
```

### Regras

- **Senhas:** mínimo de **8 caracteres** (decisão de 2026-10-10), sem regras de composição obrigatórias e sem troca periódica forçada. A senha nova não pode ser igual à atual, ao e-mail nem ao nome de usuário. Senhas que estão em uma lista local de senhas vazadas ou muito comuns são recusadas.
- **Hash:** Argon2id (`argon2-cffi`). Se os parâmetros mudarem, o hash é refeito no próximo login bem-sucedido.
- **Força bruta:** limite por IP (20 tentativas em 15 min) e por conta vinda do mesmo IP. A partir de 5 falhas da conta por esse IP em 15 min, cada nova tentativa dele espera mais; com 10, a conta fica bloqueada para esse IP até as falhas completarem 15 min, e o dono recebe um e-mail. Dos outros endereços a conta continua funcionando: quem ataca não consegue tirar o dono da conta. O login certo zera as falhas daquele IP; a senha nova (redefinição ou convite), as de todos.
- **Mensagens genéricas:** a tela nunca revela se o e-mail existe.
- **Usuário desativado** não consegue entrar, e as sessões dele são encerradas na hora.

## 9.4 Convite, esqueci a senha e troca de senha

| Fluxo | Como funciona |
|-------|---------------|
| **Convite** | O admin cadastra o usuário → o usuário recebe um e-mail com link para definir a senha (validade de 72 h) |
| **Esqueci a senha** | Link por e-mail com token de uso único (validade de 30 min). A resposta da tela é sempre a mesma, exista o e-mail ou não. Um link por conta a cada 5 min: o pedido repetido nesse intervalo não manda outro (o anterior continua valendo), para ninguém encher a caixa de e-mail da pessoa. Ao redefinir, **todas as outras sessões** são encerradas |
| **Troca de senha logado** | Exige a senha atual (exceto na troca obrigatória da senha provisória); encerra as outras sessões |

Os tokens de convite e redefinição ficam em `auth_tokens`, guardados só como hash SHA-256. Um link novo invalida o anterior do mesmo tipo.

**Sem SMTP configurado** ([questão 1](questoes-em-aberto.md)): os e-mails não saem (o log do servidor leva só o destinatário e o assunto, nunca o link), e a tela de usuários mostra ao administrador o link de convite ou de redefinição, para ele copiar e repassar à pessoa por outro meio. Com SMTP, o link vai só por e-mail e não aparece na tela. O "esqueci a senha" pela tela de login só funciona com SMTP; sem ele, o administrador gera o link pela tela de usuários.

## 9.5 SSO via OIDC

> **Futuro.** Não se aplica à primeira instalação hoje.

```mermaid
sequenceDiagram
    actor U as Usuário
    participant S as Telas (servidor)
    participant A as API
    participant IdP as Provedor de identidade
    U->>S: "Entrar com a conta da empresa"
    S->>A: GET /api/v1/auth/oidc/login (redireciona o navegador)
    A->>IdP: Authorization Code + PKCE (state, nonce)
    IdP->>U: login + MFA da empresa
    IdP->>A: GET /api/v1/auth/oidc/callback?code=...
    A->>IdP: troca code por tokens (lado servidor)
    A->>A: valida id_token, state e nonce
    A->>A: localiza ou cria o usuário + aplica mapeamentos
    A-->>S: Set-Cookie de sessão e redireciona para a tela inicial
```

- O **backend** é o cliente OIDC confidencial. O navegador nunca recebe nem guarda tokens do provedor.
- **Identificação do usuário:** primeiro pelo `sub` (`users.external_id`). No primeiro login, pelo e-mail, se `email_verified` for verdadeiro e o domínio estiver na lista permitida.
- **Criação automática (JIT):** se o usuário não existir e o domínio for permitido, ele é criado com o papel padrão (Colaborador, sem grupo até o admin incluí-lo) e os mapeamentos são aplicados. Domínios fora da lista são recusados.
- **Configuração** (tela de administração): URL do emissor (*issuer*), client ID, referência ao segredo, domínios permitidos, nomes das *claims* (nome, e-mail, grupos) e a opção "SSO obrigatório".
- **Desligamento de colaborador:** desativado no provedor, ele não consegue mais entrar. Como as sessões têm duração limitada (9.7), o acesso termina em poucas horas. A sincronização ativa (SCIM) fica para o futuro.

## 9.6 Mapeamento de grupos do provedor de identidade

> **Futuro.** Depende do SSO.

O administrador associa grupos do Entra ID / Google / Keycloak a elementos do sistema:

| Grupo no provedor | Efeito no sistema |
|-------------------|-------------------|
| `GG-Chamados-Admins` | Papel **Administrador** |
| `GG-TI-ServiceDesk` | Papel **Colaborador** + membro do grupo **TI – Service Desk** |
| `GG-TI-Infra-Coord` | Supervisor do grupo **TI – Infraestrutura** |
| `GG-Auditoria` | Papel **Auditor** |

- Os mapeamentos são aplicados **a cada login**. O que vem do provedor é marcado com `source = 'idp'`: se a pessoa sair do grupo no provedor, sai também do grupo no sistema. Vínculos feitos à mão (`source = 'manual'`) não são afetados.
- Se uma pessoa estiver em mais de um grupo mapeado para papéis diferentes, vale o **papel mais alto**: Admin > Auditor > Colaborador.

## 9.7 Sessões

- **Sessão no servidor** (tabela `user_sessions`). O cookie só contém um identificador aleatório de 256 bits, e no banco fica o hash dele.
- **Expiração:** após 8 h sem uso ou 7 dias no máximo (ambos configuráveis).
- **Cookie:** `__Host-tf_sessao`, `HttpOnly`, `Secure`, `SameSite=Lax`, `Path=/`, sem `Domain`: o prefixo `__Host-` impede que outro sistema no mesmo domínio grave o cookie. Sem HTTPS (`COOKIE_SECURE=false`), o navegador recusaria o prefixo, e o nome fica `tf_sessao`.
- **CSRF:** um segundo cookie (`__Host-tf_csrf`, ou `tf_csrf` sem HTTPS), também `HttpOnly`, carrega o token CSRF. A página o traz num campo escondido (`csrf_token`) dos formulários e numa `<meta name="csrf">`, de onde o envio de anexos o manda no header `X-CSRF-Token`, em todo `POST`, `PUT`, `PATCH` e `DELETE`, e o servidor compara com o hash da sessão.
- **Permissões avaliadas a cada requisição:** se o papel ou os grupos de alguém mudam, o efeito é imediato, sem precisar sair e entrar de novo.
- **Gerenciamento:** o usuário vê as próprias sessões ativas (dispositivo, IP, último acesso) e pode encerrá-las. O admin pode encerrar todas as sessões de um usuário.

## 9.8 Eventos de auditoria

Ficam registrados em `audit_log`: login com sucesso, login com falha, bloqueio por tentativas, logout, encerramento de sessão, ativação e desativação de MFA, uso de código de recuperação, convite enviado, redefinição de senha, usuário criado via SSO, mudanças de configuração do SSO e a criação, a mudança das permissões e a revogação de tokens de API (`api_token.created`, `.updated`, `.revoked`).

## 9.9 Endpoints

| Método | Rota | Descrição |
|--------|------|-----------|
| `POST` | `/auth/login` | Login local |
| `POST` | `/auth/mfa/verify` | Segundo fator |
| `POST` | `/auth/logout` | Encerra a sessão atual |
| `POST` | `/auth/password/forgot` | Solicita redefinição |
| `POST` | `/auth/password/reset` | Redefine com token |
| `POST` | `/auth/invite/accept` | Define senha no primeiro acesso |
| `GET` | `/auth/oidc/login` | Inicia o SSO (futuro) |
| `GET` | `/auth/oidc/callback` | Retorno do provedor |
| `GET` / `PATCH` | `/me` | Dados do usuário logado, grupos, permissões e idioma; `PATCH` muda o idioma (`{"locale": "en" \| "pt-BR" \| null}`) |
| `GET` | `/auth/tokens/{token}` | De quem é o link de convite ou redefinição, antes do formulário |
| `POST` | `/me/password` | Troca de senha |
| `GET` / `DELETE` | `/me/sessions[/{id}]` | Lista e encerra sessões |
| `POST` / `DELETE` | `/me/mfa` | Ativa e desativa TOTP |
