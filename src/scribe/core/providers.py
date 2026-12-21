"""Saving, replacing, testing and reporting each vendor's credentials (design D12, D13).

Secret values live only in the vault, as `provider/<vendor>/<field>`. The settings record
`providers.<vendor>` says that the user has saved the vendor, and holds its other values, the
names of its saved secrets and the last test result.

Reading a secret can wait, with no time limit, for the user to unlock the keyring, so nothing
here may be called from the event loop.
"""

import logging
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict

from scribe.core.ports import (
    CredentialsRejected,
    DataBeingReplaced,
    SettingsStore,
    StoreError,
    StoreLocked,
    StoreUnavailable,
    Vault,
    VendorFailed,
    VendorUnreachable,
)
from scribe.core.registry import (
    ProviderKind,
    ProviderRegistry,
    UnknownVendor,
    VendorDeclaration,
)

_log = logging.getLogger(__name__)

type ConnectionStatus = Literal["ok", "rejected", "unreachable", "vendorError", "unreadable"]

# Tests of one vendor that may be running at once. One that never returns keeps its thread.
_MAX_RUNNING_TESTS = 3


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


class NotConfigured(Exception):
    def __init__(self) -> None:
        super().__init__("This vendor is not set up.")


class _Test(TypedDict):
    status: ConnectionStatus
    message: str


class _Record(TypedDict):
    values: dict[str, str]
    secrets: list[str]
    test: NotRequired[_Test]
    removing: NotRequired[bool]
    """A removal has not finished. The vendor stays shown as configured until one does."""


# Fixed texts: what a vendor or the store says may hold a credential.
_OK = ConnectionResult("ok", "The connection works.")
_REJECTED = ConnectionResult("rejected", "The vendor rejected the credentials.")
_UNREACHABLE = ConnectionResult("unreachable", "The vendor could not be reached.")
_VENDOR_ERROR = ConnectionResult(
    "vendorError", "The vendor returned an error. This does not mean the credentials are wrong."
)
_BUSY = ConnectionResult(
    "unreachable",
    "Earlier tests of this vendor have not finished, so nothing was sent. Try again later.",
)
_UNREADABLE = ConnectionResult(
    "unreadable", "The saved credentials could not be read, so nothing was sent."
)
_HALF_REMOVED = ConnectionResult(
    "unreadable",
    "Removing these credentials did not finish, so nothing was sent. Remove them again.",
)


class _Attempt:
    """One call of a vendor's tester, on a thread that does not keep the app running."""

    def __init__(
        self, vendor: VendorDeclaration, credentials: dict[str, str], timeout: float
    ) -> None:
        self._vendor = vendor
        self._timeout = timeout
        self._result: ConnectionResult | None = None
        self._thread = threading.Thread(
            target=self._run, args=(credentials,), name=f"test-{vendor.id}", daemon=True
        )
        self._thread.start()

    def running(self) -> bool:
        return self._thread.is_alive()

    def wait(self) -> ConnectionResult:
        """The result, or unreachable if there is none within the timeout."""
        self._thread.join(self._timeout)
        return self._result or _UNREACHABLE

    def _run(self, credentials: dict[str, str]) -> None:
        try:
            assert self._vendor.tester is not None  # `_vendor` refuses sign-in vendors
            self._vendor.tester.test(credentials, self._timeout)
        except CredentialsRejected:
            self._result = _REJECTED
        except VendorUnreachable:
            self._result = _UNREACHABLE
        except VendorFailed:
            self._result = _VENDOR_ERROR
        except BaseException as error:
            # Everything, or the thread would print a traceback that may hold a credential.
            self._result = _VENDOR_ERROR
            _log.warning(
                "The connection test of %s failed unexpectedly (%s).",
                self._vendor.id,
                type(error).__name__,
            )
        else:
            self._result = _OK


class ProviderService:
    """Operations raise `UnknownVendor`, `StoreError` or `DataUnavailable`.

    The app must build exactly one: the lock that keeps operations apart belongs to the instance.
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        vault: Vault,
        settings: SettingsStore,
        timeout: float = 30.0,
    ) -> None:
        self._registry = registry
        self._vault = vault
        self._settings = settings
        self._timeout = timeout
        self._lock = threading.Lock()
        # Both by vendor id, and used only with the lock held.
        self._changes: dict[str, int] = {}
        self._attempts: dict[str, list[_Attempt]] = {}
        # Raised on entering and on leaving `paused`, so odd while inside it.
        self._pauses = 0

    @contextmanager
    def paused(self) -> Generator[None]:
        """Keeps operations out while the stored data is deleted or replaced.

        Waits for those under way, except for a vendor being asked. A save asked for before the
        block ends is refused, or it would put credentials back.

        Lock order: this, then `JobRunner.paused`, then `Onboarding.paused`, then
        `FileStore.paused`, then `Database.locked`. This one is first because it can wait without
        limit for the credential store, which must not happen while files are kept from being
        saved: delete-all removes the credentials inside this block and the jobs' pause alone (so
        that a job that will not stop refuses it with nothing deleted), and takes the others only
        afterwards. Operations take the database's lock while they hold it.

        Calendar accounts are taken at the same point, right after this one and before
        `JobRunner.paused`: `CalendarAccountService.paused` also waits on the credential store;
        delete-all calls its `remove_all` inside it (after jobs are paused, before the vault is
        emptied), and restore calls its `restored` inside it once the database lock is
        released. Within it, the order is: its `paused` gate, then one calendar account's lock
        (`scribe.core.account_locks`; never two at once), then the database. A token refresh
        takes only the account's lock, and holds it for its one token request and the save. No
        account lock is held while telling the UI or starting a sync, nor while reading from a
        vendor other than for a token refresh.
        """
        with self._lock:
            self._pauses += 1
            try:
                yield
            finally:
                self._pauses += 1

    def save(self, vendor_id: str, values: Mapping[str, str]) -> None:
        """Replace the vendor's credentials with `values`. The vendor is not contacted.

        A blank value is no value: an optional one saved earlier is removed. Raises
        `MissingFields` or `DataBeingReplaced` with nothing changed. If anything else fails, what
        was saved before is put back, as far as the store allows.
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

        pauses = self._pauses
        if pauses % 2:
            raise DataBeingReplaced
        with self._lock:
            if pauses != self._pauses:
                raise DataBeingReplaced
            key = _key(vendor_id)
            # Data that cannot be used must be found out before any secret is written.
            self._settings.get(key)
            old = {name: self._vault.read(name) for name in new}
            changed: dict[str, str | None] = {}
            self._changed(vendor_id)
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
            self._changed(vendor_id)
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

    def test(self, vendor_id: str) -> ConnectionResult:
        """Ask the vendor whether it accepts the saved credentials, which are not changed.

        Raises `NotConfigured`, with nothing sent, if a required value was never saved. Returns
        after at most the timeout, not counting the time the credential store takes. Other
        operations do not wait for the vendor.

        The result is remembered if the vendor was asked and its credentials are still the same
        afterwards. It is returned even if it cannot be stored.
        """
        vendor = self._vendor(vendor_id)
        key = _key(vendor_id)
        with self._lock:
            record: _Record | None = self._settings.get(key)
            if record is None:
                raise NotConfigured
            if record.get("removing", False):
                return _HALF_REMOVED
            saved = {*record["values"], *record["secrets"]}
            if any(field.required and field.id not in saved for field in vendor.fields):
                raise NotConfigured
            running = [a for a in self._attempts.get(vendor_id, []) if a.running()]
            if len(running) >= _MAX_RUNNING_TESTS:
                return _BUSY
            credentials = self._credentials(vendor, record)
            if credentials is None:
                return _UNREADABLE
            changes = self._changes.get(vendor_id, 0)
            attempt = _Attempt(vendor, credentials, self._timeout)
            self._attempts[vendor_id] = [*running, attempt]

        result = attempt.wait()

        try:
            with self._lock:
                # The record is compared too: delete all and restore do not count as changes.
                current: _Record | None = self._settings.get(key)
                if (
                    current is not None
                    and self._changes.get(vendor_id, 0) == changes
                    and _credentials_part(current) == _credentials_part(record)
                ):
                    test = _Test(status=result.status, message=result.message)
                    self._settings.set(key, _Record({**current, "test": test}))
        except Exception:
            _log.warning("The result of testing %s could not be saved.", vendor.id)
        return result

    def status(self, vendor_id: str) -> VendorStatus:
        """Reads each saved secret once, to mask it; none for a vendor that was not saved.

        A locked or missing store is asked only once, so that the user is not prompted again.
        """
        return self._status(self._vendor(vendor_id), closed=False)[0]

    def statuses(self) -> dict[str, VendorStatus]:
        """The `status` of every vendor, by id. A closed store is asked only once in all."""
        statuses: dict[str, VendorStatus] = {}
        closed = False
        for kind in ProviderKind:
            for vendor in self._registry.vendors(kind):
                statuses[vendor.id], closed = self._status(vendor, closed)
        return statuses

    def _status(self, vendor: VendorDeclaration, closed: bool) -> tuple[VendorStatus, bool]:
        """`closed` says that the store is not to be asked, and is returned for the next."""
        with self._lock:
            record: _Record | None = self._settings.get(_key(vendor.id))
            if record is None:
                return VendorStatus(False, {}, {}, None), closed
            masked, closed = self._masked(vendor, record, closed)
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
        result = ConnectionResult(test["status"], test["message"]) if test else None
        return VendorStatus(configured, values, masked, result), closed

    def _vendor(self, vendor_id: str) -> VendorDeclaration:
        vendor = self._registry.get(vendor_id)
        # Key-based operations do not apply to a vendor whose accounts sign in.
        if vendor is None or vendor.sign_in is not None:
            raise UnknownVendor
        return vendor

    def _changed(self, vendor_id: str) -> None:
        """Note that the stored credentials may no longer be what a running test was given."""
        self._changes[vendor_id] = self._changes.get(vendor_id, 0) + 1

    def _credentials(self, vendor: VendorDeclaration, record: _Record) -> dict[str, str] | None:
        """The saved values and secrets, or None if what is needed cannot all be read."""
        credentials: dict[str, str] = {}
        for field in vendor.fields:
            if not field.secret:
                value = record["values"].get(field.id)
            elif field.id in record["secrets"]:
                try:
                    value = self._vault.read(_name(vendor.id, field.id))
                except StoreError:
                    # At once, so that a locked store does not prompt the user again.
                    return None
            else:
                value = None
            if value is not None:
                credentials[field.id] = value
            elif field.required:
                return None
        return credentials

    def _masked(
        self, vendor: VendorDeclaration, record: _Record, closed: bool
    ) -> tuple[dict[str, str | None], bool]:
        """The saved secrets that are still stored, or cannot be told not to be."""
        masked: dict[str, str | None] = {}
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
        return masked, closed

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


def _credentials_part(record: _Record) -> object:
    return record["values"], record["secrets"], record.get("removing", False)


def _key(vendor_id: str) -> str:
    return f"providers.{vendor_id}"


def _name(vendor_id: str, field_id: str) -> str:
    return f"provider/{vendor_id}/{field_id}"
