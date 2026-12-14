"""The `settings` table: one JSON-encoded value per key."""

from sqlalchemy import Text
from sqlalchemy.orm import Mapped, mapped_column

from scribe.storage.models.base import Base


class Setting(Base):
    __tablename__ = "settings"

    # The released schema has no NOT NULL on the primary key (SQLite then allows NULL there), so
    # the model says nullable too, or `alembic check` would see a difference.
    key: Mapped[str] = mapped_column(Text, primary_key=True, nullable=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
