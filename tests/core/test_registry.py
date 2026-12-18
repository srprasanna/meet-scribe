import logging
from typing import Any

import pytest

from scribe.core.registry import CredentialField, ProviderKind, ProviderRegistry
from scribe.providers import BUILTIN_VENDORS
from tests.fakes.vendor import fake_vendor

_VALID = fake_vendor(id="good-llm")


def _field(**changes: Any) -> CredentialField:
    values: dict[str, Any] = {"id": "api_key", "label": "API key"} | changes
    return CredentialField(**values)


def _ids(registry: ProviderRegistry, kind: ProviderKind = ProviderKind.LLM) -> list[str]:
    return [vendor.id for vendor in registry.vendors(kind)]


def test_a_vendor_is_listed_under_its_kind_with_what_it_declares() -> None:
    vendor = fake_vendor()
    registry = ProviderRegistry([vendor])

    assert registry.vendors(ProviderKind.LLM) == [vendor]
    assert registry.get("fake-llm") is vendor


def test_a_kind_with_no_vendors_is_empty() -> None:
    assert ProviderRegistry([fake_vendor()]).vendors(ProviderKind.TRANSCRIPTION) == []


def test_an_unknown_vendor_is_none() -> None:
    assert ProviderRegistry([]).get("fake-llm") is None


def test_only_the_calendar_vendors_are_built_in_yet() -> None:
    assert [v.id for v in BUILTIN_VENDORS] == ["microsoft", "google"]


def test_changing_a_returned_list_does_not_change_the_registry() -> None:
    registry = ProviderRegistry([_VALID])

    registry.vendors(ProviderKind.LLM).clear()

    assert _ids(registry) == ["good-llm"]


def test_field_ids_may_use_digits_underscores_and_hyphens() -> None:
    vendor = fake_vendor(fields=(_field(id="api_key-2"),))

    assert _ids(ProviderRegistry([vendor])) == ["fake-llm"]


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"id": ""}, id="empty-id"),
        pytest.param({"id": "Bad"}, id="upper-case-id"),
        pytest.param({"id": "bad_id"}, id="underscore-in-id"),
        pytest.param({"id": "bad/id"}, id="slash-in-id"),
        pytest.param({"id": "bad\n"}, id="newline-after-id"),
        pytest.param({"id": None}, id="id-not-text"),
        pytest.param({"name": ""}, id="empty-name"),
        pytest.param({"name": "  "}, id="blank-name"),
        pytest.param({"name": 3}, id="name-not-text"),
        pytest.param({"kind": "llm"}, id="kind-not-a-kind"),
        pytest.param({"capabilities": "summaries"}, id="capabilities-not-a-tuple"),
        pytest.param({"capabilities": None}, id="no-capabilities-value"),
        pytest.param({"capabilities": (1,)}, id="capability-not-text"),
        pytest.param({"fields": ()}, id="no-fields"),
        pytest.param({"fields": None}, id="no-fields-value"),
        pytest.param({"fields": [_field()]}, id="fields-not-a-tuple"),
        pytest.param({"fields": ("api_key",)}, id="field-not-a-field"),
        pytest.param({"fields": (_field(), _field())}, id="duplicate-field-ids"),
        pytest.param({"fields": (_field(id=""),)}, id="empty-field-id"),
        pytest.param({"fields": (_field(id="API_KEY"),)}, id="upper-case-field-id"),
        pytest.param({"fields": (_field(id="api/key"),)}, id="slash-in-field-id"),
        pytest.param({"fields": (_field(id="api.key"),)}, id="dot-in-field-id"),
        pytest.param({"fields": (_field(id="api key"),)}, id="space-in-field-id"),
        pytest.param({"fields": (_field(id=["api_key"]),)}, id="field-id-not-text"),
        pytest.param({"fields": (_field(label=""),)}, id="empty-field-label"),
        pytest.param({"fields": (_field(label=None),)}, id="field-label-not-text"),
        pytest.param({"fields": (_field(secret="no"),)}, id="secret-not-a-flag"),
        pytest.param({"fields": (_field(required=None),)}, id="required-not-a-flag"),
        pytest.param({"tester": None}, id="no-tester"),
        pytest.param({"tester": object()}, id="tester-without-test"),
    ],
)
def test_an_invalid_declaration_is_skipped_and_named(
    changes: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    broken = fake_vendor(**({"id": "broken-llm"} | changes))

    with caplog.at_level(logging.WARNING):
        registry = ProviderRegistry([broken, _VALID])

    assert _ids(registry) == ["good-llm"]
    [record] = caplog.records
    assert record.levelno == logging.WARNING
    # Named by its id, or by its name when the id is not text.
    named = broken.id if isinstance(broken.id, str) else broken.name
    assert repr(named) in record.getMessage()


def test_a_tester_class_in_place_of_an_instance_is_skipped() -> None:
    broken = fake_vendor(id="broken-llm", tester=type(_VALID.tester))

    assert _ids(ProviderRegistry([broken, _VALID])) == ["good-llm"]


class _RaisingTester:
    @property
    def test(self) -> None:
        raise RuntimeError("hunter2hunter2")


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(None, id="none"),
        pytest.param("fake-llm", id="text"),
        pytest.param(object.__new__(type(_VALID)), id="attributes-missing"),
        pytest.param(fake_vendor(tester=_RaisingTester()), id="reading-it-raises"),
    ],
)
def test_something_that_cannot_be_read_as_a_declaration_is_skipped(
    broken: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        registry = ProviderRegistry([broken, _VALID])

    assert _ids(registry) == ["good-llm"]
    assert len(caplog.records) == 1
    assert "hunter2hunter2" not in caplog.text


def test_a_duplicate_vendor_id_keeps_only_the_first(caplog: pytest.LogCaptureFixture) -> None:
    first = fake_vendor()
    second = fake_vendor(name="Another", kind=ProviderKind.TRANSCRIPTION)

    with caplog.at_level(logging.WARNING):
        registry = ProviderRegistry([first, second, _VALID])

    assert _ids(registry) == ["fake-llm", "good-llm"]
    assert registry.vendors(ProviderKind.TRANSCRIPTION) == []
    assert registry.get("fake-llm") is first
    assert "'fake-llm'" in caplog.text


def test_an_invalid_declaration_does_not_take_its_id() -> None:
    valid = fake_vendor()

    registry = ProviderRegistry([fake_vendor(name=""), valid])

    assert registry.get("fake-llm") is valid
