"""Baseline: schema generation 1, as released in v0.1.0 and v0.1.1 (design D6).

The statements are verbatim copies of the hand-written generation-1 migration, so `sqlite_master`
holds exactly the text released versions wrote and restore keeps accepting their backups. Never
edit a released revision: add a new one.

Revision ID: 0001
Revises:
Create Date: 2026-12-14
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATEMENTS: tuple[str, str] = (
    "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE files(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL UNIQUE,"
    " size INTEGER NOT NULL, created_at TEXT NOT NULL, details TEXT NOT NULL)",
)


def upgrade() -> None:
    for statement in STATEMENTS:
        op.execute(statement)
    op.execute("PRAGMA user_version = 1")


def downgrade() -> None:
    op.execute("DROP TABLE files")
    op.execute("DROP TABLE settings")
    op.execute("PRAGMA user_version = 0")
