"""Built-in app registrations with made-up values."""

from collections.abc import Mapping
from types import MappingProxyType

from scribe.core.builtin_registrations import (
    GOOGLE_CLIENT_ID,
    GOOGLE_CLIENT_SECRET,
    MS_CLIENT_ID,
    BuiltinRegistrations,
)
from scribe.logs.redact import Redactor

FAKE_MS_CLIENT_ID = "11111111-2222-3333-4444-555555555555"
FAKE_GOOGLE_CLIENT_ID = "fake-builtin.apps.example.invalid"
FAKE_GOOGLE_SECRET = "fake-builtin-secret-value"
FAKE_BUILTIN_ENV: Mapping[str, str] = MappingProxyType(
    {
        MS_CLIENT_ID: FAKE_MS_CLIENT_ID,
        GOOGLE_CLIENT_ID: FAKE_GOOGLE_CLIENT_ID,
        GOOGLE_CLIENT_SECRET: FAKE_GOOGLE_SECRET,
    }
)


def fake_builtins(
    env: Mapping[str, str] = FAKE_BUILTIN_ENV, redactor: Redactor | None = None
) -> BuiltinRegistrations:
    """A holder of `env`'s values, with `redactor` or one of its own."""
    return BuiltinRegistrations(env, redactor or Redactor())
