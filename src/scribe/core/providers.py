"""Saving, replacing, removing and reporting each vendor's credentials (design D12, D13).

Secret values live only in the vault, as `provider/<vendor>/<field>`. The settings record
`providers.<vendor>` says that the user has saved the vendor, and holds its other values, the
names of its saved secrets and the last test result.

Reading a secret can wait, with no time limit, for the user to unlock the keyring, so nothing
here may be called from the event loop.
"""

import logging
import threading
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

from scribe.core.ports import SettingsStore, StoreError, StoreLocked, StoreUnavailable, Vault
from scribe.core.registry import ProviderRegistry, VendorDeclaration

_log = logging.getLogger(__name__)

type ConnectionStatus = Literal["ok", "rejected", "unreachable", "vendorError", "unreadable"]


@dataclass(frozen=True)
class ConnectionResult:
    status: ConnectionStatus
    message: str
    """Safe to show."""


@dataclass(frozen=True)
class VendorStatus:
    configured: bool
    values: dict[str, str]
    """The saved values that are not secret."""
    masked: dict[str, str | None]
    """The stored secrets as they may be shown. None for one that cannot be read just now."""
    test: ConnectionResult | None


class MissingFields(Exception):
    def __init__(self, fields: list[str]) -> None:
        super().__init__("Required values are missing.")
        self.fields = fields


class UnknownVendor(Exception):
    def __init__(self) -> None:
        super().__init__("This vendor is not available.")


class _Test(TypedDict):
    status: ConnectionStatus
    message: str


class _Record(TypedDict):
    values: dict[str, str]
    secrets: list[str]
    test: NotRequired[_Test]
    removing: NotRequired[bool]
    """A removal has not finished. The vendor stays shown as configured until one does."""


class ProviderService:
    """Operations raise `UnknownVendor`, `StoreError` or `DataUnavailable`.

    The app must build exactly one: the lock that keeps operations apart belongs to the instance.
    """

    def __init__(self, registry: ProviderRegistry, vault: Vault, settings: SettingsStore) -> None:
        self._registry = registry
        self._vault = vault
        self._settings = settings
        self._lock = threading.Lock()

    def save(self, vendor_id: str, values: Mapping[str, str]) -> None:
        """Replace the vendor's credentials with `values`. The vendor is not contacted.

        A blank value is no value: an optional one saved earlier is removed. Raises
        `MissingFields` with nothing changed. If anything else fails, what was saved before is
        put back, as far as the store allows.
        """
        vendor = self._vendor(vendor_id)
        given = {f.id: values[f.id] for f in vendor.fields if values.get(f.id, "").strip()}
        missing = [f.id for f in vendor.fields if f.required and f.id not in given]
        if missing:
            raise MissingFields(missing)
        record = _Record(
            values={f.id: given[f.id] for f in vendor.fields if not f.secret and f.id in given},
            secrets=[f.id for f in vendor.fields if f.secret and f.id in given],
        )
        new = {_name(vendor_id, f.id): given.get(f.id) for f in vendor.fields if f.secret}

        with self._lock:
            key = _key(vendor_id)
            # Data that cannot be used must be found out before any secret is written.
            self._settings.get(key)
            old = {name: self._vault.read(name) for name in new}
            changed: dict[str, str | None] = {}
            try:
                # Removals last, so that there is less to put back if saving fails.
                for name in sorted(new, key=lambda name: new[name] is None):
                    if new[name] is None and old[name] is None:
                        continue
                    changed[name] = old[name]  # first: a call that fails may still change it
                    self._put(name, new[name])
                self._settings.set(key, record)
            except Exception:
                if not self._restore(changed):
                    self._drop_test(key)
                    _log.warning(
                        "The previous credentials of %s could not all be restored.", vendor.id
                    )
                raise

    def remove(self, vendor_id: str) -> None:
        """Delete the vendor's secrets and settings.

        If this raises, a vendor that was saved is still shown as configured: run it again.
        """
        vendor = self._vendor(vendor_id)
        with self._lock:
            key = _key(vendor_id)
            record: _Record | None = self._settings.get(key)
            saved = record["secrets"] if record else []
            # Also those with no record of being saved, which a failed save may have left.
            fields = dict.fromkeys([*(f.id for f in vendor.fields if f.secret), *saved])
            if record:
                # Written first, so that no secret is gone while this cannot be recorded.
                self._settings.set(key, _Record({**record, "removing": True}))
            deleted = False
            try:
                for field in fields:
                    self._vault.remove(_name(vendor_id, field))
                    deleted = deleted or field in saved
                self._settings.delete(key)
            except Exception:
                if record and not deleted:
                    with suppress(Exception):
                        self._settings.set(key, record)
                raise

    def status(self, vendor_id: str) -> VendorStatus:
        """Reads each saved secret once, to mask it; none for a vendor that was not saved.

        A locked or missing store is asked only once, so that the user is not prompted again.
        """
        vendor = self._vendor(vendor_id)
        with self._lock:
            record: _Record | None = self._settings.get(_key(vendor_id))
            if record is None:
                return VendorStatus(False, {}, {}, None)
            masked = self._masked(vendor, record)
        values = {
            f.id: record["values"][f.id]
            for f in vendor.fields
            if not f.secret and f.id in record["values"]
        }
        removing = record.get("removing", False)
        configured = removing or all(
            f.id in (masked if f.secret else values) for f in vendor.fields if f.required
        )
        test = record.get("test") if configured and not removing else None
        return VendorStatus(
            configured,
            values,
            masked,
            ConnectionResult(test["status"], test["message"]) if test else None,
        )

    def _vendor(self, vendor_id: str) -> VendorDeclaration:
        vendor = self._registry.get(vendor_id)
        if vendor is None:
            raise UnknownVendor
        return vendor

    def _masked(self, vendor: VendorDeclaration, record: _Record) -> dict[str, str | None]:
        """The saved secrets that are still stored, or cannot be told not to be."""
        masked: dict[str, str | None] = {}
        closed = False
        for field in vendor.fields:
            if not field.secret or field.id not in record["secrets"]:
                continue
            if closed:
                masked[field.id] = None
                continue
            try:
                shown = self._vault.masked(_name(vendor.id, field.id))
            except StoreError as error:
                closed = isinstance(error, StoreLocked | StoreUnavailable)
                masked[field.id] = None
            else:
                if shown is not None:
                    masked[field.id] = shown
        return masked

    def _put(self, name: str, secret: str | None) -> None:
        if secret is None:
            self._vault.remove(name)
        else:
            self._vault.save(name, secret)

    def _restore(self, old: Mapping[str, str | None]) -> bool:
        """Put secrets back as they were, trying every one. Never raises.

        False if any of them may not be as it was.
        """
        restored = True
        for name, secret in old.items():
            try:
                with suppress(StoreError):
                    if self._vault.read(name) == secret:
                        continue
                self._put(name, secret)
            except Exception:
                restored = False
        return restored

    def _drop_test(self, key: str) -> None:
        """A test result no longer says anything about the stored secrets. Never raises."""
        with suppress(Exception):
            record: _Record | None = self._settings.get(key)
            if record and "test" in record:
                del record["test"]
                self._settings.set(key, record)


def _key(vendor_id: str) -> str:
    return f"providers.{vendor_id}"


def _name(vendor_id: str, field_id: str) -> str:
    return f"provider/{vendor_id}/{field_id}"
