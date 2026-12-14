"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
${imports if imports else ""}
revision: str = ${repr(up_revision)}
down_revision: str | Sequence[str] | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}
    # Every revision ends by setting the schema generation: the previous revision's plus one
    # (CLAUDE.md "Database"). Replace the placeholder; it is not valid SQL on purpose.
    op.execute("PRAGMA user_version = GENERATION")


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
