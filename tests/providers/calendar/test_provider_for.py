"""`provider_for`: how the app builds a vendor's provider from its declaration alone.

A vendor module names its declaration's id in its class statement
(`class X(CalendarProvider, vendor="x")`); callers never import a vendor module.
"""

from datetime import UTC, datetime

import httpx2
import pytest

from scribe.core.account_locks import AccountLocks
from scribe.core.registry import ProviderKind, UnknownVendor
from scribe.providers import BUILTIN_VENDORS
from scribe.providers.calendar.base import CalendarProvider, provider_for
from tests.fakes.calendar_vendor import (
    FakeAccountSecrets,
    FakeCalendarProvider,
    fake_calendar_declaration,
)

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


def _build(vendor_id: str, locks: AccountLocks | None = None) -> CalendarProvider:
    declaration = fake_calendar_declaration(id=vendor_id)
    return provider_for(
        declaration,
        httpx2.Client(transport=httpx2.MockTransport(lambda r: httpx2.Response(404))),
        FakeAccountSecrets(),
        lambda: NOW,
        account_locks=locks or AccountLocks(),
    )


def test_every_builtin_calendar_vendor_has_a_provider() -> None:
    calendars = [v for v in BUILTIN_VENDORS if v.kind is ProviderKind.CALENDAR]
    assert {v.id for v in calendars} == {"microsoft", "google"}
    for vendor in calendars:
        provider = provider_for(
            vendor,
            httpx2.Client(transport=httpx2.MockTransport(lambda r: httpx2.Response(404))),
            FakeAccountSecrets(),
            lambda: NOW,
        )
        assert isinstance(provider, CalendarProvider)
        assert provider.scopes == (vendor.sign_in.scopes if vendor.sign_in else ())


def test_microsoft_and_google_declare_a_builtin_registration() -> None:
    declared = {v.id: v.sign_in.builtin for v in BUILTIN_VENDORS if v.sign_in is not None}
    assert declared == {"microsoft": True, "google": True}


def test_the_fake_vendor_is_built_by_its_declaration_id() -> None:
    assert type(_build("fake-calendar")) is FakeCalendarProvider


def test_the_account_locks_given_are_the_ones_the_provider_takes() -> None:
    locks = AccountLocks()
    provider = _build("fake-calendar", locks)
    assert provider.account_locks is locks


def test_a_vendor_with_no_provider_class_is_unknown() -> None:
    with pytest.raises(UnknownVendor):
        _build("no-such-vendor")


def test_a_second_class_for_one_vendor_id_is_refused() -> None:
    with pytest.raises(TypeError, match="fake-calendar"):

        class _Again(FakeCalendarProvider, vendor="fake-calendar"):  # pyright: ignore[reportUnusedClass]
            pass


def test_subclasses_without_a_vendor_are_not_registered() -> None:
    class _Variant(FakeCalendarProvider):
        pass

    assert type(_build("fake-calendar")) is FakeCalendarProvider
    assert _Variant.__name__ == "_Variant"
