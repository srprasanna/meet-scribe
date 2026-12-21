"""The calendar tables (design D5). Times are UTC ISO 8601 text; ids are random UUID text.

Titles and addresses are stored here and nowhere else. Tokens and secrets are never in the
database: they are in the vault.
"""

from sqlalchemy import Boolean, ForeignKey, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from scribe.storage.models.base import Base


class CalendarAccountRow(Base):
    __tablename__ = "calendar_accounts"
    __table_args__ = (
        Index(
            "ux_calendar_accounts_vendor_address", "vendor_id", text("lower(address)"), unique=True
        ),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    vendor_id: Mapped[str] = mapped_column(Text, nullable=False)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    client_id: Mapped[str] = mapped_column(Text, nullable=False)
    authority: Mapped[str | None] = mapped_column(Text, nullable=True)
    registration_source: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    state_changed_at: Mapped[str] = mapped_column(Text, nullable=False)
    last_sync_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    removing: Mapped[bool] = mapped_column(Boolean, nullable=False)


class WatchedCalendarRow(Base):
    __tablename__ = "calendar_watched"

    account_id: Mapped[str] = mapped_column(
        Text, ForeignKey("calendar_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    calendar_id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False)
    watched: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # The delta link or sync token: opaque, not a secret, never logged.
    position: Mapped[str | None] = mapped_column(Text, nullable=True)
    position_kind: Mapped[str] = mapped_column(Text, nullable=False)
    synced_through: Mapped[str | None] = mapped_column(Text, nullable=True)


class MeetingRow(Base):
    __tablename__ = "meetings"
    __table_args__ = (
        Index("ux_meetings_dedupe_key_start_utc", "dedupe_key", "start_utc", unique=True),
        Index("ix_meetings_start_utc", "start_utc"),
        Index("ix_meetings_series_key", "series_key"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    ical_uid: Mapped[str | None] = mapped_column(Text, nullable=True)
    # iCalUID, else the normalised join URL, else `account:event_id` (design D6).
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)
    join_key: Mapped[str] = mapped_column(Text, nullable=False)
    start_utc: Mapped[str] = mapped_column(Text, nullable=False)
    end_utc: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    organiser_name: Mapped[str] = mapped_column(Text, nullable=False)
    organiser_address: Mapped[str] = mapped_column(Text, nullable=False)
    series_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    join_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    marked_for_recording: Mapped[bool] = mapped_column(Boolean, nullable=False)
    marked_by: Mapped[str] = mapped_column(Text, nullable=False)
    skipped: Mapped[bool] = mapped_column(Boolean, nullable=False)
    remind_state: Mapped[str] = mapped_column(Text, nullable=False)
    reminded_for_start_utc: Mapped[str | None] = mapped_column(Text, nullable=True)
    snooze_until: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class MeetingSourceRow(Base):
    __tablename__ = "meeting_sources"

    meeting_id: Mapped[str] = mapped_column(
        Text, ForeignKey("meetings.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[str] = mapped_column(
        Text, ForeignKey("calendar_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    calendar_id: Mapped[str] = mapped_column(Text, primary_key=True)
    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    etag: Mapped[str | None] = mapped_column(Text, nullable=True)


class RuleRow(Base):
    __tablename__ = "reminder_rules"
    __table_args__ = (Index("ux_reminder_rules_scope_key", "scope", "key", unique=True),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    scope: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
