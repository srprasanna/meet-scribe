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
    area: Literal["updates", "notifications"]


class UpdateChanged(BaseModel):
    type: Literal["update.changed"] = "update.changed"


class NoticesChanged(BaseModel):
    type: Literal["notices.changed"] = "notices.changed"


CoreEvent = Annotated[
    JobChanged | SettingsChanged | UpdateChanged | NoticesChanged,
    Field(discriminator="type"),
]


class EventEnvelope(RootModel[CoreEvent]):
    """Validates any event by its `type`; unknown types fail validation."""
