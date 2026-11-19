"""As mensagens rápidas de cada pessoa: o atalho (o que se digita depois de //) e o texto."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from chamados.db.base import Base


class QuickReply(Base):
    """Uma mensagem rápida, só da pessoa (`user_id`). O atalho é único por pessoa, em minúsculas."""

    __tablename__ = "quick_replies"
    __table_args__ = (
        UniqueConstraint("user_id", "shortcut"),
        CheckConstraint("length(shortcut) BETWEEN 1 AND 30", name="shortcut"),
        CheckConstraint("length(body) BETWEEN 1 AND 4096", name="body"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    shortcut: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
