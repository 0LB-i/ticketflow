"""Números do WhatsApp (canais), os responsáveis, as conversas e as mensagens.

As mensagens ficam guardadas aqui porque o WhatsApp não as guarda para buscar depois: os
servidores apagam a mensagem quando ela é entregue, e o histórico chega uma vez só, no pareamento.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from chamados.db.base import Base
from chamados.modules.identity.models import User
from chamados.modules.organization.models import Team

STATES = ("new", "pairing", "connected", "disconnected", "logged_out", "passkey_required")
KINDS = (
    "text",
    "image",
    "video",
    "gif",
    "audio",
    "voice",
    "document",
    "sticker",
    "location",
    "contact",
    "poll",
    "other",
)
# As nossas: pending → sent → delivered → read (os ticks); as de fora: received.
STATUSES = ("pending", "sent", "delivered", "read", "failed", "received")


class WhatsAppChannel(Base):
    """Um número ligado ao TicketFlow. Os membros do grupo (`team_id`) veem e respondem as
    conversas; `state` é o último estado que a ponte informou."""

    __tablename__ = "whatsapp_channels"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 100", name="name"),
        CheckConstraint(f"state IN {STATES}", name="state"),
        CheckConstraint("auto_reply_pause BETWEEN 1 AND 1440", name="auto_reply_pause"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    name: Mapped[str] = mapped_column(Text)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    phone: Mapped[str | None] = mapped_column(Text)  # o número pareado (só dígitos)
    state: Mapped[str] = mapped_column(Text, server_default=text("'new'"))
    # O nome de quem respondeu em negrito no começo da mensagem (*Ana:*), para o cliente saber.
    sign_messages: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # A resposta automática fora do expediente do grupo do número (só o administrador configura):
    # vai na primeira mensagem do cliente e, depois, só passada a pausa (minutos) desde a última.
    auto_reply_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    auto_reply_text: Mapped[str | None] = mapped_column(Text)
    auto_reply_pause: Mapped[int] = mapped_column(Integer, server_default=text("15"))
    # A foto, o vídeo ou o áudio que vai com ela (na pasta media; o texto vira a legenda).
    auto_reply_media_path: Mapped[str | None] = mapped_column(Text)
    auto_reply_media_mime: Mapped[str | None] = mapped_column(Text)
    auto_reply_media_name: Mapped[str | None] = mapped_column(Text)
    auto_reply_media_size: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    team: Mapped[Team] = relationship(lazy="joined")
    # Só a administração do número usa (channels.all_channels e channel_by_id carregam): a tela do
    # chat lê o número a cada atualização e não precisa dos responsáveis.
    managers: Mapped[list["WhatsAppChannelManager"]] = relationship(
        lazy="raise", cascade="all, delete-orphan"
    )


class WhatsAppChannelManager(Base):
    """Responsável pelo número: decide quem do grupo tem acesso a cada conversa (fase 2)."""

    __tablename__ = "whatsapp_channel_managers"

    channel_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_channels.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )

    user: Mapped[User] = relationship(lazy="joined")


class WhatsAppChat(Base):
    """Uma conversa do número: com um contato ou um grupo do WhatsApp (`jid` termina em @g.us)."""

    __tablename__ = "whatsapp_chats"
    __table_args__ = (
        UniqueConstraint("channel_id", "jid"),
        # Sem índice no `last_message_at` e com 20% de cada página livres: cada mensagem que chega
        # muda o `last_message_at`, e o UPDATE fica na mesma página, sem reescrever os índices
        # (migração base). A lista começa pelas fixadas e não usaria o índice.
        {"postgresql_with": {"fillfactor": 80}},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    channel_id: Mapped[int] = mapped_column(ForeignKey("whatsapp_channels.id", ondelete="CASCADE"))
    jid: Mapped[str] = mapped_column(Text)
    is_group: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    name: Mapped[str | None] = mapped_column(Text)  # do contato, do grupo ou o pushName
    # O nome de exibição: só no TicketFlow (o pessoal da plataforma vê no lugar do `name`).
    display_name: Mapped[str | None] = mapped_column(Text)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A foto do contato ou do grupo (a miniatura do WhatsApp), na pasta media; nula sem foto (ou
    # escondida pela privacidade). `avatar_checked_at`: quando a ponte olhou pela última vez (agenda
    # a próxima; não avisa a tela). `avatar_hash`: do conteúdo, muda só quando a foto muda (`?v=`).
    avatar_path: Mapped[str | None] = mapped_column(Text)
    avatar_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    avatar_hash: Mapped[str | None] = mapped_column(Text)
    # Bloqueada por um responsável do número (só no TicketFlow): some da lista e da busca de todos,
    # e as mensagens continuam chegando e sendo guardadas, sem contar como não lidas.
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # O cliente da conversa, escolhido pelos responsáveis do número (sem ele, o do telefone).
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id", ondelete="SET NULL"))
    # A última resposta automática a esta conversa (a pausa conta a partir dela).
    auto_replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    blocked_by: Mapped[User | None] = relationship(lazy="joined")


class WhatsAppUnread(Base):
    """As mensagens não lidas de cada pessoa numa conversa (sem linha: nenhuma). Cada mensagem nova
    conta para cada membro do grupo do número, menos quem a mandou (service._count_unread); abrir
    a conversa apaga só a linha de quem abriu (migração 0002)."""

    __tablename__ = "whatsapp_unread"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    chat_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_chats.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    count: Mapped[int] = mapped_column(Integer)


class WhatsAppPin(Base):
    """Conversa fixada no topo da lista, de cada pessoa (só no TicketFlow, não no celular).
    `position`: a ordem entre as fixadas, que a pessoa muda arrastando (a menor fica em cima)."""

    __tablename__ = "whatsapp_pins"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    chat_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_chats.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    position: Mapped[int] = mapped_column(Integer)


class WhatsAppMute(Base):
    """Conversa silenciada por uma pessoa (só no TicketFlow, não no celular): as não lidas dela
    aparecem na linha, em cinza, mas não contam no número da aba WhatsApp nem no aviso do menu.
    `until`: até quando (nula: sempre); passado o prazo, vale como não silenciada (migração
    0029)."""

    __tablename__ = "whatsapp_mutes"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    chat_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_chats.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# As cores das etiquetas (as do badge(), _ui.html), na ordem do arco-íris, como na janela.
TAG_COLORS = (
    "red",
    "orange",
    "amber",
    "yellow",
    "lime",
    "green",
    "teal",
    "cyan",
    "blue",
    "indigo",
    "violet",
    "fuchsia",
    "pink",
    "gray",
)


class WhatsAppTag(Base):
    """Etiqueta das conversas de um número (só no TicketFlow, não no WhatsApp): a mesma para todos
    que atendem o número. Só os responsáveis pelo número criam, editam e apagam."""

    __tablename__ = "whatsapp_tags"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 40", name="name"),
        CheckConstraint(f"color IN {TAG_COLORS}", name="color"),
        # O nome não se repete no número (sem diferença de maiúsculas).
        Index(
            "whatsapp_tags_channel_name_key", "channel_id", func.lower(text("name")), unique=True
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    channel_id: Mapped[int] = mapped_column(ForeignKey("whatsapp_channels.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)
    color: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WhatsAppChatTag(Base):
    """As etiquetas de cada conversa (qualquer pessoa que atende o número põe e tira)."""

    __tablename__ = "whatsapp_chat_tags"

    chat_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_chats.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_tags.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class WhatsAppMessage(Base):
    """Mensagem de uma conversa. `wa_id` é o id do WhatsApp (o das enviadas daqui é gerado pelo
    TicketFlow antes do envio, e a cópia que a ponte devolve é ignorada pelo índice único).
    `author_id`: quem do TicketFlow mandou; nossa sem autor = mandada pelo celular. `forwarded`:
    encaminhada (daqui, de outra conversa do número; ou a que chegou marcada assim)."""

    __tablename__ = "whatsapp_messages"
    __table_args__ = (
        # Uma vez por conversa; com o `wa_id` primeiro, serve também aos ticks e aos arquivos
        # baixados, que chegam só com o id do WhatsApp (sem a conversa). Migração base.
        UniqueConstraint("wa_id", "chat_id"),
        CheckConstraint(f"kind IN {KINDS}", name="kind"),
        CheckConstraint(f"status IN {STATUSES}", name="status"),
        # A conversa aberta: as mensagens da mais nova para trás.
        Index("whatsapp_messages_chat_idx", "chat_id", text("sent_at DESC"), text("id DESC")),
        # O último nome com que cada um mandou mensagem (o painel lateral).
        Index(
            "whatsapp_messages_sender_idx",
            "sender_jid",
            text("sent_at DESC"),
            postgresql_where=text("sender_name IS NOT NULL"),
        ),
        # As fixadas da conversa (a faixa no topo dela), sem passar pelas outras mensagens.
        Index(
            "whatsapp_messages_pinned_idx",
            "chat_id",
            postgresql_where=text("pinned_until IS NOT NULL"),
        ),
        # 10% de cada página livres para os ticks: o UPDATE do status fica na mesma página, sem
        # entrar de novo nos índices (migração base).
        {"postgresql_with": {"fillfactor": 90}},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("whatsapp_chats.id", ondelete="CASCADE"))
    wa_id: Mapped[str] = mapped_column(Text)
    from_me: Mapped[bool] = mapped_column(Boolean)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    sender_jid: Mapped[str | None] = mapped_column(Text)  # no grupo, quem mandou
    sender_name: Mapped[str | None] = mapped_column(Text)  # o pushName de quem mandou
    kind: Mapped[str] = mapped_column(Text, server_default=text("'text'"))
    body: Mapped[str | None] = mapped_column(Text)  # o texto ou a legenda, sem a assinatura
    file_name: Mapped[str | None] = mapped_column(Text)
    # O arquivo (foto, vídeo, áudio, documento), relativo à pasta `media` da ponte; sem ele, a
    # mídia não foi baixada (o histórico grande, o disco quase cheio, o link expirado).
    media_path: Mapped[str | None] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(Text)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    # A mensagem respondida, pelo id do WhatsApp (na mesma conversa): a de lá pode chegar antes
    # dela (o histórico) ou ser de antes do pareamento (aí o balão vai sem a citação).
    reply_to_wa_id: Mapped[str | None] = mapped_column(Text)
    forwarded: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # A localização (o nome dela, quando há, no `body`) e o telefone do contato (só os dígitos; o
    # nome no `body`).
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    contact_phone: Mapped[str | None] = mapped_column(Text)
    # Apagada para todos (a nossa, por quem mandou; a de fora, pelo cliente): o texto e o arquivo
    # saem da mensagem, fica o aviso.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Editada (a nossa, por quem mandou; a de fora, pelo cliente): o `body` é o texto novo.
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # As reações, como no WhatsApp: quem reagiu → o emoji, uma por pessoa (o jid do contato; o
    # número, "me:<id>" de quem reagiu pelo TicketFlow ou "me" pelo celular); nula sem nenhuma.
    # `reacted_at`: a última mudança (a conversa aberta se atualiza).
    reactions: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    reacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Fixada no topo da conversa, como no WhatsApp (por qualquer um: o contato, o número pelo
    # celular ou pelo TicketFlow): até quando (24 horas, 7 dias ou 30 dias depois; nula na que não
    # está fixada) e por quem (como nas reações: o jid do contato, "me:<id>" pelo TicketFlow, "me"
    # pelo celular). `pinned_at`: a última vez que foi fixada ou desafixada (o aviso de antes, do
    # histórico que chega fora de ordem, não vale); nula na que nunca foi.
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pinned_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pinned_by: Mapped[str | None] = mapped_column(Text)
    # Quem a mensagem marca com @: o que aparece no texto depois do @ (o número ou o LID) → o jid
    # e o nome que o TicketFlow conhecia ao gravá-la ({"jid", "name"}); nula sem menção.
    mentions: Mapped[dict[str, dict[str, str | None]] | None] = mapped_column(JSONB)
    automatic: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))  # a resposta
    status: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    author: Mapped[User | None] = relationship(lazy="joined")


class WhatsAppGif(Base):
    """Um GIF da biblioteca do número, como os favoritos do celular: salvo de uma mensagem (o menu
    da mensagem) e enviado pelo painel dos GIFs. O mesmo para todos que atendem o número. O arquivo
    (o MP4 que o WhatsApp manda como GIF) é uma cópia, `gifs/<número>/<sha256>.mp4`: a mensagem
    apagada não o leva. O mesmo GIF não entra duas vezes (`sha256`); salvo de novo, vai para o
    topo (`saved_at`)."""

    __tablename__ = "whatsapp_gifs"
    __table_args__ = (UniqueConstraint("channel_id", "sha256"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("whatsapp_channels.id", ondelete="CASCADE"))
    sha256: Mapped[str] = mapped_column(Text)
    media_path: Mapped[str] = mapped_column(Text)
    file_size: Mapped[int] = mapped_column(BigInteger)
    saved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


BROADCAST_STATUSES = ("scheduled", "sent", "canceled")


class WhatsAppBroadcast(Base):
    """Uma mensagem para todos os grupos do número, agora ou agendada (`scheduled_at`): na hora,
    a tarefa `whatsapp.broadcast` põe uma mensagem em cada grupo na fila, com um tempo sorteado
    entre uma e outra, de 5 s (`channels.INTERVAL_MIN`) a `interval_seconds` (o WhatsApp desconfia
    de muitas de uma vez; o 3 do CHECK é dos envios de antes do sorteio). `groups`: para quantos
    foi."""

    __tablename__ = "whatsapp_broadcasts"
    __table_args__ = (
        CheckConstraint(f"status IN {BROADCAST_STATUSES}", name="status"),
        CheckConstraint("interval_seconds BETWEEN 3 AND 600", name="interval"),
        CheckConstraint("length(body) BETWEEN 1 AND 4096", name="body"),
        CheckConstraint("body IS NOT NULL OR media_path IS NOT NULL", name="content"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    channel_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_channels.id", ondelete="CASCADE"), index=True
    )
    body: Mapped[str | None] = mapped_column(Text)
    # A foto, o vídeo ou o áudio (na pasta media; o texto vira a legenda).
    media_path: Mapped[str | None] = mapped_column(Text)
    media_mime: Mapped[str | None] = mapped_column(Text)
    media_name: Mapped[str | None] = mapped_column(Text)
    media_size: Mapped[int | None] = mapped_column(BigInteger)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    interval_seconds: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default=text("'scheduled'"))
    groups: Mapped[int | None] = mapped_column(Integer)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_by: Mapped[User | None] = relationship(lazy="joined")
