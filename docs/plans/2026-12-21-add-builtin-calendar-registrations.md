# Built-in Calendar Registrations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Microsoft and Google accounts connect with Meet Scribe's own app registrations by default, with "use my own app registration" as an explicit per-account choice.

**Architecture:** A `BuiltinRegistrations` holder in the core is filled from a generated module (installed app) or the environment (source run) and is asked for values only at use time: at sign-in and at token refresh. Built-in accounts store `client_id = ""`, no authority and no client secret. The API says only whether a built-in registration exists; the UI offers it as the default.

**Tech Stack:** Python 3.15, pytest, FastAPI/pydantic, SQLite (no schema change), React 19 + Chakra UI v3 + TanStack Query, Vitest, PyInstaller, GitHub Actions.

**Spec:** change `add-builtin-calendar-registrations`: `openspec/changes/add-builtin-calendar-registrations/{proposal.md,design.md,tasks.md,specs/calendar-accounts/spec.md}`. Read all four. Task numbers below are those of `tasks.md`.

**Requirement ids used below** (all in that `spec.md`):

| Id | Requirement |
|---|---|
| REG | Each account signs in with an app registration, built in by default |
| STATE | Sign-in and token failures are shown as clear states |
| RECON | An account can be reconnected |
| HELP | Setup help is one click away |
| BUILD | The built-in registration comes from the build, not the repository |
| CONF | Built-in registration values stay confidential |
| PRIV | A privacy policy is published |
| GOOG | The built-in Google registration's limits are explained |

## Decided

The vendor's sign-in address (sign-in and reconnect responses) carries the built-in client ID, as OAuth requires. That is the only API response that may hold it, and it never holds the client secret. `spec.md` (CONF, scenario "Sign-in address") and `design.md` D1 say so.

## Global Constraints

- Environment variables, exactly: `MEET_SCRIBE_MS_CLIENT_ID`, `MEET_SCRIBE_GOOGLE_CLIENT_ID`, `MEET_SCRIBE_GOOGLE_CLIENT_SECRET`, `MEET_SCRIBE_GOOGLE_VERIFIED` (`1` means verified).
- Built-in Microsoft authority is `common`.
- A vendor has a built-in registration only when all its values are non-blank.
- Built-in values are never committed, stored in the vault or database, logged, returned by the API (except as under "Decided") or put in a diagnostics bundle.
- Permissions are unchanged: `Calendars.Read`, `User.Read`, `offline_access`; `https://www.googleapis.com/auth/calendar.readonly`, `openid`, `email`.
- No database migration.
- **Tests use fake values only.** They use `tests/fakes/builtins.py`, always pass an explicit `env` mapping, and never read the real `MEET_SCRIBE_*` variables (Task 1.1 adds an autouse fixture that removes them). Do not print or echo those variables while working.
- UI: Chakra components and semantic tokens only; `renderWithProviders`; query by role and label; core mocked.
- Every task: failing test first, then code, then `pnpm check` passes, tick the box in `tasks.md`, commit. Commit messages end with `Co-Authored-By: Claude Sonnet 5.6 <noreply@anthropic.com>`.

## Review Focus

1. **Reconnecting a built-in Google account** (not only a new connect): the user expects the same unverified-app warning and "Seeing an error from Google?" help. Pinned in 5.2 and 5.3a.
2. **Connecting an own-registration account again with the built-in one** (same address): the old client secret must leave the vault and the row's client ID must be cleared; if the write fails, both come back. Pinned in 2.2.
3. **Secrets pasted into CI with a trailing newline or spaces:** values are stripped, not sent as they are. Pinned in 1.1 and 6.1.
4. **A value holding a quote or backslash at build time:** the generated module must still be valid Python with the same value. Pinned in 6.1.
5. **The generated module is not found by PyInstaller** because it is imported by name: the installed app would silently offer no built-in registration. Pinned in 6.1 and 6.3.

---

## Task 1.1: `BuiltinRegistrations` holder

**Satisfies:** BUILD (all four scenarios), CONF (Logs).

**Files:**
- Create: `src/scribe/core/builtin_registrations.py`, `tests/fakes/builtins.py`, `tests/core/test_builtin_registrations.py`
- Modify: `tests/conftest.py`, `.gitignore` (add `src/scribe/_builtin_values.py`)

**Interfaces (produces):**

```python
# scribe/core/builtin_registrations.py
MS_CLIENT_ID = "MEET_SCRIBE_MS_CLIENT_ID"
GOOGLE_CLIENT_ID = "MEET_SCRIBE_GOOGLE_CLIENT_ID"
GOOGLE_CLIENT_SECRET = "MEET_SCRIBE_GOOGLE_CLIENT_SECRET"
GOOGLE_VERIFIED = "MEET_SCRIBE_GOOGLE_VERIFIED"
ENV_NAMES: tuple[str, ...]                 # the four above
VALUES_MODULE = "scribe._builtin_values"   # assigns those names as module attributes

class BuiltinRegistrations:
    def __init__(self, values: Mapping[str, str] | None = None, redactor: Redactor = REDACTOR) -> None
    @classmethod
    def load(cls, env: Mapping[str, str] | None = None, redactor: Redactor = REDACTOR) -> BuiltinRegistrations
    def for_vendor(self, vendor_id: str) -> Registration | None

# tests/fakes/builtins.py
FAKE_MS_CLIENT_ID = "11111111-2222-3333-4444-555555555555"
FAKE_GOOGLE_CLIENT_ID = "fake-builtin.apps.example.invalid"
FAKE_GOOGLE_SECRET = "fake-builtin-secret-value"
FAKE_BUILTIN_ENV: Mapping[str, str]        # the three env names to those values
def fake_builtins(env: Mapping[str, str] = FAKE_BUILTIN_ENV) -> BuiltinRegistrations  # own Redactor()
```

`load` reads `VALUES_MODULE` if it can be imported (`importlib.import_module`, `ImportError` means absent) and then uses **only** it; otherwise `env`, or `os.environ` when `env` is None. Values are stripped. Microsoft gives `{"client_id", "authority": "common"}`, Google `{"client_id", "client_secret"}`. The constructor registers the Google secret with the redactor. `__repr__` shows no value.

- [ ] **Step 1: Add the autouse fixture** to `tests/conftest.py`: for each of `ENV_NAMES`, `monkeypatch.delenv(name, raising=False)`; `monkeypatch.setitem(sys.modules, VALUES_MODULE, None)` so a stale generated file is never read.

- [ ] **Step 2: Write the failing tests.**

```python
def test_both_vendors_from_the_environment() -> None:
    held = fake_builtins()
    assert held.for_vendor("microsoft").values == {
        "client_id": FAKE_MS_CLIENT_ID,
        "authority": "common",
    }
    assert held.for_vendor("google").values == {
        "client_id": FAKE_GOOGLE_CLIENT_ID,
        "client_secret": FAKE_GOOGLE_SECRET,
    }


@pytest.mark.parametrize("missing", [GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET])
@pytest.mark.parametrize("blank", [None, "", "  \n"])
def test_partial_or_blank_google_is_none(missing: str, blank: str | None) -> None:
    ...
    # google is None, microsoft still offered


def test_no_values_and_an_unknown_vendor_are_none() -> None: ...
def test_values_are_stripped() -> None: ...  # f"  {FAKE_GOOGLE_SECRET}\n" -> FAKE_GOOGLE_SECRET
def test_the_generated_module_wins_over_the_environment(monkeypatch) -> None:
    ...
    # sys.modules[VALUES_MODULE] = ModuleType with only MS_CLIENT_ID; env has all three:
    # microsoft takes the module's id, google is None


def test_repr_and_str_hold_no_value() -> None: ...  # none of the three FAKE_ values
def test_the_google_secret_is_redacted_from_a_log_line() -> None:
    ...
    # redactor = Redactor(); load(FAKE_BUILTIN_ENV, redactor)
    # FAKE_GOOGLE_SECRET not in redactor.redact(f"x {FAKE_GOOGLE_SECRET} y", logging.INFO)
```

- [ ] **Step 3:** `uv run pytest tests/core/test_builtin_registrations.py` fails on import.
- [ ] **Step 4:** Implement the module and the `.gitignore` line.
- [ ] **Step 5:** `pnpm check` passes. Commit `feat(core): add the built-in registration holder`.

## Task 1.2: `OAuthSignIn.builtin`

**Satisfies:** REG (Default is the built-in registration: the declaration side), BUILD.

**Files:** Modify `src/scribe/core/registry.py`, `providers/calendar/microsoft.py`, `providers/calendar/google.py`, `server/routes/calendar.py` (`_vendor`), `tests/core/test_registration_for.py`, `tests/core/test_registry_oauth.py`, `tests/providers/calendar/test_provider_for.py`

**Interfaces (produces):** `OAuthSignIn(scopes, registration, builtin: bool = False)`. `default_registration` is gone.

- [ ] **Step 1: Failing tests.** In `test_registry_oauth.py` replace `test_a_default_registration_is_kept` with `test_builtin_is_kept`, add `_rejected(caplog, sign_in=OAuthSignIn(scopes=("read",), registration=(), builtin="yes"))`, and in `test_provider_for.py` assert `MICROSOFT.sign_in.builtin and GOOGLE.sign_in.builtin`. Delete the two default-registration tests in `test_registration_for.py`.
- [ ] **Step 2:** Run them; they fail on the unknown argument.
- [ ] **Step 3:** Replace the field; `_sign_in_problem` returns `"its sign-in does not say whether it has a built-in registration"` for a non-bool; `registration_for` loses the default branch (own values or `MissingRegistration`); both declarations set `builtin=True`; the route reports `builtin_registration=False` until Task 4.1.
- [ ] **Step 4:** `pnpm check` passes. Commit `refactor(core): declare built-in support instead of a default registration`.

## Task 2.1: Explicit registration choice

**Satisfies:** REG (Default is the built-in registration; Built-in Microsoft authority; Microsoft registration; Specific tenant; Required value missing).

**Files:** Modify `src/scribe/core/registry.py`, `core/calendar_accounts.py`, `server/services.py`, `tests/core/test_registration_for.py`, `tests/core/test_calendar_accounts_signin.py`

**Interfaces:**
- Consumes: `BuiltinRegistrations` (1.1), `OAuthSignIn.builtin` (1.2).
- Produces:

```python
# registry.py (a Protocol here avoids an import cycle with builtin_registrations)
class BuiltinSource(Protocol):
    def for_vendor(self, vendor_id: str) -> Registration | None: ...

class BuiltinRegistrationUnavailable(Exception):
    # "This build has no built-in registration for {vendor.name}. Use your own app registration."
    def __init__(self, vendor_name: str) -> None

def registration_for(vendor: VendorDeclaration, own: Mapping[str, str], *, use_own: bool,
                     builtin: BuiltinSource) -> tuple[Registration, Literal["own", "builtin"]]

# calendar_accounts.py
CalendarAccountService(..., builtins: BuiltinRegistrations | None = None)   # None: empty holder
begin_sign_in(vendor_id, values, *, use_own_registration: bool = True) -> SignInSession
# server/services.py
Services.builtins: BuiltinRegistrations   # field(default_factory=BuiltinRegistrations)
# build_services passes builtins=BuiltinRegistrations.load(env)
```

With `use_own=False`, `for_vendor` is asked only when `vendor.sign_in.builtin`; otherwise or on None raise `BuiltinRegistrationUnavailable`. In `begin_sign_in`, `use_own_registration=False` with any non-blank value raises `InvalidRegistration("Values were sent with the built-in registration. Choose your own app registration to use them.")`. The core default stays `True`; the API's default (4.1) is `False`.

- [ ] **Step 1: Failing tests.** Rewrite `test_registration_for.py` (vendor id `"cal"`, `builtin=True`, a small fake `BuiltinSource`):

```python
def test_own_values_are_used_and_the_holder_is_not_asked() -> None: ...
def test_blank_own_values_never_select_the_builtin() -> None:
    ...
    # use_own=True, {"client_id": "  "}, holder has values -> MissingRegistration(["client_id"])


def test_the_builtin_is_used_when_own_is_not_asked_for() -> None: ...  # source "builtin"
def test_unavailable_names_the_vendor_and_no_value() -> None: ...  # "Cal" in str(error)
def test_a_vendor_without_builtin_support_is_unavailable() -> None: ...
def test_vendor_without_sign_in_is_unknown() -> None: ...  # kept
```

In `test_calendar_accounts_signin.py` (give `Harness` a `builtins` argument, default `fake_builtins()`):

```python
def test_a_builtin_sign_in_uses_the_holder_and_authority_common() -> None:
    ...
    # MICROSOFT, use_own_registration=False: url starts "https://login.microsoftonline.com/common/",
    # its client_id is FAKE_MS_CLIENT_ID


def test_builtin_with_values_is_refused_and_nothing_is_opened() -> None: ...  # InvalidRegistration
def test_builtin_unavailable_starts_nothing() -> (
    None
): ...  # empty holder, no listener, no URL opened
```

- [ ] **Step 2:** Run; they fail on the signature.
- [ ] **Step 3:** Implement. `_begin` takes `use_own`; `reconnect` passes `use_own=True` for now (2.4 changes it).
- [ ] **Step 4:** `pnpm check` passes. Commit `feat(core): choose the registration explicitly`.

## Task 2.2: Built-in accounts store no registration values

**Satisfies:** REG (Credential store fails), CONF (Account row and vault).

**Files:** Modify `src/scribe/core/calendar_account_writes.py`; Create `tests/core/test_calendar_account_writes.py`

**Interfaces:** `AccountWriter.add/replace` signatures unchanged. For `session.source == "builtin"`: `client_id=""`, `authority=None`, `save_client_secret(account_id, None)`.

- [ ] **Step 1: Failing tests** over a real `CalendarStore` (`tests.storage.helpers.opened`), `VaultAccountSecrets(KeyringVault(FakeBackend(), Redactor()))`, and a `PendingSignIn` for `GOOGLE` built by a local helper (`provider` and `listener` are unused: pass a cast `None`):

```python
def test_a_builtin_account_row_and_vault_hold_no_builtin_value(tmp_path) -> None:
    ...
    # row: client_id == "", authority is None, registration_source == "builtin"
    # secrets.client_secret(id) is None; no value in backend.items holds either FAKE_GOOGLE_ value


def test_an_own_account_is_stored_as_before(tmp_path) -> None: ...
def test_own_then_builtin_clears_the_old_client_id_and_secret(tmp_path) -> None: ...
def test_a_failed_switch_to_builtin_keeps_the_own_secret_and_row(tmp_path) -> None:
    ...
    # store.set_signed_in raises: previous client secret and tokens are back, source "own"


def test_a_failed_vault_write_leaves_nothing(tmp_path) -> None:
    ...
    # backend refuses the tokens: no account row, no vault entry
```

- [ ] **Step 2:** Run; the first and third fail (the built-in values are written).
- [ ] **Step 3:** Add one private helper in the writer returning `(client_id, authority, client_secret)` for a session, used by `add`, `replace` and `write_secrets` (which takes the client secret instead of the `Registration`).
- [ ] **Step 4:** `pnpm check` passes. Commit `feat(core): never store built-in registration values`.

## Task 2.3: Refresh resolves built-in values at use time

**Satisfies:** CONF (Account row and vault; Logs), RECON (Built-in registration missing from this build: the state), REG (Existing accounts keep their registration).

**Files:** Modify `src/scribe/core/ports.py`, `core/calendar_states.py`, `core/calendar_accounts.py` (`accounts()`), `providers/calendar/base.py`, `server/services.py` (`calendar_provider`), `tests/providers/calendar/test_contract.py`, `tests/core/test_calendar_states.py`, `tests/core/test_calendar_accounts_manage.py`

**Interfaces (produces):**

```python
# ports.py
class BuiltinRegistrationMissing(CredentialsRejected):
    problem = VendorProblem.ACCESS_REVOKED
# base.py
CalendarProvider.__init__(..., builtins: BuiltinSource | None = None)
provider_for(vendor, http, secrets, clock, *, account_locks=ACCOUNT_LOCKS, builtins: BuiltinSource | None = None)
# calendar_states.py
def state_text(state: AccountState, source: str = "own", *, builtin_missing: bool = False) -> str
BUILTIN_MISSING_TEXT: Final = (
    "Reconnect needed. This build of Meet Scribe has no built-in registration for this account. "
    "Connect the account again with your own app registration. Its meetings are kept."
)
```

`__registration(account)`: when `account.registration_source == "builtin"`, return the holder's registration or raise `BuiltinRegistrationMissing`; never read the row or vault. `state_text` returns `BUILTIN_MISSING_TEXT` for `NEEDS_RECONNECT` + `"builtin"` + `builtin_missing`, else `STATE_TEXT[state]`. `AccountView.state_text` uses it, with `builtin_missing = holder.for_vendor(account.vendor_id) is None`.

`CalendarProvider` subclasses that declare their own `__init__` in tests must pass `builtins` through.

- [ ] **Step 1: Failing tests.** In `test_contract.py`, over `[c for c in CASES if c.declaration.sign_in.builtin]` (Microsoft and Google), with `_build` gaining `source` and `builtins` arguments and a built-in account having `client_id=""`, `authority=None`, no client secret:

```python
def test_a_builtin_account_refreshes_with_the_holders_values(case) -> None:
    ...
    # expired token, list_calendars works; the token POST body has the FAKE client_id
    # (Google also the FAKE secret; Microsoft has no client_secret and posts to /common/)


def test_a_builtin_account_without_a_holder_value_needs_reconnect(case, caplog) -> None:
    ...
    # empty holder: raises BuiltinRegistrationMissing, problem ACCESS_REVOKED,
    # no request sent, stored tokens unchanged


def test_no_builtin_value_is_logged_by_a_refresh(case, caplog) -> None: ...  # caplog at DEBUG
```

In `test_calendar_states.py`: `test_builtin_missing_text_offers_an_own_registration`. In `test_calendar_accounts_manage.py`: a built-in account set to `NEEDS_RECONNECT` with an empty holder lists `BUILTIN_MISSING_TEXT`; with `fake_builtins()` it does not.

- [ ] **Step 2:** Run; they fail on the `builtins` argument.
- [ ] **Step 3:** Implement and pass `builtins=self.builtins` to `provider_for` and to `CalendarAccountService` in `services.py`. Sync needs no change (it catches `CredentialsRejected`).
- [ ] **Step 4:** `pnpm check` passes. Commit `feat(calendar): refresh built-in accounts from the holder`.

## Task 2.4: Reconnect uses the account's source

**Satisfies:** RECON (Reconnect succeeds; Built-in account reconnects; Built-in registration missing from this build; Different address).

**Files:** Modify `src/scribe/core/calendar_accounts.py`; `tests/core/test_calendar_accounts_signin.py` (where reconnect tests live; `tasks.md` names a file that does not exist)

**Interfaces:** `reconnect(account_id)` unchanged; it calls `_begin(vendor, values, account.id, use_own=account.registration_source == "own")` with empty `values` for built-in.

- [ ] **Step 1: Failing tests**, one per scenario:

```python
def test_reconnect_of_a_builtin_account_asks_for_nothing_and_succeeds() -> None:
    ...
    # working again, source still "builtin", client_id "", a sync started


def test_reconnect_without_a_builtin_value_changes_nothing() -> None:
    ...
    # raises BuiltinRegistrationUnavailable; no listener, no URL; row and vault unchanged


def test_reconnect_of_a_builtin_account_as_another_address_changes_nothing() -> None: ...
def test_reconnect_of_an_own_account_uses_its_stored_values_even_with_builtins() -> None: ...
```

- [ ] **Step 2:** Run; the built-in ones fail with `MissingFields`.
- [ ] **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `feat(core): reconnect with the account's own source`.

## Task 3.1: State text by registration source

**Satisfies:** STATE (Admin consent required with the built-in registration; Admin consent required; Google access revoked; Error text hidden).

**Files:** Modify `src/scribe/core/calendar_states.py`, `core/calendar_sign_in.py`, `server/routes/calendar.py` (`_status`), `tests/core/test_calendar_states.py`, `tests/server/test_calendar_routes.py`

**Interfaces (produces):** `SignInStatus.source: Literal["own", "builtin"] = "own"`, set by `_failed(problem, source)`. `_status` uses `state_text(status.failure, status.source)`. `state_text` with `source="builtin"`, exact copy:

- `ADMIN_APPROVAL_NEEDED`: `Administrator approval needed. An administrator of your organisation must approve "Meet Scribe" before it can read your calendar. It asks for these permissions: Calendars.Read, User.Read and offline_access. Ask your IT team to approve it, or connect with your own app registration.`
- `NEEDS_RECONNECT`: `Reconnect needed. Access was revoked, or the sign-in expired. Reconnect to continue.`
- Other states: `STATE_TEXT`.

- [ ] **Step 1: Failing tests:** both sources for both states (built-in admin text holds `"Meet Scribe"`, the three permissions, `IT`, `own app registration`; built-in reconnect text has no `Testing`; own texts equal `STATE_TEXT`). In the routes test, a built-in Microsoft redirect with `AADSTS65001` answers the built-in detail and no `AADSTS`. (The route fixture passes `builtins=fake_builtins()` and calls the core's `begin_sign_in(..., use_own_registration=False)`.)
- [ ] **Step 2:** Run, fail. **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `feat(core): state texts by registration source`.

## Task 3.2: Best-effort Google user cap

**Satisfies:** GOOG (Google reports a recognisable limit error), STATE (Error text hidden).

The loopback listener drops `error_description` today, so the hook cannot see Google's wording. This adds it to the base's extension point.

**Files:** Modify `design.md` (D6: the description is now passed to the hook, in memory only), `core/calendar_types.py`, `core/calendar_states.py`, `core/calendar_sign_in.py`, `providers/_common/loopback.py` (and its docstring), `providers/calendar/base.py`, `providers/calendar/google.py`, `providers/calendar/microsoft.py`, `server/routes/calendar.py`; test fakes (`FakeListener`). Create `tests/providers/calendar/recordings/google/problem_user_cap.json`. Tests: `test_google.py`, `tests/providers/_common/test_loopback.py`, `tests/core/test_calendar_accounts_signin.py`

**Interfaces (produces):**

```python
VendorProblem.USER_CAP_REACHED = "user_cap_reached"      # state_for: UNREACHABLE (passes)
LoopbackResult.error_description: str | None = field(default=None, repr=False)   # first 500 chars
redirect_problem(error, subcode, description: str | None = None)
_classify_redirect_error(error, subcode, description)     # base default ignores description
```

Google recognises `user cap|user limit|maximum number of users|too many users` (case-insensitive) only together with `error == "access_denied"`, on the redirect and in `_classify_error`. Sign-in: for a built-in session it ends `SignInStatus("failed", code="registration_full")`; for own, `sign_in_failed`. `_SIGN_IN_TEXT["registration_full"]` = `Meet Scribe's shared Google registration is full. Use your own app registration to connect.`

- [ ] **Step 1: Failing tests:** recording `{"status": 400, "headers": {}, "body": {"error": "access_denied", "error_description": "google-vendor-text-that-must-not-surface: user cap reached"}}`; `test_a_cap_error_on_redirect_and_token_is_user_cap_reached`; `test_any_other_access_denied_stays_a_cancel` (description `"The user denied"` and None); `test_invalid_grant_is_still_access_revoked`; `test_the_description_is_never_logged` (caplog DEBUG); loopback keeps and truncates the description and keeps it out of `repr`; a built-in Google redirect with a cap description ends `registration_full` with no account.
- [ ] **Step 2:** Run, fail. **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `feat(google): recognise a full shared registration`.

## Task 3.3: Google verified flag

**Satisfies:** GOOG (Google unverified-app warning: the switch).

**Files:** Modify `core/builtin_registrations.py`, `tests/core/test_builtin_registrations.py`

**Interfaces (produces):** `BuiltinRegistrations.warns_unverified(vendor_id: str) -> bool`: True only for `"google"` with a built-in registration and `GOOGLE_VERIFIED` not equal to `"1"` (stripped). The API field follows in 4.1.

- [ ] **Step 1: Failing tests:** unset, `""`, `"0"`, `"true"` warn; `"1"` and `" 1\n"` do not; Microsoft never; Google without values never; the flag is read from the generated module too.
- [ ] **Step 2:** Run, fail. **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `feat(core): add the Google verification switch`.

## Tasks 4.1 + 4.2: API and generated types

One commit: CI fails on a stale `schema.d.ts`, and the changed types need the UI to compile.

**Satisfies:** REG (Default is the built-in registration; the account's registration is recorded and shown), CONF (API and bundle), BUILD (Build with / without the values), RECON (Built-in registration missing).

**Files:** Modify `design.md` (D4: the fields and error code below), `server/routes/calendar.py`, `server/errors.py`, `core/calendar_accounts.py` (`AccountView.registration_source`), `tests/server/test_calendar_routes.py`, `tests/test_calendar_docs.py`, `ui/src/api/schema.d.ts` (generated), `ui/src/calendar/CalendarConnect.tsx`, `ui/src/calendar/test-helpers.ts`, affected UI tests

**Interfaces (produces):**

```python
CalendarVendorInfo.builtin_registration: bool  # services.builtins.for_vendor(id) is not None
CalendarVendorInfo.builtin_warns_unverified: bool  # services.builtins.warns_unverified(id)
SignInStart.use_own_registration: bool = False
AccountInfo.registration_source: Literal["own", "builtin"]
# errors._CODED: (BuiltinRegistrationUnavailable, 409, "builtin_registration_unavailable", None)
```

`test_calendar_docs.py` requires every coded error in the **archived** change's D8. Extend `d8_text()` consumers to also accept codes listed in this change's `design.md`, found with `(ROOT / "openspec" / "changes").glob("**/*add-builtin-calendar-registrations/design.md")` so it still works after archiving.

- [ ] **Step 1: Amend the change folder** (`design.md` D4) and run `openspec validate add-builtin-calendar-registrations --strict`.
- [ ] **Step 2: Failing route tests** (`builtins=fake_builtins()` override):

```python
def test_vendors_say_only_whether_builtin_is_available() -> None: ...
def test_a_builtin_sign_in_connects_and_lists_its_source() -> None:
    ...
    # registration == {"client_id": "", "authority": None, "client_secret": None}


def test_builtin_is_the_default_for_a_request() -> None: ...
def test_builtin_with_values_is_422_invalid_registration() -> None: ...
def test_builtin_unavailable_is_409_on_connect_and_reconnect() -> None: ...
def test_vendor_and_account_lists_hold_no_builtin_value() -> None:
    ...
    # none of the three FAKE_ values in either response body


def test_the_sign_in_response_holds_no_builtin_secret() -> None: ...
def test_the_new_paths_require_the_token() -> None: ...  # 401 without Authorization
```

Update the exact-dict assertions for vendors and accounts. Existing own-registration route tests add `"use_own_registration": True` in the `start` helper.
- [ ] **Step 3:** Run, fail. **Step 4:** Implement the routes.
- [ ] **Step 5:** `pnpm gen:api`. In `CalendarConnect` send `use_own_registration: true` (the form is still own-only until 5.1). Add `registration_source: 'own'` to `account()` and `builtin_warns_unverified: false` to both vendors in `test-helpers.ts`.
- [ ] **Step 6:** `pnpm check` passes; `pnpm gen:api && git diff --exit-code ui/src/api/schema.d.ts` after staging is clean. Commit `feat(api): registration choice and source`.

## Task 4.3: Diagnostics bundle

**Satisfies:** CONF (API and bundle; Logs).

**Files:** Create `tests/diagnostics/test_builtin_values.py`

- [ ] **Step 1: Write the test.** Run a built-in Google sign-in and token refresh with `caplog` at DEBUG, write the records (formatted) to `logs/core.log`, append an INFO line that holds `FAKE_GOOGLE_SECRET`, export with `export_bundle` and the holder's redactor, and assert no member of the zip holds any of the three `FAKE_` values, and that `[redacted]` is present.
- [ ] **Step 2:** Prove it can fail: run once with a fresh `Redactor()` passed to `export_bundle`; it must fail on the secret. Restore.
- [ ] **Step 3:** `pnpm check` passes (no product change is expected; if it fails, fix the leak). Commit `test(diagnostics): built-in values stay out of bundles`.

## Task 5.1: Connect form

**Satisfies:** REG (Default is the built-in registration; Required value missing), BUILD (Build without the values), HELP (Link on the form).

**Files:** Modify `ui/src/calendar/{RegistrationForm.tsx,CalendarConnect.tsx,registration.ts}`, `ui/src/onboarding/CalendarSteps.tsx` (its text says every account uses your own registration), their tests

**Interfaces (produces):**

```ts
// RegistrationForm props
{ vendor; busy; error; ownOpen: boolean; onOwnOpenChange: (open: boolean) => void;
  onSubmit: (choice: { useOwn: boolean; values: Record<string, string> }) => void }
```

`ownOpen` lives in `CalendarConnect` (`useState`, reset to false on vendor change) so 5.3 and 5.3a can open it. `registrationSchema` requires declared-required fields always: it only runs for the own form.

UI copy, exact:
- Built-in view: `Meet Scribe's own registration is used: nothing to set up. Your browser opens to sign in.`, button `Connect {vendor.name}`, the setup guide button, and a `Collapsible` (`lazyMount unmountOnExit`) with trigger `Advanced: use my own app registration` holding today's form and its `Sign in with {vendor.name}` button.
- No built-in: today's form, preceded by `This build has no built-in registration for {vendor.name}. Use your own app registration.`
- Onboarding sentence: `Each account signs in with Meet Scribe's registration, or with your own if you choose.`

- [ ] **Step 1: Failing tests:** built-in vendor shows `Connect Microsoft 365` and no `Application (client) ID` textbox; Connect calls `onSubmit({ useOwn: false, values: {} })`; opening Advanced shows the fields, blank submit shows `Application (client) ID is required.` and calls nothing; filled submit gives `useOwn: true`; no-built-in vendor shows the message and no Connect button; the setup guide button is present in both views; `CalendarConnect` posts `use_own_registration` matching the choice. Rewrite the `registration.test.ts` case that made fields optional.
- [ ] **Step 2:** `pnpm --dir ui test` fails. **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `feat(ui): connect with the built-in registration by default`.

## Task 5.2: Unverified-app confirmation

**Satisfies:** GOOG (Google unverified-app warning).

**Files:** Create `ui/src/calendar/UnverifiedAppDialog.tsx` and its test; modify `CalendarConnect.tsx`. The dialog snippet already exists at `ui/src/components/ui/dialog.tsx`; do not add it again.

**Interfaces:** `UnverifiedAppDialog({ onCancel, onContinue }: { onCancel: () => void; onContinue: () => void })`.

Copy: title `Before you sign in to Google`; body `Google may show "Google hasn't verified this app", because Meet Scribe's registration is not yet verified. Meet Scribe asks only to read your calendar and your name and email address: it cannot change anything. To continue, choose Advanced on that page, then the link to go to Meet Scribe.`; buttons `Cancel`, `Continue`.

It is shown before a built-in connect **and before reconnecting a built-in account**, when the vendor's `builtin_warns_unverified` is true. No request is sent until Continue.

- [ ] **Step 1: Failing tests:** Connect opens the dialog with no POST; Cancel closes it with no POST; Continue POSTs once; `builtin_warns_unverified: false` POSTs at once; an own-registration submit never shows it; Reconnect of a built-in Google account shows it; Reconnect of an own one does not.
- [ ] **Step 2:** Fail. **Step 3:** Implement with a pending action held in `CalendarConnect` state. `AccountList.onReconnect` takes the account instead of its id; if the warning is needed the call resolves after the dialog is answered (Cancel resolves without a request).
- [ ] **Step 4:** `pnpm check` passes. Commit `feat(ui): warn before the unverified Google sign-in`.

## Task 5.3: Account list and failure texts

**Satisfies:** REG (the registration used is shown), STATE (Admin consent required with the built-in registration), RECON (Built-in registration missing), GOOG (recognisable limit error), HELP (Administrator approval needed).

**Files:** Modify `ui/src/calendar/{AccountList.tsx,SignInDialog.tsx,CalendarConnect.tsx}` and tests

**Interfaces (produces):** `AccountList` gains `onUseOwn: (vendorId: string) => void`; `CalendarConnect` implements it (select that vendor, set `ownOpen`, focus stays managed by Chakra). `SignInDialog` gains `onUseOwn?: () => void`. `Launch` becomes `{ url; opened; vendorId: string; builtin: boolean }`.

- Account card: built-in shows `Registration: Meet Scribe's built-in` and no Client ID/Authority/secret lines; own shows `Registration: your own` above today's lines.
- Button `Use my own app registration` on a card whose source is built-in while its vendor has `builtin_registration: false`, and beside the error when Reconnect answers `builtin_registration_unavailable`.
- `SignInDialog`: for `admin_approval_needed` and `reconnect_needed`, show the core's `detail` when present (the fixed UI text is the own-registration one). Add `registration_full` with the text of 3.2 and a `Use my own app registration` button.

- [ ] **Step 1: Failing tests** for each bullet, including: the built-in admin `detail` is what is shown, with the setup guide button beside it.
- [ ] **Step 2:** Fail. **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `feat(ui): show the registration source and its failures`.

## Task 5.3a: "Seeing an error from Google?"

**Satisfies:** GOOG (Help while a built-in Google sign-in waits; Help after a timeout or cancel; Choosing the own registration while waiting).

**Files:** Create `ui/src/calendar/GoogleSignInHelp.tsx`; modify `SignInDialog.tsx`, `queries.ts` (`useCancelSignIn` invalidates `['calendar', 'sign-ins', id]` on success), tests

Shown only when `launch.vendorId === 'google' && launch.builtin`, in states `waiting`, `cancelled`, and `failed` with code `sign_in_timeout`. It is a quiet `Text` block, not an alert: `Seeing an error from Google?` / `Meet Scribe's shared registration may be full or blocked. You can connect with your own app registration instead.` and the `Use my own app registration` button.

Behaviour: the button cancels a waiting session, closes the dialog and calls `onUseOwn`. In this case only, Cancel (and Esc) while waiting cancels and **keeps the dialog open**, so the next poll shows `cancelled` with the help and Close.

- [ ] **Step 1: Failing tests** with a fake core returning a status sequence (`fakeCalendarCore`): `waiting` shows the help; `failed`/`sign_in_timeout` shows it; Cancel sends `DELETE /calendar/sign-ins/s1`, then (status `cancelled`) the help is shown and no account is listed; the own button while waiting sends the DELETE and opens the Google form; no help for Microsoft, for an own Google sign-in, or for `done`; a built-in Google reconnect shows it; other sign-ins still close on Cancel.
- [ ] **Step 2:** Fail. **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `feat(ui): help for a Google sign-in that never returns`.

## Task 5.4: UI check

**Satisfies:** all UI scenarios above.

- [ ] Run `pnpm check`; then `pnpm dev` with no `MEET_SCRIBE_*` set and confirm the form shows the no-built-in message in light and dark. Tick 5.4.

## Task 6.1: Build script

**Satisfies:** BUILD (Build with / without the values; Partial values).

**Files:** Modify `scripts/build_sidecar.py`; Create `tests/scripts/__init__.py`, `tests/scripts/test_build_sidecar.py` (load the script with `importlib.util.spec_from_file_location`, as `tests/test_release_notes.py` does for its script)

**Interfaces (produces):**

```python
def builtin_module_source(env: Mapping[str, str]) -> str | None
    # None when no value is set. Raises SystemExit naming the unset variable(s), never a value,
    # when Google has one of its two. Assignments are written with repr(value.strip()).
def main(env: Mapping[str, str] | None = None) -> None    # None: os.environ
```

`main` writes `ROOT/src/scribe/_builtin_values.py`, adds `--hidden-import scribe._builtin_values` (the import is by name, so PyInstaller cannot find it), and deletes the file in `finally`. With no values it removes any stale file, adds nothing and prints `No built-in registration values: this build offers only your own app registration.` Otherwise it prints which vendors are built in, by name only. The script must not import `scribe` modules that are not needed; repeat the four names and keep them equal to `ENV_NAMES` with a test.

- [ ] **Step 1: Failing tests** (`ROOT` monkeypatched to `tmp_path`, `subprocess.run`, `target_triple` and `shutil.copy2` stubbed, every call passes `env`): full values write the file during the PyInstaller call (read it in the stub) and remove it after; it is removed when PyInstaller raises; none writes nothing and removes a stale file; Google half set raises before PyInstaller; hidden import present only with values; a value with `'`, `"` and `\` round-trips through `exec`; trailing newline stripped; captured output holds no value; the script's names equal `ENV_NAMES`.
- [ ] **Step 2:** Fail. **Step 3:** Implement. **Step 4:** `pnpm check` passes. Commit `build: write built-in values into the frozen core`.

## Task 6.2: Release workflow

**Satisfies:** BUILD (The values MUST NOT be committed; Build with the values).

**Files:** Modify `.github/workflows/release.yml`; Create `tests/test_release_workflow.py`

- [ ] **Step 1: Failing test** (text parsing, no YAML library): split `release.yml` on `\n      - `; exactly the step containing `pnpm build:sidecar` mentions `MEET_SCRIBE_`, with `${{ secrets.MEET_SCRIBE_MS_CLIENT_ID }}`, `${{ secrets.MEET_SCRIBE_GOOGLE_CLIENT_ID }}`, `${{ secrets.MEET_SCRIBE_GOOGLE_CLIENT_SECRET }}` and `${{ vars.MEET_SCRIBE_GOOGLE_VERIFIED }}`; `ci.yml` mentions none.
- [ ] **Step 2:** Fail. **Step 3:** Add `env:` to that step and the three secrets and one variable to the header comment.
- [ ] **Step 4:** `pnpm check` passes. Commit `ci: pass the registrations to the release sidecar build`.

The maintainer adds the GitHub secrets; do not create them. `release.yml` runs only on tags, so the dry run in `tasks.md` 6.2 happens at the next release: note that in the PR.

## Task 6.3: Packaged smoke check

**Satisfies:** BUILD (Build with the values), CONF (API and bundle; Logs).

- [ ] **Step 1:** In one shell, set the three variables to the `FAKE_` values (this overrides any real ones) and run `pnpm build:sidecar`. Check `src/scribe/_builtin_values.py` no longer exists.
- [ ] **Step 2:** Unset the three variables. Write a script in the scratchpad that starts the built binary with `SCRIBE_CORE_TOKEN=smoke` and a temporary `SCRIBE_DATA_DIR`, stdin held open, reads `READY`, GETs `/calendar/vendors`, then closes stdin.
- [ ] **Step 3:** Expected: both vendors `builtin_registration: true`; no `FAKE_` value in the response, stdout, stderr or `logs/`.
- [ ] **Step 4:** Rebuild without values (`pnpm build:sidecar`) so no fake build is left in `src-tauri/binaries/`. Record the output for the PR; tick 6.3.

## Task 7.1: Setup guide

**Satisfies:** HELP (all scenarios), GOOG (help wording), STATE.

**Files:** Modify `docs/calendar-setup.md`, `tests/test_calendar_docs.py`

Headings in this order (the existing test matches headings by their start, so new ones must not begin with "Microsoft", "Google", "Admin consent needed" or the other required names):

`# How to set up an app registration` (intro: the default needs no setup) · `## What leaves the machine` · `## Connect with the built-in registration` · `### Seeing an error from Google?` · `### The unverified-app warning` · `## Advanced: use your own app registration` · `## Microsoft: …` · `## Admin consent needed (Administrator approval needed)` · `## Blocked by Conditional Access` · `## Google: …` · `## Testing vs In production` · `## Reconnecting an account` · `## Could not reach the vendor`

The admin section covers both registrations; the note to the administrator keeps its own-registration wording and gains one sentence for "Meet Scribe". Vendor sections are unchanged in substance. "What leaves the machine" describes both registrations, drops "no shared key", and links `../PRIVACY.md`. The guide must not claim the built-in secret cannot be extracted from the app.

- [ ] **Step 1: Failing tests:** add `"Connect with the built-in registration"`, `"Seeing an error from Google?"` and `"Advanced: use your own app registration"` to the heading checks in order; assert the text holds `needs no setup`, `PRIVACY.md` and `Meet Scribe`, and no `no shared key`.
- [ ] **Step 2:** Fail. **Step 3:** Restructure. **Step 4:** `pnpm check` passes; read through against the spec scenarios. Commit `docs: the default needs no setup`.

## Task 7.2: Privacy policy

**Satisfies:** PRIV (both scenarios).

**Files:** Create `PRIVACY.md`, `tests/test_privacy_policy.py`; modify `README.md`, `src/scribe/core/calendar_links.py`

**Interfaces:** `PRIVACY_URL: Final = "https://github.com/srprasanna/meet-scribe/blob/main/PRIVACY.md"`.

Sections: what is read (event title, time, organiser, attendance response, join link; the calendar list; the account's name and address) · where it is kept (only on the device) · nothing is written to a calendar · permissions · what Microsoft and Google receive, under the built-in or your own registration · no Meet Scribe server · removing data and revoking access (remove the account; the Microsoft and Google account permission pages) · retention · contact (GitHub issues). No claim that the embedded secret is secret; no email address.

- [ ] **Step 1: Failing tests:** every scope of `MICROSOFT.sign_in.scopes` and `GOOGLE.sign_in.scopes` appears in the policy (quoted in backticks), and the policy's permissions section lists no other backticked `*.Read`, `*.ReadWrite` or `googleapis.com/auth/*` value; it contains `no Meet Scribe server`, `never written`/`Nothing is written`, `revoke`; README and the guide link it; `PRIVACY_URL` ends `/blob/main/PRIVACY.md`.
- [ ] **Step 2:** Fail. **Step 3:** Write. **Step 4:** `pnpm check` passes. Commit `docs: add the privacy policy`.

## Task 8.1: Full verification

- [ ] Run `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`, `pnpm gen:api && git diff --exit-code ui/src/api/schema.d.ts`, `pnpm check`. Keep the output for the PR.

## Task 8.2: Manual checks

**Satisfies:** STATE, GOOG, RECON with real vendors.

- [ ] Add a section to `docs/calendar-manual-test.md` with a result table: personal Microsoft; a work tenant (admin consent); Google built-in (warning, waiting-time help, what Google shows at the user cap and whether it redirects); own registration for each vendor; reconnect of each. A person with real registrations runs it; leave rows empty until run. If Google's cap wording differs from 3.2, update the pattern, the recording and design.md.

## Task 8.3: Close

- [ ] `openspec validate add-builtin-calendar-registrations --strict` passes.
- [ ] `superpowers:verification-before-completion` evidence in the PR.
- [ ] After merge: `openspec archive add-builtin-calendar-registrations`, and change the `calendar-accounts` Purpose line (it says "with their own app registrations").
