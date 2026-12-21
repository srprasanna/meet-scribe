"""Reminder rules per meeting series and per organiser (design D8).

A rule says `always` or `never` remind, or `auto_record`. Auto-record only marks a meeting for
recording (nothing records in this version), and `RuleService.create` is the one place that makes
a rule, called only for the user's explicit request: never from a reminder choice, a default, an
import or a suggestion. A rule's marks are `marked_by == "rule"`; a mark the user set is never
overwritten by a rule and never cleared by one, and a mark the user cleared is not set again
(`MarkedBy.CLEARED`) until the meeting moves or the user marks it again.

Logs hold rule and meeting ids and counts: never a key (a series key or an organiser's address)
and never a title.
"""

import logging
import threading
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime
from typing import Protocol

from scribe.core.calendar_types import (
    MarkedBy,
    MeetingRecord,
    RuleAction,
    RuleRecord,
    RuleScope,
)
from scribe.core.meetings import MeetingNotFound, effective_action
from scribe.core.ports import ChangeArea, ChangeNotifier
from scribe.core.text_checks import has_hidden_characters

__all__ = [
    "MAX_KEY",
    "InvalidRule",
    "MeetingReader",
    "NoRuleKey",
    "RuleNotFound",
    "RuleService",
    "RuleStore",
]

_log = logging.getLogger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

MAX_KEY = 512
"""The longest key (a series key or an organiser's address) a rule takes, in characters."""
NO_KEY = "This meeting has no series or organiser address to make a rule from."
_BAD_KEY = "A rule's key must be 1 to 512 characters, with no control or invisible characters."


class InvalidRule(ValueError):
    """The rule's key is empty, too long, or holds a control, bidi or other invisible character.
    The message is fixed: it never repeats the key."""


class NoRuleKey(ValueError):
    """The meeting has nothing to make the rule from: no series key (series scope) or no
    organiser address (organiser scope). The message is fixed: it names neither the meeting, its
    title nor an address."""


class RuleNotFound(LookupError):
    """There is no rule with this id."""


class RuleStore(Protocol):
    """What the rule service uses of the calendar store."""

    def list_rules(self) -> list[RuleRecord]: ...

    def add_rule(
        self, scope: RuleScope, key: str, action: RuleAction, now: datetime
    ) -> RuleRecord: ...

    def delete_rule(self, rule_id: str) -> RuleRecord | None: ...

    def meetings_matching(self, scope: RuleScope, key: str, start_from: datetime) -> list[str]: ...

    def series_titles(self) -> dict[str, str]: ...

    def mark_by_rule(self, meeting_id: str) -> bool: ...

    def clear_rule_mark(self, meeting_id: str) -> bool: ...


class MeetingReader(Protocol):
    """What the rule service uses of `MeetingService`."""

    def get(self, meeting_id: str) -> MeetingRecord | None: ...


class RuleService:
    """Lists, creates and deletes rules, and applies auto-record as marks."""

    def __init__(
        self,
        store: RuleStore,
        meetings: MeetingReader,
        notifier: ChangeNotifier,
        clock: Callable[[], datetime],
    ) -> None:
        self._store = store
        self._meetings = meetings
        self._notifier = notifier
        self._clock = clock
        # One lock for create, delete and apply_auto_record: a sync that read the rules before
        # a rule was deleted must not mark afterwards (the mark would outlive its rule).
        self._lock = threading.Lock()

    def list(self) -> list[RuleRecord]:
        return self._store.list_rules()

    def create(self, scope: RuleScope, key: str, action: RuleAction) -> RuleRecord:
        """Makes the rule (replacing the one for this scope and key). The only way a rule is
        made. An `auto_record` rule marks the upcoming meetings it matches; replacing one with
        another action clears the marks it set. Raises `InvalidRule` (nothing changes) for a key
        that is blank, over 512 characters or holds a control, bidi or other invisible
        character."""
        if not key.strip() or len(key) > MAX_KEY or has_hidden_characters(key):
            raise InvalidRule(_BAD_KEY)
        with self._lock:
            rule = self._store.add_rule(scope, key, action, self._clock())
            marked = self._reconcile(scope, rule.key)
        _log.debug("Rule %s created (%s, %s), %d meetings changed.", rule.id, scope, action, marked)
        self._tell("rules")
        self._tell("agenda")
        return rule

    def create_for_meeting(
        self, meeting_id: str, scope: RuleScope, action: RuleAction
    ) -> RuleRecord:
        """Makes the rule for the meeting's series (its series key) or its organiser (its address,
        trimmed; the store lower-cases it), exactly as `create` does: the same checks, lock, marks
        and announcement, and the rule for this scope and key it replaces. A skipped meeting or
        one that has ended is fine. Raises `MeetingNotFound`, or `NoRuleKey` (nothing changes) for
        a meeting without a series key or without an organiser address. The key never leaves the
        core."""
        meeting = self._meetings.get(meeting_id)
        if meeting is None:
            raise MeetingNotFound(meeting_id)
        key = meeting.series_key if scope is RuleScope.SERIES else meeting.organiser_address.strip()
        if key is None or not key.strip():
            raise NoRuleKey(NO_KEY)
        return self.create(scope, key, action)

    def labels(self, rules: Sequence[RuleRecord]) -> dict[str, str | None]:
        """A readable name for each of the rules, by rule id: an organiser rule's address; a
        series rule's the title of its latest meeting still stored, else None. One query, however
        many rules. Titles are the user's data: callers bound them and show them as text, and
        nothing logs them. Never stored with the rule."""
        has_series = any(rule.scope is RuleScope.SERIES for rule in rules)
        titles = self._store.series_titles() if has_series else {}
        return {
            rule.id: rule.key if rule.scope is RuleScope.ORGANISER else titles.get(rule.key)
            for rule in rules
        }

    def delete(self, rule_id: str) -> None:
        """Deletes the rule and clears the marks it set; a mark the user set stays."""
        with self._lock:
            rule = self._store.delete_rule(rule_id)
            if rule is None:
                raise RuleNotFound(rule_id)
            changed = self._reconcile(rule.scope, rule.key)
        _log.debug("Rule %s deleted, %d meetings changed.", rule_id, changed)
        self._tell("rules")
        self._tell("agenda")

    def effective(self, meeting: MeetingRecord) -> RuleAction | None:
        """The rule that applies to the meeting: its series' before its organiser's."""
        return effective_action(meeting, self._store.list_rules())

    def apply_auto_record(self, meeting_ids: Collection[str]) -> None:
        """Marks those of the meetings (just merged by a sync) that an auto-record rule covers
        and that have not ended. A mark already there is left alone. Tells no one: the sync
        announces the agenda change."""
        with self._lock:
            rules = self._store.list_rules()
            if not any(rule.action is RuleAction.AUTO_RECORD for rule in rules):
                return
            now = self._clock()
            marked = 0
            for meeting_id in meeting_ids:
                meeting = self._meetings.get(meeting_id)
                if (
                    meeting is not None
                    and meeting.end_utc > now
                    and effective_action(meeting, rules) is RuleAction.AUTO_RECORD
                    and self._store.mark_by_rule(meeting_id)
                ):
                    marked += 1
        if marked:
            _log.debug("Auto-record marked %d meetings.", marked)

    def _reconcile(self, scope: RuleScope, key: str) -> int:
        """After a rule changed: the meetings it matches take the marks the rules now in force
        give them. Rule marks are cleared where no auto-record rule applies any more, and set on
        unmarked meetings that have not ended where one does."""
        rules = self._store.list_rules()
        now = self._clock()
        changed = 0
        for meeting_id in self._store.meetings_matching(scope, key, _EPOCH):
            meeting = self._meetings.get(meeting_id)
            if meeting is None:
                continue
            if effective_action(meeting, rules) is RuleAction.AUTO_RECORD:
                if meeting.end_utc > now and self._store.mark_by_rule(meeting_id):
                    changed += 1
            elif (
                meeting.marked_for_recording
                and meeting.marked_by is MarkedBy.RULE
                and self._store.clear_rule_mark(meeting_id)
            ):
                changed += 1
        return changed

    def _tell(self, area: ChangeArea) -> None:
        """Tell the UI what changed. Never raises: what changed stays changed."""
        try:
            self._notifier.notify(area)
        except Exception as error:
            _log.warning("A rule change was not announced: %s.", type(error).__name__)
