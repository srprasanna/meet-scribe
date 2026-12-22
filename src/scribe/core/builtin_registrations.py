"""Meet Scribe's own app registrations (design D1).

Their values come from the build or, from source, the environment. They are asked for only
when used and are never stored or shown.
"""

import importlib
import os
from collections.abc import Mapping

from scribe.core.registry import Registration
from scribe.logs.redact import REDACTOR, Redactor

MS_CLIENT_ID = "MEET_SCRIBE_MS_CLIENT_ID"
GOOGLE_CLIENT_ID = "MEET_SCRIBE_GOOGLE_CLIENT_ID"
GOOGLE_CLIENT_SECRET = "MEET_SCRIBE_GOOGLE_CLIENT_SECRET"
GOOGLE_VERIFIED = "MEET_SCRIBE_GOOGLE_VERIFIED"
ENV_NAMES: tuple[str, ...] = (MS_CLIENT_ID, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_VERIFIED)
# Written by the build script (never committed); it assigns those names as module attributes.
VALUES_MODULE = "scribe._builtin_values"


class BuiltinRegistrations:
    """The built-in registration of each vendor that has all its values."""

    def __init__(
        self, values: Mapping[str, str] | None = None, redactor: Redactor = REDACTOR
    ) -> None:
        given = values or {}
        ms_id, google_id, google_secret = (
            given.get(name, "").strip()
            for name in (MS_CLIENT_ID, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET)
        )
        if google_secret:
            redactor.add_secret(google_secret)
        self._google_verified = given.get(GOOGLE_VERIFIED, "").strip() == "1"
        self._registrations: dict[str, Registration] = {}
        if ms_id:
            self._registrations["microsoft"] = Registration(
                {"client_id": ms_id, "authority": "common"}
            )
        if google_id and google_secret:
            self._registrations["google"] = Registration(
                {"client_id": google_id, "client_secret": google_secret}
            )

    @classmethod
    def load(
        cls, env: Mapping[str, str] | None = None, redactor: Redactor = REDACTOR
    ) -> BuiltinRegistrations:
        """The build's values if this is a build that has them, else those of `env`."""
        try:
            module = importlib.import_module(VALUES_MODULE)
        except ImportError:
            return cls(os.environ if env is None else env, redactor)
        return cls({name: getattr(module, name, "") for name in ENV_NAMES}, redactor)

    def __repr__(self) -> str:
        return f"BuiltinRegistrations(vendors={sorted(self._registrations)})"

    def for_vendor(self, vendor_id: str) -> Registration | None:
        return self._registrations.get(vendor_id)

    def warns_unverified(self, vendor_id: str) -> bool:
        """Whether signing in built-in may show Google's unverified-app warning."""
        return (
            vendor_id == "google" and "google" in self._registrations and not self._google_verified
        )
