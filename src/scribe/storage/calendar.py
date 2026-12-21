"""Stored calendar accounts and their watched calendars (design D5).

Every method raises `DataUnavailable` when the database cannot be used, as `Database.session`
does. Times are aware datetimes outside and UTC ISO 8601 text inside. Tokens and secrets are not
here: they are in the vault. Titles and addresses are the user's data and are never logged.

Foreign-key enforcement is not switched on in the database, so the cascades declared on the tables
are not relied on: children are deleted explicitly, and a meeting left with no sources is deleted.
"""

from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime
from enum import Enum
from typing import Final, Literal
from uuid import uuid4

from sqlalchemy import delete, func, insert, literal_column, or_, select, update
from sqlalchemy.orm import Session

from scribe.core.calendar_types import (
    AccountRecord,
    AccountState,
    CalendarInfo,
    ChangeSummary,
    MarkedBy,
    MeetingRecord,
    NewPosition,
    RemindState,
    RuleAction,
    RuleRecord,
    RuleScope,
    SourceEvent,
    SourceRef,
    WatchedCalendar,
)
from scribe.storage.database import Database
from scribe.storage.models import (
    CalendarAccountRow,
    MeetingRow,
    MeetingSourceRow,
    RuleRow,
    WatchedCalendarRow,
)

_CHUNK = 500


class _Unchecked(Enum):
    UNCHECKED = "unchecked"


UNCHECKED: Final = _Unchecked.UNCHECKED
"""`expected_position` not given: the stored position is not compared."""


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


# What a meeting's start moving takes away: the user's choices hold only for the same start.
_RESET = {
    "remind_state": RemindState.PENDING.value,
    "skipped": False,
    "reminded_for_start_utc": None,
    "snooze_until": None,
    "marked_for_recording": False,
    "marked_by": MarkedBy.USER.value,
}


def _fields(event: SourceEvent) -> dict[str, object]:
    """The descriptive columns of a meeting as this event states them (not its identity)."""
    return {
        "ical_uid": event.ical_uid,
        "series_key": event.series_key,
        "title": event.title,
        "end_utc": _text(event.end),
        "organiser_name": event.organiser_name or "",
        "organiser_address": event.organiser_address or "",
        "platform": event.platform.value,
        "join_url": event.join_url,
        "join_key": event.join_url or "",
    }


def _rule_key(scope: RuleScope, key: str) -> str:
    """An organiser's address is stored lower-cased (Python's `lower`, never SQLite's, which
    only knows ASCII) so that one address is one rule; a series key is kept exactly.
    """
    key = key.strip().lower() if scope is RuleScope.ORGANISER else key
    if not key:
        raise ValueError("a rule needs a key")
    return key


def _chunks[T](items: Sequence[T]) -> Iterable[Sequence[T]]:
    for start in range(0, len(items), _CHUNK):
        yield items[start : start + _CHUNK]


def _find(session: Session, vendor_id: str, address: str) -> CalendarAccountRow | None:
    return session.scalar(
        select(CalendarAccountRow).where(
            CalendarAccountRow.vendor_id == vendor_id,
            func.lower(CalendarAccountRow.address) == address.lower(),
        )
    )


def _writable(session: Session, account_id: str) -> bool:
    """Whether the account exists and is not being removed: what is read for one that is gone
    or going must not be written back (a sync that ran while it was removed).
    """
    removing = session.scalar(
        select(CalendarAccountRow.removing).where(CalendarAccountRow.id == account_id)
    )
    return removing is False


def _watched(session: Session, account_id: str, calendar_id: str) -> bool:
    """Whether the account is writable and watches this calendar: what a sync read from one the
    user stopped watching meanwhile must not be written back (no later sync would remove it).
    """
    watched = session.scalar(
        select(WatchedCalendarRow.watched).where(
            WatchedCalendarRow.account_id == account_id,
            WatchedCalendarRow.calendar_id == calendar_id,
        )
    )
    return watched is True and _writable(session, account_id)


def _position_is(
    session: Session, account_id: str, calendar_id: str, expected: str | _Unchecked | None
) -> bool:
    """Whether the calendar's stored position is still `expected` (always, if unchecked)."""
    if expected is UNCHECKED:
        return True
    stored = session.scalar(
        select(WatchedCalendarRow.position).where(
            WatchedCalendarRow.account_id == account_id,
            WatchedCalendarRow.calendar_id == calendar_id,
        )
    )
    return stored == expected


def _save_position(session: Session, account_id: str, calendar_id: str, new: NewPosition) -> None:
    values: dict[str, object] = {"position": new.position, "position_kind": new.kind or ""}
    if new.through is not None:
        values["synced_through"] = _text(new.through)
    session.execute(
        update(WatchedCalendarRow)
        .where(
            WatchedCalendarRow.account_id == account_id,
            WatchedCalendarRow.calendar_id == calendar_id,
        )
        .values(**values)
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
        account_id: str | None = None,
    ) -> AccountRecord:
        """The new account. Raises `AccountExists` for the same vendor and address, any case.

        `account_id` is the id to give it (a random UUID hex the caller chose, so that its vault
        entries can be written before the row); a new one by default.
        """
        stamp = _text(now)  # before the session: refuse early
        with self._db.session() as session:
            if (existing := _find(session, vendor_id, address)) is not None:
                raise AccountExists(_account(existing))
            row = CalendarAccountRow(
                id=account_id or uuid4().hex,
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

    def set_signed_in(
        self,
        account_id: str,
        *,
        client_id: str,
        authority: str | None,
        registration_source: Literal["own", "builtin"],
        now: datetime,
    ) -> None:
        """An account signed in again: its new registration and state `working`, together."""
        stamp = _text(now)
        with self._db.session() as session:
            session.execute(
                update(CalendarAccountRow)
                .where(CalendarAccountRow.id == account_id)
                .values(
                    client_id=client_id,
                    authority=authority,
                    registration_source=registration_source,
                    state=AccountState.WORKING.value,
                    state_changed_at=stamp,
                )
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
        Nothing is written for an account that is gone or being removed.
        """
        with self._db.session() as session:
            if not _writable(session, account_id):
                return []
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

        An unwatched calendar also forgets its position, so that watching it again reads it in
        full (a delta from the old position would bring back only what changed since).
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
                    row.position, row.position_kind, row.synced_through = None, "", None
            session.flush()
            return _drop_sources(session, account_id, unwatched)

    def set_position(
        self,
        account_id: str,
        calendar_id: str,
        position: str | None,
        kind: str | None,
        through: datetime | None,
        *,
        expected_position: str | _Unchecked | None = UNCHECKED,
    ) -> bool:
        """Saves the vendor's opaque position. The kind is stored as empty when there is none.
        Nothing is written for a calendar that is not watched, an account that is gone or being
        removed, or, when `expected_position` is given, a calendar whose stored position is no
        longer that one (compare-and-set, in the same transaction). True if it was written.
        """
        stamp = _optional_text(through)
        with self._db.session() as session:
            if not _watched(session, account_id, calendar_id) or not _position_is(
                session, account_id, calendar_id, expected_position
            ):
                return False
            session.execute(
                update(WatchedCalendarRow)
                .where(
                    WatchedCalendarRow.account_id == account_id,
                    WatchedCalendarRow.calendar_id == calendar_id,
                )
                .values(position=position, position_kind=kind or "", synced_through=stamp)
            )
            return True

    def apply_events(
        self,
        account_id: str,
        calendar_id: str,
        upserts: Sequence[SourceEvent],
        removed_event_ids: Collection[str],
        *,
        replace_all: bool,
        window_start: datetime | None = None,
        now: datetime | None = None,
        expected_position: str | _Unchecked | None = UNCHECKED,
        position: NewPosition | None = None,
    ) -> ChangeSummary:
        """Merges one calendar's events into the meetings, in one transaction.

        Events with the same dedupe key and start are one meeting, whichever account or calendar
        supplies them. A source whose event now has another key or start leaves its old meeting
        (deleted when it has no source left) and joins the new one; a meeting that is only its
        event, and moves, keeps its id but loses the user's choices. With `replace_all` (a full
        read of a window starting at `window_start`, required then) this calendar's sources not in
        `upserts` are removed first, but only those of meetings in the window (ending after
        `window_start`): a read starting now does not report meetings that ended, which stay
        until `prune_ended` removes them. A meeting in progress is in the window. Where several
        sources describe one meeting, the lowest (account, calendar, event) one sets the title and
        times, so two differing calendars do not overwrite each other on every sync. Nothing is
        written for a calendar that is not watched, or an account that is gone or being removed
        (checked in the same transaction as the writes).

        `expected_position` is the stored position the read started from: when given, nothing is
        written (an empty summary) unless the calendar's position is still that one, so that a
        read from before an unwatch and a watch again (which cleared it) cannot write back.
        `position`, when given, is saved in the same transaction.
        """
        through = position.through if position is not None else None
        if through is not None:
            _text(through)  # refuses a naive time before any write
        stamp = _text(now or datetime.now(UTC))
        if replace_all and window_start is None:
            raise ValueError("a full read needs its window start")
        low = None if window_start is None else _text(window_start)
        prepared = {
            e.event_id: (e, _text(e.start), _fields(e)) for e in upserts
        }  # the last of an event id wins; refuses naive times before any write
        removed = set(removed_event_ids) - prepared.keys()
        mine = (
            MeetingSourceRow.account_id == account_id,
            MeetingSourceRow.calendar_id == calendar_id,
        )
        with self._db.session() as session:
            if not _watched(session, account_id, calendar_id) or not _position_is(
                session, account_id, calendar_id, expected_position
            ):
                return ChangeSummary()
            if position is not None:
                _save_position(session, account_id, calendar_id, position)
            lost: set[str] = set()  # meetings that lost a source
            gained: set[str] = set()  # meetings that gained or were rewritten
            if low is not None and replace_all:
                every = set(
                    session.scalars(
                        select(MeetingSourceRow.event_id)
                        .join(MeetingRow, MeetingRow.id == MeetingSourceRow.meeting_id)
                        .where(*mine, MeetingRow.end_utc > low)
                    )
                )
                removed |= every - prepared.keys()
            for part in _chunks(sorted(removed)):
                match = (*mine, MeetingSourceRow.event_id.in_(part))
                lost.update(session.scalars(select(MeetingSourceRow.meeting_id).where(*match)))
                session.execute(delete(MeetingSourceRow).where(*match))

            known: dict[str, tuple[str, str | None]] = {}
            for part in _chunks(sorted(prepared)):
                for row in session.execute(
                    select(
                        MeetingSourceRow.event_id,
                        MeetingSourceRow.meeting_id,
                        MeetingSourceRow.etag,
                    ).where(*mine, MeetingSourceRow.event_id.in_(part))
                ):
                    known[row.event_id] = (row.meeting_id, row.etag)
            by_key: dict[tuple[str, str], str] = {}
            for part in _chunks(sorted({e.dedupe_key for e, _, _ in prepared.values()})):
                for row in session.execute(
                    select(MeetingRow.id, MeetingRow.dedupe_key, MeetingRow.start_utc).where(
                        MeetingRow.dedupe_key.in_(part)
                    )
                ):
                    by_key[(row.dedupe_key, row.start_utc)] = row.id

            new_meetings: list[dict[str, object]] = []
            new_sources: list[dict[str, object]] = []
            etags: list[dict[str, object]] = []
            seen: dict[str, dict[tuple[str, str, str], SourceEvent]] = {}

            def flush_new() -> None:
                if new_meetings:
                    session.execute(insert(MeetingRow), new_meetings)
                if new_sources:
                    session.execute(insert(MeetingSourceRow), new_sources)
                new_meetings.clear()
                new_sources.clear()

            def source_row(meeting_id: str, event: SourceEvent) -> dict[str, object]:
                return {
                    "meeting_id": meeting_id,
                    "account_id": account_id,
                    "calendar_id": calendar_id,
                    "event_id": event.event_id,
                    "etag": event.etag,
                }

            for event_id, (event, start_text, fields) in prepared.items():
                key = (event.dedupe_key, start_text)
                target = by_key.get(key)
                current = known.get(event_id)
                name = (account_id, calendar_id, event_id)
                if current is not None and target is not None and target == current[0]:
                    seen.setdefault(target, {})[name] = event
                    if current[1] != event.etag:
                        etags.append(source_row(target, event))
                    continue
                if current is not None:  # moved to another start or key
                    old_id = current[0]
                    flush_new()
                    session.execute(
                        delete(MeetingSourceRow).where(
                            *mine,
                            MeetingSourceRow.meeting_id == old_id,
                            MeetingSourceRow.event_id == event_id,
                        )
                    )
                    old = session.get(MeetingRow, old_id)
                    left = session.scalar(
                        select(func.count()).where(MeetingSourceRow.meeting_id == old_id)
                    )
                    if target is None and old is not None and not left:
                        by_key.pop((old.dedupe_key, old.start_utc), None)
                        if old.start_utc != start_text:
                            for column, value in _RESET.items():
                                setattr(old, column, value)
                            old.start_utc = start_text
                        old.dedupe_key = event.dedupe_key
                        by_key[key] = target = old.id
                        gained.add(target)
                        new_sources.append(source_row(target, event))
                        seen.setdefault(target, {})[name] = event
                        continue
                    lost.add(old_id)
                if target is None:
                    target = uuid4().hex
                    by_key[key] = target
                    new_meetings.append(
                        {
                            "id": target,
                            "dedupe_key": event.dedupe_key,
                            "start_utc": start_text,
                            **fields,
                            **_RESET,
                            "updated_at": stamp,
                        }
                    )
                gained.add(target)
                new_sources.append(source_row(target, event))
                seen.setdefault(target, {})[name] = event
            flush_new()
            if etags:
                session.execute(update(MeetingSourceRow), etags)
            session.flush()
            gained |= self._rewrite(session, seen, gained, stamp)
            deleted = set(_drop_orphans(session, lost | gained))
            return ChangeSummary(
                changed=frozenset((gained | lost) - deleted), deleted=frozenset(deleted)
            )

    @staticmethod
    def _rewrite(
        session: Session,
        seen: dict[str, dict[tuple[str, str, str], SourceEvent]],
        fresh: Collection[str],
        stamp: str,
    ) -> set[str]:
        """Writes the owner source's description into each meeting it differs from.

        Returns the ids of the meetings that changed. Meetings in `fresh` were written a moment
        ago from one of their events; they are corrected here but already count as changed.
        """
        changed: set[str] = set()
        for part in _chunks(sorted(seen)):
            owner: dict[str, tuple[str, str, str]] = {}
            for row in session.execute(
                select(
                    MeetingSourceRow.meeting_id,
                    MeetingSourceRow.account_id,
                    MeetingSourceRow.calendar_id,
                    MeetingSourceRow.event_id,
                ).where(MeetingSourceRow.meeting_id.in_(part))
            ):
                name = (row.account_id, row.calendar_id, row.event_id)
                if row.meeting_id not in owner or name < owner[row.meeting_id]:
                    owner[row.meeting_id] = name
            for meeting in session.scalars(select(MeetingRow).where(MeetingRow.id.in_(part))):
                event = seen[meeting.id].get(owner.get(meeting.id, ("", "", "")))
                if event is None:
                    continue  # another source describes it
                differs = False
                for column, value in _fields(event).items():
                    if getattr(meeting, column) != value:
                        setattr(meeting, column, value)
                        differs = True
                if differs:
                    meeting.updated_at = stamp
                    changed.add(meeting.id)
        return changed - set(fresh) | (changed & set(fresh))

    def get_meeting(self, meeting_id: str) -> MeetingRecord | None:
        with self._db.session() as session:
            row = session.get(MeetingRow, meeting_id)
            if row is None:
                return None
            return self._records(session, [row])[0]

    def list_meetings(self, start: datetime, end: datetime) -> list[MeetingRecord]:
        """Meetings overlapping [start, end), ordered by start, each with its sources."""
        low, high = _text(start), _text(end)
        with self._db.session() as session:
            rows = session.scalars(
                select(MeetingRow)
                .where(
                    MeetingRow.start_utc < high,
                    or_(MeetingRow.end_utc > low, MeetingRow.start_utc >= low),
                )
                .order_by(MeetingRow.start_utc, MeetingRow.dedupe_key, MeetingRow.id)
            ).all()
            return self._records(session, rows)

    @staticmethod
    def _records(session: Session, rows: Sequence[MeetingRow]) -> list[MeetingRecord]:
        sources: dict[str, list[SourceRef]] = {}
        ids = [row.id for row in rows]
        for part in _chunks(ids):
            for source in session.scalars(
                select(MeetingSourceRow)
                .where(MeetingSourceRow.meeting_id.in_(part))
                .order_by(
                    MeetingSourceRow.account_id,
                    MeetingSourceRow.calendar_id,
                    MeetingSourceRow.event_id,
                )
            ):
                sources.setdefault(source.meeting_id, []).append(
                    SourceRef.model_validate(source, from_attributes=True)
                )
        return [
            MeetingRecord.model_validate(row, from_attributes=True).model_copy(
                update={"sources": tuple(sources.get(row.id, ()))}
            )
            for row in rows
        ]

    def prune_ended(self, before: datetime) -> list[str]:
        """Deletes meetings that ended before `before`, with their sources. Returns their ids."""
        cutoff = _text(before)
        with self._db.session() as session:
            ids = list(session.scalars(select(MeetingRow.id).where(MeetingRow.end_utc < cutoff)))
            for part in _chunks(ids):
                session.execute(
                    delete(MeetingSourceRow).where(MeetingSourceRow.meeting_id.in_(part))
                )
                session.execute(delete(MeetingRow).where(MeetingRow.id.in_(part)))
            return ids

    def _set(self, meeting_id: str, *where: object, **values: object) -> bool:
        with self._db.session() as session:
            result = session.execute(
                update(MeetingRow).where(MeetingRow.id == meeting_id, *where).values(**values)  # type: ignore[arg-type]
            )
            return result.rowcount > 0  # type: ignore[attr-defined]

    def set_mark(self, meeting_id: str, marked: bool, by: MarkedBy | None) -> bool:
        """Marks or unmarks a meeting for recording (nothing records). False if it is gone.

        Unmarking is the user's choice and is remembered (`MarkedBy.CLEARED`), so that no rule
        marks the meeting again; marking, or a change of start time, forgets it."""
        if marked and by is None:
            raise ValueError("a mark needs to say who set it")
        return self._set(
            meeting_id,
            marked_for_recording=marked,
            marked_by=(by or MarkedBy.USER).value if marked else MarkedBy.CLEARED.value,
        )

    def mark_by_rule(self, meeting_id: str) -> bool:
        """Marks an unmarked meeting for recording on a rule's behalf. A mark already there (the
        user's, or another rule's) is left as it is, and so is a meeting the user unmarked; False
        if nothing was marked."""
        return self._set(
            meeting_id,
            MeetingRow.marked_for_recording.is_(False),
            MeetingRow.marked_by != MarkedBy.CLEARED.value,
            marked_for_recording=True,
            marked_by=MarkedBy.RULE.value,
        )

    def clear_rule_mark(self, meeting_id: str) -> bool:
        """Clears a mark a rule set; a mark the user set stays. False if nothing was cleared."""
        return self._set(
            meeting_id,
            MeetingRow.marked_for_recording.is_(True),
            MeetingRow.marked_by == MarkedBy.RULE.value,
            marked_for_recording=False,
            marked_by=MarkedBy.USER.value,
        )

    def set_skipped(self, meeting_id: str, skipped: bool) -> bool:
        """Skips a meeting's reminder; undoing it makes a skipped one pending again."""
        with self._db.session() as session:
            if skipped:
                values: dict[str, object] = {
                    "skipped": True,
                    "remind_state": RemindState.SKIPPED.value,
                }
                result = session.execute(
                    update(MeetingRow).where(MeetingRow.id == meeting_id).values(**values)
                )
                return result.rowcount > 0  # type: ignore[attr-defined]
            session.execute(
                update(MeetingRow)
                .where(
                    MeetingRow.id == meeting_id,
                    MeetingRow.remind_state == RemindState.SKIPPED.value,
                )
                .values(remind_state=RemindState.PENDING.value)
            )
            result = session.execute(
                update(MeetingRow).where(MeetingRow.id == meeting_id).values(skipped=False)
            )
            return result.rowcount > 0  # type: ignore[attr-defined]

    def claim_reminder(self, meeting_id: str, start: datetime, now: datetime) -> bool:
        """Takes the one reminder a meeting gets for this start; False if taken or skipped.

        One conditional UPDATE, so two callers cannot both win. `start` must still be the
        meeting's start, so a claim made before a move cannot spend the new time's reminder.
        """
        at = _text(start)
        _text(now)  # refuses a naive clock
        return self._set(
            meeting_id,
            MeetingRow.start_utc == at,
            MeetingRow.skipped.is_(False),
            MeetingRow.remind_state.in_([RemindState.PENDING.value, RemindState.SNOOZED.value]),
            or_(
                MeetingRow.reminded_for_start_utc.is_(None),
                MeetingRow.reminded_for_start_utc != at,
            ),
            remind_state=RemindState.SHOWN.value,
            reminded_for_start_utc=at,
            snooze_until=None,
        )

    def snooze(self, meeting_id: str, until: datetime) -> bool:
        """Snoozes the meeting's reminder until `until`. False, and nothing changes, if the
        meeting is gone or skipped (a stale Snooze click after a Skip must not undo the skip).

        The reminder that was shown is given back, so the one after the snooze can be claimed.
        """
        return self._set(
            meeting_id,
            MeetingRow.skipped.is_(False),
            remind_state=RemindState.SNOOZED.value,
            snooze_until=_text(until),
            reminded_for_start_utc=None,
        )

    def add_rule(self, scope: RuleScope, key: str, action: RuleAction, now: datetime) -> RuleRecord:
        """Makes the rule for this scope and key, replacing the one there was (it gets a new id).

        Only an explicit call makes a rule. An organiser's address is matched ignoring case.
        """
        stamp = _text(now)  # before the session: refuse early
        key = _rule_key(scope, key)
        with self._db.session() as session:
            session.execute(delete(RuleRow).where(RuleRow.scope == scope.value, RuleRow.key == key))
            row = RuleRow(
                id=uuid4().hex,
                scope=scope.value,
                key=key,
                action=action.value,
                created_at=stamp,
            )
            session.add(row)
            session.flush()
            return RuleRecord.model_validate(row, from_attributes=True)

    def list_rules(self) -> list[RuleRecord]:
        """All rules, oldest first."""
        with self._db.session() as session:
            rows = session.scalars(select(RuleRow).order_by(RuleRow.created_at, RuleRow.id))
            return [RuleRecord.model_validate(row, from_attributes=True) for row in rows]

    def delete_rule(self, rule_id: str) -> RuleRecord | None:
        """Deletes the rule and returns it; None if there was none."""
        with self._db.session() as session:
            row = session.get(RuleRow, rule_id)
            if row is None:
                return None
            record = RuleRecord.model_validate(row, from_attributes=True)
            session.delete(row)
            return record

    def meetings_matching(self, scope: RuleScope, key: str, start_from: datetime) -> list[str]:
        """Ids of the meetings starting at or after `start_from` that this rule would apply to:
        those with this series key, or this organiser address (ignoring case). Each meeting once,
        however many accounts it came from, ordered by start.
        """
        low = _text(start_from)
        wanted = key.strip().lower()
        if scope is RuleScope.SERIES:
            if not key:
                return []
            match = MeetingRow.series_key == key
        else:
            if not wanted:
                return []
            match = MeetingRow.organiser_address != ""
        with self._db.session() as session:
            found = session.execute(
                select(MeetingRow.id, MeetingRow.organiser_address)
                .where(MeetingRow.start_utc >= low, match)
                .order_by(MeetingRow.start_utc, MeetingRow.dedupe_key, MeetingRow.id)
            ).all()
        if scope is RuleScope.SERIES:
            return [row.id for row in found]
        return [row.id for row in found if row.organiser_address.strip().lower() == wanted]

    def series_titles(self) -> dict[str, str]:
        """The title of the latest-starting meeting (ties: the larger id) of each series that has a
        series rule, keyed by the series key. A series with no meeting stored is left out. One
        query, however many rules and meetings. Titles are the user's data: never log them."""
        latest = (
            func.row_number()
            .over(
                partition_by=MeetingRow.series_key,
                order_by=(MeetingRow.start_utc.desc(), MeetingRow.id.desc()),
            )
            .label("latest")
        )
        ranked = (
            select(
                MeetingRow.series_key.label("series_key"), MeetingRow.title.label("title"), latest
            )
            .where(
                MeetingRow.series_key.in_(
                    select(RuleRow.key).where(RuleRow.scope == RuleScope.SERIES.value)
                )
            )
            .subquery()
        )
        with self._db.session() as session:
            found = session.execute(
                select(ranked.c.series_key, ranked.c.title).where(ranked.c.latest == 1)
            ).all()
        return {row.series_key: row.title for row in found}
