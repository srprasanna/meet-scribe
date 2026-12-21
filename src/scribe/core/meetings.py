"""The agenda and the user's choices on a meeting: marked for recording, skipped.

"Marked for recording" is data only in this version: nothing here starts a recording, captures
audio or shows an indicator. Titles, organisers and join URLs are the user's data and are never
logged; logs hold meeting ids and counts at most.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from scribe.core.calendar_types import (
    AccountRecord,
    MarkedBy,
    MeetingRecord,
    RuleAction,
    RuleRecord,
    RuleScope,
)
from scribe.core.ports import ChangeArea, ChangeNotifier

__all__ = [
    "AgendaItem",
    "MeetingNotFound",
    "MeetingService",
    "MeetingStore",
    "NoJoinUrl",
    "effective_action",
]

_log = logging.getLogger(__name__)


class MeetingNotFound(LookupError):
    """The meeting is gone (a sync removed it, or the id is wrong)."""


class NoJoinUrl(LookupError):
    """The meeting has no join URL."""


class MeetingStore(Protocol):
    """What the meeting service uses of the calendar store."""

    def get_meeting(self, meeting_id: str) -> MeetingRecord | None: ...

    def list_meetings(self, start: datetime, end: datetime) -> list[MeetingRecord]: ...

    def get_account(self, account_id: str) -> AccountRecord | None: ...

    def list_rules(self) -> list[RuleRecord]: ...

    def set_mark(self, meeting_id: str, marked: bool, by: MarkedBy | None) -> bool: ...

    def set_skipped(self, meeting_id: str, skipped: bool) -> bool: ...


@dataclass(frozen=True)
class AgendaItem:
    """A meeting for the agenda: the rule that applies to it (series beats organiser; None: no
    rule, so it is reminded) and the addresses of the accounts it came through."""

    meeting: MeetingRecord = field(repr=False)
    rule: RuleAction | None
    account_addresses: tuple[str, ...] = field(repr=False)


def effective_action(meeting: MeetingRecord, rules: Sequence[RuleRecord]) -> RuleAction | None:
    """The action of the rule that applies to the meeting: its series' rule if there is one, else
    its organiser's (address compared ignoring case), else None. Rules hold at most one per
    scope and key, so a rule matches a series once however many accounts supply it."""
    series = meeting.series_key
    if series:
        for rule in rules:
            if rule.scope is RuleScope.SERIES and rule.key == series:
                return rule.action
    organiser = meeting.organiser_address.strip().lower()
    if organiser:
        for rule in rules:
            if rule.scope is RuleScope.ORGANISER and rule.key.strip().lower() == organiser:
                return rule.action
    return None


class MeetingService:
    """Reads the agenda and sets the user's marks and skips."""

    def __init__(
        self, store: MeetingStore, notifier: ChangeNotifier, clock: Callable[[], datetime]
    ) -> None:
        self._store = store
        self._notifier = notifier
        self._clock = clock

    def get(self, meeting_id: str) -> MeetingRecord | None:
        return self._store.get_meeting(meeting_id)

    def agenda(self, start: datetime, end: datetime) -> list[AgendaItem]:
        """The meetings overlapping [start, end) ordered by start, then id, each with its rule and
        accounts."""
        meetings = sorted(self._store.list_meetings(start, end), key=lambda m: (m.start_utc, m.id))
        rules = self._store.list_rules()
        addresses: dict[str, str] = {}
        items: list[AgendaItem] = []
        for meeting in meetings:
            found: set[str] = set()
            for source in meeting.sources:
                if source.account_id not in addresses:
                    account = self._store.get_account(source.account_id)
                    addresses[source.account_id] = account.address if account else ""
                if addresses[source.account_id]:
                    found.add(addresses[source.account_id])
            items.append(
                AgendaItem(meeting, effective_action(meeting, rules), tuple(sorted(found)))
            )
        return items

    def join_url(self, meeting_id: str) -> str:
        """The meeting's join URL as it is now. Raises `MeetingNotFound`, or `NoJoinUrl` for a
        meeting without one. The caller opens it and never shows or logs it."""
        meeting = self._store.get_meeting(meeting_id)
        if meeting is None:
            raise MeetingNotFound(meeting_id)
        if not meeting.join_url:
            raise NoJoinUrl(meeting_id)
        return meeting.join_url

    def mark(self, meeting_id: str, marked: bool) -> None:
        """The user marks the meeting for recording, or clears the mark. Nothing is recorded.

        Clearing clears a mark: for a meeting that is not marked it changes nothing (no clear is
        recorded, so a rule made later may still mark it) and tells no one."""
        if not marked:
            meeting = self._store.get_meeting(meeting_id)
            if meeting is None:
                raise MeetingNotFound(meeting_id)
            if not meeting.marked_for_recording:
                return
        by = MarkedBy.USER if marked else None
        if not self._store.set_mark(meeting_id, marked, by):
            raise MeetingNotFound(meeting_id)
        _log.debug("Meeting %s marked=%s by the user.", meeting_id, marked)
        self._tell("agenda")

    def skip(self, meeting_id: str, skipped: bool) -> None:
        """The user skips the meeting's reminder, or undoes the skip."""
        if not self._store.set_skipped(meeting_id, skipped):
            raise MeetingNotFound(meeting_id)
        _log.debug("Meeting %s skipped=%s by the user.", meeting_id, skipped)
        self._tell("agenda")

    def _tell(self, area: ChangeArea) -> None:
        """Tell the UI what changed. Never raises: what changed stays changed."""
        try:
            self._notifier.notify(area)
        except Exception as error:
            _log.warning("A meeting change was not announced: %s.", type(error).__name__)
