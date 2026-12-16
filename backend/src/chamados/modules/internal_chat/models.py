"""Conversas do chat interno (de duas pessoas ou o canal de um grupo), o que cada pessoa leu e
fixou, e as mensagens."""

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

KINDS = ("text", "image", "video", "audio", "document", "location", "contact")


class InternalChat(Base):
    """A conversa de duas pessoas, uma só por par (`user_a_id` < `user_b_id`), ou o canal de um
    grupo da organização, um por grupo (só o `team_id`; quem está nele são as pessoas do grupo).
    Nasce com a primeira mensagem (ou ao fixar)."""

    __tablename__ = "internal_chats"
    __table_args__ = (
        UniqueConstraint("user_a_id", "user_b_id"),
        CheckConstraint(
            "team_id IS NULL AND user_a_id < user_b_id"
            " OR team_id IS NOT NULL AND user_a_id IS NULL AND user_b_id IS NULL",
            name="pair",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID, unique=True, server_default=text("gen_random_uuid()")
    )
    user_a_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    user_b_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"), unique=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InternalChatMember(Base):
    """O lado de cada pessoa na conversa: até qual mensagem leu (os ticks azuis e as não lidas),
    até qual chegou à tela dela (✓✓) e a posição entre as fixadas (nula: não fixada)."""

    __tablename__ = "internal_chat_members"

    chat_id: Mapped[int] = mapped_column(
        ForeignKey("internal_chats.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)
    last_read_id: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    last_delivered_id: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    pin_position: Mapped[int | None] = mapped_column(Integer)
    # Só no lado de uma integração com assistente de IA (`agent`): o que ele está fazendo enquanto
    # trabalha ("" trabalhando; o nome da ferramenta em uso); nula parado.
    activity: Mapped[str | None] = mapped_column(Text)


class InternalMessage(Base):
    """Mensagem do chat interno: texto, um arquivo com a legenda, um contato ou a localização.
    `reply_to_id`: a mensagem respondida; `forwarded`: encaminhada de outra conversa;
    `deleted_at`: apagada para todos (o texto e o arquivo saem, fica o aviso)."""

    __tablename__ = "internal_messages"
    __table_args__ = (
        CheckConstraint(f"kind IN {KINDS}", name="kind"),
        # A conversa aberta: as mensagens da mais nova para trás.
        Index("internal_messages_chat_idx", "chat_id", text("id DESC")),
        # As fixadas da conversa (a faixa no topo dela), sem passar pelas outras mensagens.
        Index(
            "internal_messages_pinned_idx",
            "chat_id",
            postgresql_where=text("pinned_until IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("internal_chats.id", ondelete="CASCADE"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(Text, server_default=text("'text'"))
    body: Mapped[str | None] = mapped_column(Text)  # o texto ou a legenda
    file_name: Mapped[str | None] = mapped_column(Text)
    # O arquivo, relativo à pasta `FILES_DIR/chat`; o encaminhado aponta para o mesmo arquivo.
    media_path: Mapped[str | None] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(Text)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    reply_to_id: Mapped[int | None] = mapped_column(
        ForeignKey("internal_messages.id", ondelete="SET NULL")
    )
    forwarded: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # A localização (o nome dela, quando há, no `body`) e o telefone do contato (só os dígitos; o
    # nome no `body`).
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    contact_phone: Mapped[str | None] = mapped_column(Text)
    # Quem a mensagem marca com @: o que aparece no texto depois do @ (o id da pessoa) → o nome
    # dela ao enviar ({"jid": None, "name"}, como no WhatsApp); nula sem menção.
    mentions: Mapped[dict[str, dict[str, str | None]] | None] = mapped_column(JSONB)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # o body é o novo
    # Fixada no topo da conversa (para as duas pessoas): quando, até quando (24 horas, 7 dias ou 30
    # dias depois, como no WhatsApp) e por quem; as três nulas na que não está fixada.
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pinned_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pinned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    author: Mapped[User] = relationship(lazy="joined", foreign_keys=[author_id])
    reply_to: Mapped["InternalMessage | None"] = relationship(
        remote_side=[id], lazy="selectin", join_depth=1
    )
