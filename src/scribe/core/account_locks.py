"""One lock per calendar account, shared by the account service and the calendar providers.

Token refresh (in the provider base) and reconnecting, removing and choosing calendars (in
`CalendarAccountService`) take the account's lock, so that none of them interleave: a removal
waits for a refresh under way, and a refresh after a removal began finds the account retired and
saves nothing. Providers are built per call, so the locks live here, for the whole process; the
core owns them and providers may import the core (never the other way round).

Where the lock sits in the order of locks is in `scribe.core.providers.ProviderService.paused`.
An account lock is never held while waiting on the network, except by a token refresh for its
one token request (so that one account is refreshed once at a time), nor while telling the UI or
starting a sync.
"""

import threading


class AccountLocks:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._retired: set[str] = set()

    def __repr__(self) -> str:
        return "AccountLocks()"

    def lock_for(self, account_id: str) -> threading.Lock:
        """The account's lock: the same object for every caller. Not re-entrant."""
        with self._guard:
            return self._locks.setdefault(account_id, threading.Lock())

    def retire(self, account_id: str) -> None:
        """Mark the account as being removed, for the rest of the process. Called with its lock
        held: no token of it is saved from then on.
        """
        with self._guard:
            self._retired.add(account_id)

    def reinstate(self, account_id: str) -> None:
        """Undo `retire`: a restored backup holds the account again. Called with its lock held,
        while nothing else may change accounts (inside `CalendarAccountService.paused`).
        """
        with self._guard:
            self._retired.discard(account_id)

    def is_retired(self, account_id: str) -> bool:
        with self._guard:
            return account_id in self._retired


ACCOUNT_LOCKS = AccountLocks()
"""The process's account locks: the default of the account service and of every provider."""
