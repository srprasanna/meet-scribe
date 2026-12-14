"""The declarative base shared by every table model."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base of all ORM models. Its metadata is what `alembic check` compares the revisions with.

    The models mirror the schema; they never create it. Every schema change is an Alembic revision
    in `scribe.storage.migrations`.
    """
