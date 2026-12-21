"""The built-in app registrations: where they come from and that they are not shown."""

import logging
import sys
from types import ModuleType

import pytest

from scribe.core.builtin_registrations import (
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET,
    MS_CLIENT_ID,
    VALUES_MODULE,
    BuiltinRegistrations,
)
from scribe.logs.redact import Redactor
from tests.fakes.builtins import (
    FAKE_BUILTIN_ENV,
    FAKE_GOOGLE_CLIENT_ID,
    FAKE_GOOGLE_SECRET,
    FAKE_MS_CLIENT_ID,
    fake_builtins,
)

FAKE_VALUES = (FAKE_MS_CLIENT_ID, FAKE_GOOGLE_CLIENT_ID, FAKE_GOOGLE_SECRET)


def values_of(held: BuiltinRegistrations, vendor_id: str) -> dict[str, str] | None:
    registration = held.for_vendor(vendor_id)
    return None if registration is None else dict(registration.values)


def test_both_vendors_from_the_environment() -> None:
    held = BuiltinRegistrations.load(FAKE_BUILTIN_ENV, Redactor())

    assert values_of(held, "microsoft") == {
        "client_id": FAKE_MS_CLIENT_ID,
        "authority": "common",
    }
    assert values_of(held, "google") == {
        "client_id": FAKE_GOOGLE_CLIENT_ID,
        "client_secret": FAKE_GOOGLE_SECRET,
    }


@pytest.mark.parametrize("missing", [GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET])
@pytest.mark.parametrize("blank", [None, "", "  \n"])
def test_partial_or_blank_google_is_none(missing: str, blank: str | None) -> None:
    env = dict(FAKE_BUILTIN_ENV)
    if blank is None:
        del env[missing]
    else:
        env[missing] = blank

    held = fake_builtins(env)

    assert held.for_vendor("google") is None
    assert held.for_vendor("microsoft") is not None


@pytest.mark.parametrize("blank", ["", "  \n"])
def test_blank_microsoft_is_none(blank: str) -> None:
    held = fake_builtins({**FAKE_BUILTIN_ENV, MS_CLIENT_ID: blank})

    assert held.for_vendor("microsoft") is None
    assert held.for_vendor("google") is not None


def test_no_values_and_an_unknown_vendor_are_none() -> None:
    empty = BuiltinRegistrations.load({}, Redactor())

    assert empty.for_vendor("microsoft") is None
    assert empty.for_vendor("google") is None
    assert BuiltinRegistrations().for_vendor("microsoft") is None
    assert fake_builtins().for_vendor("nobody") is None


def test_values_are_stripped() -> None:
    held = fake_builtins({name: f"  {value}\n" for name, value in FAKE_BUILTIN_ENV.items()})

    assert values_of(held, "microsoft") == {
        "client_id": FAKE_MS_CLIENT_ID,
        "authority": "common",
    }
    assert values_of(held, "google") == {
        "client_id": FAKE_GOOGLE_CLIENT_ID,
        "client_secret": FAKE_GOOGLE_SECRET,
    }


def test_the_generated_module_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    module = ModuleType(VALUES_MODULE)
    setattr(module, MS_CLIENT_ID, "fake-id-from-the-build")
    monkeypatch.setitem(sys.modules, VALUES_MODULE, module)

    held = BuiltinRegistrations.load(FAKE_BUILTIN_ENV, Redactor())

    assert values_of(held, "microsoft") == {
        "client_id": "fake-id-from-the-build",
        "authority": "common",
    }
    assert held.for_vendor("google") is None


def test_repr_and_str_hold_no_value() -> None:
    held = fake_builtins()

    for text in (repr(held), str(held), repr(held.for_vendor("google"))):
        assert not any(value in text for value in FAKE_VALUES)


def test_the_google_secret_is_redacted_from_a_log_line() -> None:
    redactor = Redactor()
    BuiltinRegistrations.load(FAKE_BUILTIN_ENV, redactor)

    assert FAKE_GOOGLE_SECRET not in redactor.redact(f"x {FAKE_GOOGLE_SECRET} y", logging.INFO)
