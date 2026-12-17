"""Stored calendar accounts and their watched calendars (design D5).

Every method raises `DataUnavailable` when the database cannot be used, as `Database.session`
does. Times are aware datetimes outside and UTC ISO 8601 text inside. Tokens and secrets are not
here: they are in the vault. Titles and addresses are the user's data and are never logged.

Foreign-key enforcement is not switched on in the database, so the cascades declared on the tables
are not relied on: children are deleted explicitly, and a meeting left with no sources is deleted.
"""

from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from sqlalchemy import delete, func, literal_column, select, update
from sqlalchemy.orm import Session

from scribe.core.calendar_types import AccountRecord, AccountState, CalendarInfo, WatchedCalendar
from scribe.storage.database import Database
from scribe.storage.models import (
    CalendarAccountRow,
    MeetingRow,
    MeetingSourceRow,
    WatchedCalendarRow,
)

_CHUNK = 500


class AccountExists(Exception):
    """The vendor already has an account with this address (compared ignoring case)."""

    def __init__(self, existing: AccountRecord) -> None:
        super().__init__("An account with this address is already connected.")
        self.existing = existing


def _text(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("times must be timezone-aware")
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _optional_text(moment: datetime | None) -> str | None:
    return None if moment is None else _text(moment)


def _account(row: CalendarAccountRow) -> AccountRecord:
    return AccountRecord.model_validate(row, from_attributes=True)


def _calendar(row: WatchedCalendarRow) -> WatchedCalendar:
    # The column is NOT NULL, so "no position kind" is stored as empty text.
    return WatchedCalendar.model_validate(
        {
            "account_id": row.account_id,
            "calendar_id": row.calendar_id,
            "name": row.name,
            "is_primary": row.is_primary,
            "watched": row.watched,
            "position": row.position,
            "position_kind": row.position_kind or None,
            "synced_through": row.synced_through,
        }
    )


def _find(session: Session, vendor_id: str, address: str) -> CalendarAccountRow | None:
    return session.scalar(
        select(CalendarAccountRow).where(
            CalendarAccountRow.vendor_id == vendor_id,
            func.lower(CalendarAccountRow.address) == address.lower(),
        )
    )


def _drop_sources(session: Session, account_id: str, calendar_ids: Collection[str]) -> list[str]:
    """Deletes the account's sources in these calendars, then the meetings left with no source.

    Returns the ids of the deleted meetings.
    """
    ids = list(calendar_ids)
    touched: set[str] = set()
    for start in range(0, len(ids), _CHUNK):
        part = ids[start : start + _CHUNK]
        match = (
            MeetingSourceRow.account_id == account_id,
            MeetingSourceRow.calendar_id.in_(part),
        )
        touched.update(session.scalars(select(MeetingSourceRow.meeting_id).where(*match)))
        session.execute(delete(MeetingSourceRow).where(*match))
    return _drop_orphans(session, touched)


def _drop_orphans(session: Session, candidates: Collection[str]) -> list[str]:
    """Deletes those of `candidates` that have no source left; returns their ids."""
    ids = sorted(candidates)
    orphans: list[str] = []
    for start in range(0, len(ids), _CHUNK):
        part = ids[start : start + _CHUNK]
        has_source = select(MeetingSourceRow.meeting_id).where(
            MeetingSourceRow.meeting_id == MeetingRow.id
        )
        orphans.extend(
            session.scalars(
                select(MeetingRow.id).where(MeetingRow.id.in_(part), ~has_source.exists())
            )
        )
    for start in range(0, len(orphans), _CHUNK):
        session.execute(
            delete(MeetingRow).where(MeetingRow.id.in_(orphans[start : start + _CHUNK]))
        )
    return orphans


class CalendarStore:
    """Calendar accounts and watched calendars, each method one short transaction."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add_account(
        self,
        *,
        vendor_id: str,
        address: str,
        display_name: str,
        client_id: str,
        authority: str | None,
        registration_source: Literal["own", "builtin"],
        now: datetime,
    ) -> AccountRecord:
        """The new account. Raises `AccountExists` for the same vendor and address, any case."""
        stamp = _text(now)  # before the session: refuse early
        with self._db.session() as session:
            if (existing := _find(session, vendor_id, address)) is not None:
                raise AccountExists(_account(existing))
            row = CalendarAccountRow(
                id=uuid4().hex,
                vendor_id=vendor_id,
                address=address,
                display_name=display_name,
                client_id=client_id,
                authority=authority,
                registration_source=registration_source,
                state=AccountState.WORKING.value,
                state_changed_at=stamp,
                last_sync_at=None,
                removing=False,
            )
            session.add(row)
            session.flush()
            return _account(row)

    def get_account(self, account_id: str) -> AccountRecord | None:
        with self._db.session() as session:
            row = session.get(CalendarAccountRow, account_id)
            return None if row is None else _account(row)

    def list_accounts(self) -> list[AccountRecord]:
        with self._db.session() as session:
            rows = session.scalars(select(CalendarAccountRow).order_by(literal_column("rowid")))
            return [_account(row) for row in rows]

    def find_account(self, vendor_id: str, address: str) -> AccountRecord | None:
        with self._db.session() as session:
            row = _find(session, vendor_id, address)
            return None if row is None else _account(row)

    def set_state(self, account_id: str, state: AccountState, now: datetime) -> None:
        stamp = _text(now)
        with self._db.session() as session:
            session.execute(
                update(CalendarAccountRow)
                .where(CalendarAccountRow.id == account_id)
                .values(state=state.value, state_changed_at=stamp)
            )

    def set_last_sync(self, account_id: str, at: datetime) -> None:
        stamp = _text(at)
        with self._db.session() as session:
            session.execute(
                update(CalendarAccountRow)
                .where(CalendarAccountRow.id == account_id)
                .values(last_sync_at=stamp)
            )

    def set_removing(self, account_id: str) -> None:
        with self._db.session() as session:
            session.execute(
                update(CalendarAccountRow)
                .where(CalendarAccountRow.id == account_id)
                .values(removing=True)
            )

    def delete_account(self, account_id: str) -> list[str]:
        """Deletes the account, its calendars and its sources. Returns the ids of the meetings
        that lost their last source and were deleted too.
        """
        with self._db.session() as session:
            touched = set(
                session.scalars(
                    select(MeetingSourceRow.meeting_id).where(
                        MeetingSourceRow.account_id == account_id
                    )
                )
            )
            session.execute(
                delete(MeetingSourceRow).where(MeetingSourceRow.account_id == account_id)
            )
            session.execute(
                delete(WatchedCalendarRow).where(WatchedCalendarRow.account_id == account_id)
            )
            session.execute(delete(CalendarAccountRow).where(CalendarAccountRow.id == account_id))
            return _drop_orphans(session, touched)

    def replace_calendars(self, account_id: str, found: Sequence[CalendarInfo]) -> list[str]:
        """Makes the account's calendars match `found`.

        Calendars still present keep their watched flag and position; new ones are watched only if
        primary; vanished ones are dropped with their sources. Returns the dropped calendar ids.
        """
        with self._db.session() as session:
            existing = {
                row.calendar_id: row
                for row in session.scalars(
                    select(WatchedCalendarRow).where(WatchedCalendarRow.account_id == account_id)
                )
            }
            current = {info.id: info for info in found}
            for calendar_id, info in current.items():
                if (row := existing.get(calendar_id)) is not None:
                    row.name, row.is_primary = info.name, info.is_primary
                else:
                    session.add(
                        WatchedCalendarRow(
                            account_id=account_id,
                            calendar_id=calendar_id,
                            name=info.name,
                            is_primary=info.is_primary,
                            watched=info.is_primary,
                            position=None,
                            position_kind="",
                            synced_through=None,
                        )
                    )
            dropped = [cid for cid in existing if cid not in current]
            for start in range(0, len(dropped), _CHUNK):
                session.execute(
                    delete(WatchedCalendarRow).where(
                        WatchedCalendarRow.account_id == account_id,
                        WatchedCalendarRow.calendar_id.in_(dropped[start : start + _CHUNK]),
                    )
                )
            _drop_sources(session, account_id, dropped)
            return dropped

    def list_calendars(self, account_id: str) -> list[WatchedCalendar]:
        """Primary first, then by name."""
        with self._db.session() as session:
            rows = session.scalars(
                select(WatchedCalendarRow)
                .where(WatchedCalendarRow.account_id == account_id)
                .order_by(
                    WatchedCalendarRow.is_primary.desc(),
                    WatchedCalendarRow.name,
                    WatchedCalendarRow.calendar_id,
                )
            )
            return [_calendar(row) for row in rows]

    def set_watched(self, account_id: str, watched_ids: Collection[str]) -> list[str]:
        """Watches exactly these of the account's calendars. Returns the ids of the meetings whose
        sources went away with the unwatched calendars and which were deleted for having none left.
        """
        chosen = set(watched_ids)
        with self._db.session() as session:
            rows = session.scalars(
                select(WatchedCalendarRow).where(WatchedCalendarRow.account_id == account_id)
            ).all()
            unwatched: list[str] = []
            for row in rows:
                row.watched = row.calendar_id in chosen
                if not row.watched:
                    unwatched.append(row.calendar_id)
            session.flush()
            return _drop_sources(session, account_id, unwatched)

    def set_position(
        self,
        account_id: str,
        calendar_id: str,
        position: str | None,
        kind: str | None,
        through: datetime | None,
    ) -> None:
        """Saves the vendor's opaque position. The kind is stored as empty when there is none."""
        stamp = _optional_text(through)
        with self._db.session() as session:
            session.execute(
                update(WatchedCalendarRow)
                .where(
                    WatchedCalendarRow.account_id == account_id,
                    WatchedCalendarRow.calendar_id == calendar_id,
                )
                .values(position=position, position_kind=kind or "", synced_through=stamp)
            )
