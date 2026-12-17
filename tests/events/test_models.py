import pytest
from pydantic import ValidationError

from scribe.events.models import (
    EventEnvelope,
    JobChanged,
    NoticesChanged,
    SettingsChanged,
    UpdateChanged,
)
from scribe.jobs.records import JobStatus


def test_event_json_has_no_free_text_fields() -> None:
    allowed = {int: "int", str: "str"}
    for model in (JobChanged, SettingsChanged, UpdateChanged, NoticesChanged):
        for name, field in model.model_fields.items():
            ann = field.annotation
            ok = ann is int or (isinstance(ann, type) and issubclass(ann, JobStatus))
            ok = ok or getattr(ann, "__origin__", None) is not None  # Literal
            ok = ok or (name == "kind" and ann is str)  # fixed job kind identifier
            assert ok, f"{model.__name__}.{name}: {ann} (allowed {allowed})"
    job = JobChanged(job_id=1, kind="updates.check", status=JobStatus.FAILED)
    assert set(job.model_dump(mode="json")) == {"type", "job_id", "kind", "status"}


def test_envelope_round_trips_by_type() -> None:
    env = EventEnvelope.model_validate({"type": "settings.changed", "area": "updates"})
    assert env.root == SettingsChanged(area="updates")


def test_unknown_type_fails_validation_for_envelope() -> None:
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate({"type": "nope.changed"})
