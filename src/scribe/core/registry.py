"""The vendors the app offers, as each one declares itself (design D13)."""

import logging
import re
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import StrEnum
from typing import Literal, Protocol, cast

from scribe.core.ports import ConnectionTester

# Both become part of a secret's name, `provider/<vendor>/<field>`.
_VENDOR_ID = re.compile(r"[a-z0-9-]+")
_FIELD_ID = re.compile(r"[a-z0-9_-]+")

_log = logging.getLogger(__name__)


class ProviderKind(StrEnum):
    TRANSCRIPTION = "transcription"
    LLM = "llm"
    CALENDAR = "calendar"


@dataclass(frozen=True)
class CredentialField:
    id: str
    label: str
    secret: bool = True
    required: bool = True


@dataclass(frozen=True)
class Registration:
    """The values of an app registration (client id and so on), by registration field id.

    The values are left out of `repr`: one of them may be a client secret.
    """

    values: Mapping[str, str] = dataclass_field(repr=False)


@dataclass(frozen=True)
class OAuthSignIn:
    """How a vendor's accounts sign in: the scopes it asks for and the registration it needs."""

    scopes: tuple[str, ...]
    registration: tuple[CredentialField, ...]
    builtin: bool = False  # Meet Scribe can supply its own app registration for this vendor


@dataclass(frozen=True)
class VendorDeclaration:
    """Declares `fields` (one set of keys, with a tester) or `sign_in` (accounts), never both."""

    id: str
    name: str
    kind: ProviderKind
    capabilities: tuple[str, ...]
    fields: tuple[CredentialField, ...] = ()
    tester: ConnectionTester | None = None
    sign_in: OAuthSignIn | None = None
    multi_account: bool = False


class UnknownVendor(Exception):
    def __init__(self) -> None:
        super().__init__("This vendor is not available.")


class InvalidRegistration(ValueError):
    """A registration value cannot be used (a vendor checks it before anything is sent).

    The message is safe to show; it never holds the value.
    """


class MissingRegistration(Exception):
    """No complete app registration: `fields` are the required ids that are missing."""

    def __init__(self, fields: list[str]) -> None:
        super().__init__("The app registration is incomplete.")
        self.fields = fields


class BuiltinSource(Protocol):
    """Where Meet Scribe's own registrations come from (`BuiltinRegistrations`)."""

    def for_vendor(self, vendor_id: str) -> Registration | None: ...


class BuiltinRegistrationUnavailable(Exception):
    """The built-in registration was asked for and there is none. Safe to show."""

    def __init__(self, vendor_name: str) -> None:
        super().__init__(
            f"This build has no built-in registration for {vendor_name}. "
            "Use your own app registration."
        )


def registration_for(
    vendor: VendorDeclaration,
    own: Mapping[str, str],
    *,
    use_own: bool,
    builtin: BuiltinSource,
) -> tuple[Registration, Literal["own", "builtin"]]:
    """The registration the user chose: their own, which must be complete, or the built-in
    one. Never one in place of the other.
    """
    if vendor.sign_in is None:
        raise UnknownVendor
    if not use_own:
        found = builtin.for_vendor(vendor.id) if vendor.sign_in.builtin else None
        if found is None:
            raise BuiltinRegistrationUnavailable(vendor.name)
        return found, "builtin"
    declared = {field.id for field in vendor.sign_in.registration}
    missing = [
        field.id
        for field in vendor.sign_in.registration
        if field.required and not own.get(field.id, "").strip()
    ]
    if missing:
        raise MissingRegistration(missing)
    return Registration({key: value for key, value in own.items() if key in declared}), "own"


class ProviderRegistry:
    """The valid declarations. An invalid one is logged and left out, never raised."""

    def __init__(self, declarations: Iterable[VendorDeclaration]) -> None:
        self._vendors: dict[str, VendorDeclaration] = {}
        for declaration in declarations:
            try:
                problem = _problem(declaration)
            except Exception:
                # The error is not logged: it may hold anything the vendor module holds.
                problem = "it cannot be read"
            if problem is None and declaration.id in self._vendors:
                problem = "another vendor has the same id"
            if problem is None:
                self._vendors[declaration.id] = declaration
            else:
                _log.warning("Vendor %s is not offered: %s.", _label(declaration), problem)

    def vendors(self, kind: ProviderKind) -> list[VendorDeclaration]:
        return [vendor for vendor in self._vendors.values() if vendor.kind == kind]

    def get(self, vendor_id: str) -> VendorDeclaration | None:
        return self._vendors.get(vendor_id)


# Vendor modules may not match the annotations, so these checks take `object`.


def _problem(declaration: object) -> str | None:
    """What is wrong with a declaration, or None if it can be offered."""
    if not isinstance(declaration, VendorDeclaration):
        return "it is not a vendor declaration"
    if not _matches(declaration.id, _VENDOR_ID):
        return "its id is not valid"
    if not _is_text(declaration.name):
        return "it has no name"
    if not _is_kind(declaration.kind):
        return "its provider kind is not known"
    capabilities = _items(declaration.capabilities)
    if capabilities is None or not all(_is_text(item) for item in capabilities):
        return "its capabilities are not a tuple of names"
    fields = _items(declaration.fields)
    if fields is None:
        return "its credential fields are not a tuple"
    if not _is_flag(declaration.multi_account):
        return "it does not say whether it has several accounts"
    if declaration.sign_in is not None:
        if fields:
            return "it declares both credential fields and a sign-in"
        return _sign_in_problem(declaration)
    if not fields:
        return "it declares no credential fields and no sign-in"
    problem = _fields_problem(fields)
    if problem:
        return problem
    if declaration.multi_account:
        return "it has credential fields but says it has several accounts"
    if not _can_test(declaration.tester):
        return "it has no connection test"
    return None


def _fields_problem(fields: tuple[object, ...]) -> str | None:
    seen: set[str] = set()
    for item in fields:
        if not _is_field(item):
            return "a credential field is not valid"
        field = cast(CredentialField, item)
        if field.id in seen:
            return "two credential fields have the same id"
        seen.add(field.id)
    return None


def _sign_in_problem(declaration: VendorDeclaration) -> str | None:
    sign_in: object = declaration.sign_in
    if not isinstance(sign_in, OAuthSignIn):
        return "its sign-in is not valid"
    if not declaration.multi_account:
        return "it has a sign-in but does not say it has several accounts"
    scopes = _items(sign_in.scopes)
    if not scopes or not all(_is_text(scope) for scope in scopes):
        return "its sign-in scopes are not a tuple of names"
    registration = _items(sign_in.registration)
    if registration is None:
        return "its registration fields are not a tuple"
    problem = _fields_problem(registration)
    if problem:
        return problem.replace("credential", "registration")
    if not _is_flag(sign_in.builtin):
        return "its sign-in does not say whether it has a built-in registration"
    return None


def _is_field(value: object) -> bool:
    return (
        isinstance(value, CredentialField)
        and _matches(value.id, _FIELD_ID)
        and _is_text(value.label)
        and _is_flag(value.secret)
        and _is_flag(value.required)
    )


def _matches(value: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_flag(value: object) -> bool:
    return isinstance(value, bool)


def _is_kind(value: object) -> bool:
    return isinstance(value, ProviderKind)


def _items(value: object) -> tuple[object, ...] | None:
    return cast(tuple[object, ...], value) if isinstance(value, tuple) else None


def _can_test(value: object) -> bool:
    # A class has a `test` too, but calling it would fail.
    return not isinstance(value, type) and callable(getattr(value, "test", None))


def _label(declaration: object) -> str:
    """The id, or failing that the name, of a declaration that may have neither."""
    for attribute in ("id", "name"):
        with suppress(Exception):
            value: object = getattr(declaration, attribute)
            if isinstance(value, str):
                return repr(value)
    return f"of type {type(declaration).__name__}"
