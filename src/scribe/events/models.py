"""Event payloads sent from the core to the UI.

Events hold ids and enums only: no secrets, tokens, transcript text, file
paths or error text. They say what changed and nothing more.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, RootModel

from scribe.jobs.records import JobStatus


class JobChanged(BaseModel):
    type: Literal["job.changed"] = "job.changed"
    job_id: int
    kind: str
    status: JobStatus


class SettingsChanged(BaseModel):
    type: Literal["settings.changed"] = "settings.changed"
    area: Literal["updates", "notifications", "reminders"]


class UpdateChanged(BaseModel):
    type: Literal["update.changed"] = "update.changed"


class NoticesChanged(BaseModel):
    type: Literal["notices.changed"] = "notices.changed"


class CalendarAccountsChanged(BaseModel):
    """A calendar account was connected, changed state, was removed, or its calendars changed."""

    type: Literal["calendar.accounts.changed"] = "calendar.accounts.changed"


class CalendarAgendaChanged(BaseModel):
    """The agenda changed: a sync, or a meeting's mark or skip."""

    type: Literal["calendar.agenda.changed"] = "calendar.agenda.changed"


class CalendarRulesChanged(BaseModel):
    """A recording rule was added, removed or applied."""

    type: Literal["calendar.rules.changed"] = "calendar.rules.changed"


CoreEvent = Annotated[
    JobChanged
    | SettingsChanged
    | UpdateChanged
    | NoticesChanged
    | CalendarAccountsChanged
    | CalendarAgendaChanged
    | CalendarRulesChanged,
    Field(discriminator="type"),
]


class EventEnvelope(RootModel[CoreEvent]):
    """Validates any event by its `type`; unknown types fail validation."""
