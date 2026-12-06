"""Os links da tela Ferramentas: os da empresa (sem dono, cadastrados por quem tem
`admin.settings`) e os de cada pessoa."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Identity, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from chamados.db.base import Base


class ToolLink(Base):
    """Um link. `owner_id` nulo: da empresa, que todos veem; senão, só da pessoa."""

    __tablename__ = "tool_links"
    __table_args__ = (
        CheckConstraint("length(title) BETWEEN 1 AND 80", name="title"),
        CheckConstraint("length(url) BETWEEN 1 AND 2048", name="url"),
        CheckConstraint("length(category) <= 40", name="category"),
        CheckConstraint("length(description) <= 200", name="description"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
