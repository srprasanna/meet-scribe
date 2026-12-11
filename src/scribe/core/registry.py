"""The vendors the app offers, as each one declares itself (design D13)."""

import logging
import re
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from scribe.core.ports import ConnectionTester

# Both become part of a secret's name, `provider/<vendor>/<field>`.
_VENDOR_ID = re.compile(r"[a-z0-9-]+")
_FIELD_ID = re.compile(r"[a-z0-9_-]+")

_log = logging.getLogger(__name__)


class ProviderKind(StrEnum):
    TRANSCRIPTION = "transcription"
    LLM = "llm"


@dataclass(frozen=True)
class CredentialField:
    id: str
    label: str
    secret: bool = True
    required: bool = True


@dataclass(frozen=True)
class VendorDeclaration:
    id: str
    name: str
    kind: ProviderKind
    capabilities: tuple[str, ...]
    fields: tuple[CredentialField, ...]
    tester: ConnectionTester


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
    if not fields:
        return "it declares no credential fields"
    seen: set[str] = set()
    for item in fields:
        if not _is_field(item):
            return "a credential field is not valid"
        field = cast(CredentialField, item)
        if field.id in seen:
            return "two credential fields have the same id"
        seen.add(field.id)
    if not _can_test(declaration.tester):
        return "it has no connection test"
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
