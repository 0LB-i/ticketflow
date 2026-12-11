"""Usuários, sessões, tokens de uso único (docs/09), tokens de API e Idempotency-Key (docs/05)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import BYTEA, CITEXT, INET, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from chamados.db.base import Base
from chamados.modules.organization.models import Role, TeamMember


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    # Login por e-mail ou por nome de usuário. O administrador padrão só tem usuário ("admin").
    email: Mapped[str | None] = mapped_column(CITEXT, unique=True)
    username: Mapped[str | None] = mapped_column(CITEXT, unique=True)
    full_name: Mapped[str] = mapped_column(Text)
    # O nome que aparece no sistema; o completo fica no cadastro (tela de Usuários, auditoria).
    display_name: Mapped[str] = mapped_column(Text)
    # Perfil (tela Meu perfil): telefone (só os dígitos) e cargo, só informativos.
    phone: Mapped[str | None] = mapped_column(Text)
    job_title: Mapped[str | None] = mapped_column(Text)
    # Foto: WebP 256×256 (identity/profile.py). Fica fora da leitura do usuário, que acontece a
    # cada requisição; o hash diz se há foto e entra no endereço dela (cache do navegador).
    avatar: Mapped[bytes | None] = mapped_column(BYTEA, deferred=True)
    avatar_hash: Mapped[str | None] = mapped_column(Text)
    # Aparência do chat (Meu perfil; identity/profile.py): a cor do balão enviado e o fundo da
    # conversa. Nulos: o balão na cor da marca e o fundo que segue o tema.
    chat_bubble: Mapped[str | None] = mapped_column(Text)
    chat_wallpaper: Mapped[str | None] = mapped_column(Text)
    # As cores das telas escolhidas pela pessoa (Meu perfil): {"brand", "neutral", "background"}
    # em #RRGGBB, por cima das da instalação (Configurações). Nulo: as da instalação.
    colors: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    role_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("roles.id"))
    # A empresa (o cadastro de clientes) de quem tem o papel Cliente; nos outros papéis, nula.
    client_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("clients.id"), index=True)
    password_hash: Mapped[str | None] = mapped_column(Text)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Senha provisória (admin/admin na instalação): a API só libera o uso depois da troca.
    must_change_password: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Verificação em duas etapas (identity/mfa.py), opcional: o segredo do aplicativo autenticador
    # (gravado ao começar a ligar; só vale depois de confirmado, `totp_enabled_at`), o último
    # intervalo de 30 s aceito (o mesmo código não entra duas vezes) e o SHA-256 dos códigos de
    # recuperação ainda não usados.
    totp_secret: Mapped[str | None] = mapped_column(Text)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    recovery_codes: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # Conta de integração (um token de API, ex.: um assistente de IA): criada e cuidada na tela
    # Tokens de API, sem e-mail, nome de usuário nem senha; fora da tela Usuários. Só o token de
    # uma integração vale (identity/tokens.load_api_token).
    is_integration: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # Excluído: some da lista e dos grupos, sem login nem e-mail; o nome fica no histórico.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Idioma escolhido pela pessoa; nulo segue o padrão do sistema (configurações).
    locale: Mapped[str | None] = mapped_column(Text)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A última vez que abriu a aba Acessos da auditoria: a bolinha do menu conta os bloqueios
    # de depois (web/audit.py).
    audit_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    role: Mapped[Role] = relationship(lazy="joined")
    client: Mapped["Client | None"] = relationship()  # type: ignore[name-defined]  # noqa: F821
    memberships: Mapped[list[TeamMember]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class UserSession(Base):
    """Sessão no servidor. O cookie leva só um identificador aleatório; aqui fica o hash."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    csrf_token_hash: Mapped[str] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(lazy="joined")


class TrustedBrowser(Base):
    """Navegador em que a pessoa marcou "não pedir o código por 30 dias" (identity/mfa.py): o
    login nele pede só a senha. O cookie leva o segredo; aqui fica o hash."""

    __tablename__ = "mfa_trusted_browsers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    ip: Mapped[str | None] = mapped_column(INET)
    user_agent: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuthToken(Base):
    """Convite e redefinição de senha, de uso único (docs/09 §9.4), e o passo do meio do login com
    a verificação em duas etapas (`mfa`, identity/mfa.py)."""

    __tablename__ = "auth_tokens"
    __table_args__ = (
        CheckConstraint("purpose IN ('invite', 'password_reset', 'mfa')", name="purpose"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    user: Mapped[User] = relationship(lazy="joined")


class ApiToken(Base):
    """Token de API (`Authorization: Bearer`): age em nome do usuário, com as permissões dele e
    só no que `permissions` deixa (`identity/token_access.py`). Aqui fica só o hash."""

    __tablename__ = "api_tokens"
    __table_args__ = (
        CheckConstraint("whatsapp_chats IN ('all', 'groups', 'selected')", name="whatsapp_chats"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(Text)
    permissions: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    # O alcance no WhatsApp (as ferramentas do MCP): os números (vazio: nenhum) e, neles, as
    # conversas: all (todas), groups (só os grupos) ou selected (só `whatsapp_groups`).
    whatsapp_channels: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID), server_default=text("'{}'")
    )
    whatsapp_chats: Mapped[str] = mapped_column(Text, server_default=text("'all'"))
    whatsapp_groups: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID), server_default=text("'{}'")
    )
    token_hash: Mapped[str] = mapped_column(Text, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(lazy="joined")


class IdempotencyKey(Base):
    """`Idempotency-Key` de um POST com token de API (docs/05): a resposta de sucesso fica guardada
    e é repetida, sem executar de novo, para a mesma chave do mesmo token."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("owner_hash", "key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    # SHA-256 do header Authorization: a chave vale para um token.
    owner_hash: Mapped[str] = mapped_column(Text)
    key: Mapped[str] = mapped_column(Text)
    # SHA-256 do método, do caminho e do corpo: a mesma chave com outra requisição é recusada.
    fingerprint: Mapped[str] = mapped_column(Text)
    # Nulo enquanto a primeira requisição está em andamento.
    status_code: Mapped[int | None] = mapped_column(SmallInteger)
    headers: Mapped[list[list[str]] | None] = mapped_column(JSONB)
    body: Mapped[bytes | None] = mapped_column(BYTEA)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LoginIpFailure(Base):
    """Uma tentativa de login de um IP, que conta como falha até dar certo (`ratelimit.py`); com
    a senha errada, também da conta (`user_id`). UNLOGGED: dado passageiro, mais rápido de
    gravar; se o PostgreSQL cair, some, como sumia da memória quando a API reiniciava."""

    __tablename__ = "login_ip_failures"
    __table_args__ = (
        Index("login_ip_failures_ip_idx", "ip", "at"),
        Index("login_ip_failures_user_id_idx", "user_id", "ip", "at"),
        {"prefixes": ["UNLOGGED"]},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ip: Mapped[str] = mapped_column(Text)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
