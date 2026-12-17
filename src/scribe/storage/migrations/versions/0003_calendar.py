"""Calendar tables: schema generation 3.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17 22:37:57.474616
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "calendar_accounts",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("vendor_id", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("authority", sa.Text(), nullable=True),
        sa.Column("registration_source", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("state_changed_at", sa.Text(), nullable=False),
        sa.Column("last_sync_at", sa.Text(), nullable=True),
        sa.Column("removing", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "meetings",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("ical_uid", sa.Text(), nullable=True),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("join_key", sa.Text(), nullable=False),
        sa.Column("start_utc", sa.Text(), nullable=False),
        sa.Column("end_utc", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("organiser_name", sa.Text(), nullable=False),
        sa.Column("organiser_address", sa.Text(), nullable=False),
        sa.Column("series_key", sa.Text(), nullable=True),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("join_url", sa.Text(), nullable=True),
        sa.Column("marked_for_recording", sa.Boolean(), nullable=False),
        sa.Column("marked_by", sa.Text(), nullable=False),
        sa.Column("skipped", sa.Boolean(), nullable=False),
        sa.Column("remind_state", sa.Text(), nullable=False),
        sa.Column("reminded_for_start_utc", sa.Text(), nullable=True),
        sa.Column("snooze_until", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_meetings_series_key", "meetings", ["series_key"], unique=False)
    op.create_index("ix_meetings_start_utc", "meetings", ["start_utc"], unique=False)
    op.create_index(
        "ux_meetings_dedupe_key_start_utc", "meetings", ["dedupe_key", "start_utc"], unique=True
    )
    op.create_table(
        "reminder_rules",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ux_reminder_rules_scope_key", "reminder_rules", ["scope", "key"], unique=True)
    op.create_table(
        "calendar_watched",
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("calendar_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("watched", sa.Boolean(), nullable=False),
        sa.Column("position", sa.Text(), nullable=True),
        sa.Column("position_kind", sa.Text(), nullable=False),
        sa.Column("synced_through", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["calendar_accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("account_id", "calendar_id"),
    )
    op.create_table(
        "meeting_sources",
        sa.Column("meeting_id", sa.Text(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("calendar_id", sa.Text(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("etag", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["calendar_accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["meeting_id"], ["meetings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("meeting_id", "account_id", "calendar_id", "event_id"),
    )
    # Autogenerate cannot compare or emit an expression index: one address, whatever its case.
    op.create_index(
        "ux_calendar_accounts_vendor_address",
        "calendar_accounts",
        ["vendor_id", sa.text("lower(address)")],
        unique=True,
    )
    op.execute("PRAGMA user_version = 3")


def downgrade() -> None:
    op.drop_table("meeting_sources")
    op.drop_table("calendar_watched")
    op.drop_index("ux_reminder_rules_scope_key", table_name="reminder_rules")
    op.drop_table("reminder_rules")
    op.drop_index("ux_meetings_dedupe_key_start_utc", table_name="meetings")
    op.drop_index("ix_meetings_start_utc", table_name="meetings")
    op.drop_index("ix_meetings_series_key", table_name="meetings")
    op.drop_table("meetings")
    op.drop_index("ux_calendar_accounts_vendor_address", table_name="calendar_accounts")
    op.drop_table("calendar_accounts")
    op.execute("PRAGMA user_version = 2")
