"""Storing a signed-in calendar account: its secrets in the vault, then its row (design D4).

An account on the built-in registration stores no registration value: its row holds an empty
client ID and no authority, and the vault holds no client secret.

A new account's client secret and tokens are written first, then its row; if either fails,
nothing from the attempt is kept. The same account signed in again gets its new secrets, then its
new registration and state `working` in one write; if that fails, its previous secrets are
written back.

Reading or writing a secret can wait for the user to unlock the keyring, so nothing here may be
called from the event loop. Logs hold the sign-in id and a type name only.
"""

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Literal, Protocol
from uuid import uuid4

from scribe.core.calendar_sign_in import PendingSignIn, SignInFailed
from scribe.core.calendar_types import (
    AccountRecord,
    AccountState,
    StoredTokens,
    TokenResponse,
)
from scribe.core.ports import AccountVault

_log = logging.getLogger(__name__)

# Registration field ids (the same as the calendar provider base's).
CLIENT_ID = "client_id"
AUTHORITY = "authority"
CLIENT_SECRET = "client_secret"


class AccountStore(Protocol):
    """What the calendar account service uses of the calendar store."""

    def add_account(
        self,
        *,
        vendor_id: str,
        address: str,
        display_name: str,
        client_id: str,
        authority: str | None,
        registration_source: Literal["own", "builtin"],
        now: datetime,
        account_id: str | None = None,
    ) -> AccountRecord: ...

    def get_account(self, account_id: str) -> AccountRecord | None: ...

    def find_account(self, vendor_id: str, address: str) -> AccountRecord | None: ...

    def set_state(self, account_id: str, state: AccountState, now: datetime) -> None: ...

    def set_signed_in(
        self,
        account_id: str,
        *,
        client_id: str,
        authority: str | None,
        registration_source: Literal["own", "builtin"],
        now: datetime,
    ) -> None: ...


def _stored_registration(session: PendingSignIn) -> tuple[str, str | None, str | None]:
    """The client ID, authority and client secret to keep for the sign-in's account: none of
    them for the built-in registration, whose values are never stored (design D2).
    """
    if session.source == "builtin":
        return "", None, None
    values = session.registration.values
    return values[CLIENT_ID], values.get(AUTHORITY), values.get(CLIENT_SECRET)


class AccountWriter:
    """Writes a signed-in account's secrets and row, and undoes them when that fails."""

    def __init__(
        self, store: AccountStore, secrets: AccountVault, clock: Callable[[], datetime]
    ) -> None:
        self._store = store
        self._secrets = secrets
        self._clock = clock

    def add(
        self, session: PendingSignIn, address: str, display_name: str, tokens: TokenResponse
    ) -> AccountRecord | None:
        """A new account: its secrets, then its row. Nothing is kept if either fails. None if
        the row exists already (the secrets are then removed again)."""
        if not tokens.refresh_token:
            # Without one the account would stop working within the hour.
            raise SignInFailed("sign_in_failed")
        account_id = uuid4().hex
        client_id, authority, client_secret = _stored_registration(session)
        added: AccountRecord | None = None
        try:
            self.write_secrets(account_id, client_secret, tokens, tokens.refresh_token)
            try:
                added = self._store.add_account(
                    account_id=account_id,
                    vendor_id=session.vendor.id,
                    address=address,
                    display_name=display_name or address,
                    client_id=client_id,
                    authority=authority,
                    registration_source=session.source,
                    now=self._clock(),
                )
            except Exception:
                if self._store.find_account(session.vendor.id, address) is None:
                    raise
        finally:
            if added is None:
                self.discard(account_id)
        return added

    def replace(
        self, session: PendingSignIn, existing: AccountRecord, tokens: TokenResponse
    ) -> AccountRecord:
        """The same account again: new secrets, then its new registration and state `working`
        in one write.

        If any step fails, the account's previous client secret and tokens are written back
        (its row is changed only by the last step, so it is as it was). If they cannot be, or
        there were none, the account is set to `needsReconnect`. The error is then raised.
        """
        previous_secret = self._secrets.client_secret(existing.id)
        previous = self._secrets.tokens(existing.id)
        client_id, authority, client_secret = _stored_registration(session)
        # A refresh token works only with the registration that was given it.
        same = (existing.registration_source, existing.client_id) == (session.source, client_id)
        refresh = tokens.refresh_token or (previous.refresh_token if previous and same else None)
        if not refresh:
            raise SignInFailed("sign_in_failed")
        try:
            self.write_secrets(existing.id, client_secret, tokens, refresh)
            self._store.set_signed_in(
                existing.id,
                client_id=client_id,
                authority=authority,
                registration_source=session.source,
                now=self._clock(),
            )
        except Exception as error:
            _log.warning(
                "Calendar sign-in %s could not update its account: %s.",
                session.id,
                type(error).__name__,
            )
            self.restore(session.id, existing.id, previous_secret, previous)
            raise
        account = self._store.get_account(existing.id)
        if account is None:
            # Removed meanwhile: no entry is kept for a row that no longer exists.
            self.discard(existing.id)
            raise SignInFailed("sign_in_failed")
        return account

    def restore(
        self,
        session_id: str,
        account_id: str,
        secret: str | None,
        tokens: StoredTokens | None,
    ) -> None:
        """Write back an account's previous secrets, else mark it `needsReconnect`. Never
        raises.

        With no previous tokens to write back, the new ones (and the new client secret) are
        removed, so that none is left under the account's old registration; its previous client
        secret is kept for a reconnect.
        """
        if tokens is None:
            self.discard(account_id)
            if secret:
                try:
                    self._secrets.save_client_secret(account_id, secret)
                except Exception as error:
                    _log.warning(
                        "Calendar sign-in %s could not restore the client secret: %s.",
                        session_id,
                        type(error).__name__,
                    )
        else:
            try:
                self._secrets.save_client_secret(account_id, secret)
                self._secrets.save_tokens(account_id, tokens)
                return
            except Exception as error:
                _log.warning(
                    "Calendar sign-in %s could not restore the account: %s.",
                    session_id,
                    type(error).__name__,
                )
        try:
            self._store.set_state(account_id, AccountState.NEEDS_RECONNECT, self._clock())
        except Exception as error:
            _log.warning(
                "Calendar sign-in %s could not mark the account: %s.",
                session_id,
                type(error).__name__,
            )

    def write_secrets(
        self,
        account_id: str,
        client_secret: str | None,
        tokens: TokenResponse,
        refresh: str,
    ) -> None:
        """`refresh` is the refresh token to keep: the new one, else the account's old one."""
        self._secrets.save_client_secret(account_id, client_secret)
        self._secrets.save_tokens(
            account_id,
            StoredTokens(
                access_token=tokens.access_token,
                refresh_token=refresh,
                expires_at=tokens.expires_at,
            ),
        )

    def discard(self, account_id: str) -> None:
        """Remove what an attempt wrote to the vault. Never raises."""
        try:
            self._secrets.remove_all(account_id)
        except Exception as error:
            _log.warning(
                "A calendar sign-in's stored values could not all be removed: %s.",
                type(error).__name__,
            )
