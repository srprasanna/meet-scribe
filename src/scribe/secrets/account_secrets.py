"""A calendar account's secrets in the vault (design D4).

Three entries per account, named by its random id (never its address, which OS tools show):
`calendar/<account_id>/client_secret`, `calendar/<account_id>/refresh_token` and
`calendar/<account_id>/access_token`. The access token entry holds JSON with the token and
when it expires. Nothing here logs.
"""

import json
import re
from datetime import datetime

from scribe.core.calendar_types import StoredTokens
from scribe.core.ports import StoreError, Vault

_ACCOUNT_ID = re.compile(r"[0-9a-f]{32}")


def secret_names(account_id: str) -> tuple[str, str, str]:
    """The client secret, refresh token and access token names, in that order."""
    if not isinstance(account_id, str) or _ACCOUNT_ID.fullmatch(account_id) is None:  # pyright: ignore[reportUnnecessaryIsInstance]
        raise ValueError("A calendar account id is a UUID in hex.")
    prefix = f"calendar/{account_id}"
    return f"{prefix}/client_secret", f"{prefix}/refresh_token", f"{prefix}/access_token"


class VaultAccountSecrets:
    """`AccountVault` over the app's vault. Operations raise `StoreError`."""

    def __init__(self, vault: Vault) -> None:
        self._vault = vault

    def __repr__(self) -> str:
        return "VaultAccountSecrets()"

    def tokens(self, account_id: str) -> StoredTokens | None:
        _, refresh_name, access_name = secret_names(account_id)
        refresh = self._vault.read(refresh_name)
        if not refresh:
            return None
        access, expires = _parse_access(self._vault.read(access_name))
        return StoredTokens(access_token=access, refresh_token=refresh, expires_at=expires)

    def save_tokens(self, account_id: str, tokens: StoredTokens) -> None:
        """The refresh token first: an access token is of no use without it."""
        _, refresh_name, access_name = secret_names(account_id)
        self._vault.save(refresh_name, tokens.refresh_token)
        if tokens.access_token:
            expires = tokens.expires_at.isoformat() if tokens.expires_at else None
            text = json.dumps({"access_token": tokens.access_token, "expires_at": expires})
            self._vault.save(access_name, text)
        else:
            self._vault.remove(access_name)

    def client_secret(self, account_id: str) -> str | None:
        return self._vault.read(secret_names(account_id)[0]) or None

    def save_client_secret(self, account_id: str, secret: str | None) -> None:
        name = secret_names(account_id)[0]
        if secret:
            self._vault.save(name, secret)
        else:
            self._vault.remove(name)

    def remove_all(self, account_id: str) -> None:
        first: StoreError | None = None
        for name in secret_names(account_id):
            try:
                self._vault.remove(name)
            except StoreError as error:
                first = first or error
        if first is not None:
            raise first


def _parse_access(text: str | None) -> tuple[str | None, datetime | None]:
    """The access token and its expiry; (None, None) for an entry that cannot be read."""
    if not text:
        return None, None
    try:
        value = json.loads(text)
        token = value["access_token"]
        expires = value.get("expires_at")
        when = datetime.fromisoformat(expires) if expires else None
    except ValueError, TypeError, KeyError, AttributeError:
        return None, None
    if not isinstance(token, str) or not token:
        return None, None
    if when is not None and when.utcoffset() is None:
        when = None
    return token, when
