"""The `files` table: large files kept beside the database, by relative path."""

from sqlalchemy import Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from scribe.storage.models.base import Base


class FileRow(Base):
    __tablename__ = "files"

    # The released schema has no NOT NULL on the primary key (an INTEGER PRIMARY KEY is the
    # rowid), so the model says nullable too, or `alembic check` would see a difference.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, nullable=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[str] = mapped_column(Text, nullable=False)
