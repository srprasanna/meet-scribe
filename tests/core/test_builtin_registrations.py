"""The built-in app registrations: where they come from and that they are not shown."""

import logging
import sys
from types import ModuleType

import pytest

from scribe.core.builtin_registrations import (
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET,
    GOOGLE_VERIFIED,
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


@pytest.mark.parametrize("flag", [None, "", "0", "true"])
def test_google_warns_until_verified(flag: str | None) -> None:
    env = dict(FAKE_BUILTIN_ENV)
    if flag is not None:
        env[GOOGLE_VERIFIED] = flag

    assert fake_builtins(env).warns_unverified("google") is True


@pytest.mark.parametrize("flag", ["1", " 1\n"])
def test_a_verified_google_registration_does_not_warn(flag: str) -> None:
    held = fake_builtins({**FAKE_BUILTIN_ENV, GOOGLE_VERIFIED: flag})

    assert held.warns_unverified("google") is False


@pytest.mark.parametrize("vendor_id", ["microsoft", "nobody"])
def test_only_google_ever_warns(vendor_id: str) -> None:
    assert fake_builtins().warns_unverified(vendor_id) is False


def test_google_without_a_builtin_registration_does_not_warn() -> None:
    assert fake_builtins({}).warns_unverified("google") is False


@pytest.mark.parametrize(("flag", "warns"), [("1", False), ("", True)])
def test_the_verified_flag_is_read_from_the_generated_module(
    monkeypatch: pytest.MonkeyPatch, flag: str, warns: bool
) -> None:
    module = ModuleType(VALUES_MODULE)
    setattr(module, GOOGLE_CLIENT_ID, FAKE_GOOGLE_CLIENT_ID)
    setattr(module, GOOGLE_CLIENT_SECRET, FAKE_GOOGLE_SECRET)
    setattr(module, GOOGLE_VERIFIED, flag)
    monkeypatch.setitem(sys.modules, VALUES_MODULE, module)
    # The environment says the opposite, so only the module can give the answer.
    env = {**FAKE_BUILTIN_ENV, GOOGLE_VERIFIED: "" if flag == "1" else "1"}

    held = BuiltinRegistrations.load(env, Redactor())

    assert held.warns_unverified("google") is warns


def test_load_falls_back_to_the_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, VALUES_MODULE, None)  # not a build with values
    for name, value in FAKE_BUILTIN_ENV.items():
        monkeypatch.setenv(name, value)

    builtins = BuiltinRegistrations.load(redactor=Redactor())

    google = builtins.for_vendor("google")
    assert google is not None and google.values["client_id"] == FAKE_GOOGLE_CLIENT_ID
    microsoft = builtins.for_vendor("microsoft")
    assert microsoft is not None and microsoft.values["client_id"] == FAKE_MS_CLIENT_ID
