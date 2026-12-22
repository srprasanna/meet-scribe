# Tasks

Plan file: `docs/plans/2026-12-21-add-builtin-calendar-registrations.md` (written with `superpowers:writing-plans`). Each task is test-first; verify with `uv run pytest <path>` / `pnpm check` as named.

## 1. Built-in registration holder

- [x] 1.1 Add `scribe/core/builtin_registrations.py`: `load()` reading `scribe/_builtin_values.py` else the environment; a vendor has a registration only when all its values are non-blank; Microsoft authority fixed to `common`; no `repr`/serialisation of values; Google secret added to `REDACTOR`. Verify: `tests/core/test_builtin_registrations.py` (full, partial, none, blank, env vs generated module, `repr` and `str` of the holder contain no value, secret redacted from a log line).
- [x] 1.2 Replace `OAuthSignIn.default_registration` with `builtin: bool`; set it on the Microsoft and Google declarations; update registry validation. Verify: `tests/core/test_registry*.py` and the calendar contract suites still pass.

## 2. Registration choice and storage

- [x] 2.1 Change `registration_for` to the explicit choice (D3), raising `MissingRegistration` for own, `BuiltinRegistrationUnavailable` for built-in without values; rewrite `tests/core/test_registration_for.py`. Verify: blank own values never select built-in; built-in unavailable names the vendor, not a value.
- [x] 2.2 `AccountWriter.add/replace` store `client_id=""`, `authority=None`, no client secret for `builtin` sessions (D2). Verify: `tests/core/test_calendar_account_writes.py` row and fake vault hold no built-in value; own accounts unchanged; a failed vault write leaves nothing.
- [x] 2.3 `CalendarProviderBase.__registration` resolves built-in values from the holder at use time; add `BuiltinRegistrationMissing` handling to `needsReconnect` with its text. Verify: provider contract test for a refresh of a built-in account (Microsoft and Google, recorded responses, fake holder), and one for the holder returning none.
- [x] 2.4 `reconnect` uses the account's source (D3); built-in missing offers own registration and changes nothing. Verify: tests in `tests/core/test_calendar_accounts_manage.py` for each reconnect scenario of the spec.

## 3. Failure states

- [x] 3.1 Admin-consent text by registration source (names "Meet Scribe", the three permissions, IT/own-registration suggestion for built-in). Verify: state tests for both sources, vendor text never present.
- [x] 3.2 Best-effort Google `USER_CAP_REACHED` classification in `google.py`/base (redirect and token paths; other `access_denied` stays a cancel) and its state text; `invalid_grant` text by source. Nothing else depends on it. Verify: contract tests with recorded responses for a recognisable cap error, a plain cancel and invalid_grant; the vendor's description is not logged at INFO.
- [x] 3.3 Build constant `GOOGLE_BUILTIN_VERIFIED` read from the generated module / `MEET_SCRIBE_GOOGLE_VERIFIED`; exposed to the UI only as a boolean on the vendor info. Verify: holder test.

## 4. API

- [x] 4.1 Vendor info `builtin_registration` reflects the holder; connect request gains `use_own_registration`; account info gains `registration_source`; built-in request carrying registration values is a 422. Verify: `tests/server/test_calendar_routes.py`; vendor list and account list responses contain no built-in value (assert against a known fake value); token required on the new paths.
- [x] 4.2 Run `pnpm gen:api` and commit `ui/src/api/schema.d.ts`. Verify: `pnpm gen:api && git diff --exit-code ui/src/api/schema.d.ts`.
- [x] 4.3 Diagnostics bundle: add a test that builds a bundle with the holder loaded and asserts no built-in value appears. Verify: `tests/diagnostics/`.

## 5. UI (Chakra, TanStack Query, per CLAUDE.md)

- [x] 5.1 `RegistrationForm`/`CalendarConnect`: default single Connect with advanced "use my own app registration" disclosure; no-built-in message; sends `use_own_registration`. Verify: Vitest with `renderWithProviders`, queried by role and label, core mocked at `queries.ts`.
- [x] 5.2 Google built-in unverified-app confirmation dialog (Chakra dialog snippet via the CLI), skipped when the vendor info says verified. Verify: Vitest for Cancel, Continue, skipped.
- [x] 5.3 `AccountList`: show registration source; states for admin approval (built-in text), built-in missing, and the best-effort cap-reached state with its own-registration action.
- [x] 5.3a Google "Seeing an error from Google?" help for a built-in sign-in: shown while it waits and after it times out or is cancelled, with "use my own app registration" (cancels the waiting sign-in, then opens the advanced form) and Cancel; not shown for Microsoft or own registrations. Verify: Vitest with a fake sign-in status sequence (`waiting`, `failed` with `sign_in_timeout`, `cancelled`), the cancel call asserted on the fake core client, no account added; light and dark use semantic tokens only.
- [x] 5.4 `pnpm check` passes (oxlint, tsc, Vitest).

## 6. Build and CI

- [x] 6.1 `scripts/build_sidecar.py`: read the variables, write `src/scribe/_builtin_values.py` before PyInstaller, delete in `finally`, fail on a partly set vendor, never print values; add the file to `.gitignore`. Verify: `tests/scripts/test_build_sidecar.py` for the write/clean/partial/none paths with PyInstaller stubbed.
- [x] 6.2 Release workflow passes the three secrets to the sidecar build step only. Verify: workflow diff review; a release dry run on a branch shows the build message about built-in registrations and no value in the log (GitHub masks secrets; check anyway). Release dry run happens at the next tag; not yet done.
- [x] 6.3 A packaged-build smoke check: build locally with fake values, start the core, `GET` the vendor list shows `builtin_registration: true`, and grep the response and log for the fake values finds none. Verify: command output recorded in the PR.

## 7. Docs

- [x] 7.1 Restructure `docs/calendar-setup.md` per D8 (default needs no setup; states, including "Seeing an error from Google?" with the steps to use an own registration; Advanced section keeps the own-registration steps; "What leaves the machine" updated). Verify: read-through against the spec scenarios; links resolve.
- [x] 7.2 Add `PRIVACY.md` and link it from README and the setup guide; add the stable URL constant in `calendar_links.py`. Verify: the policy lists every permission in the spec and matches `microsoft.py`/`google.py` scopes (a test compares the scopes quoted in `PRIVACY.md` to the declarations).

## 8. Verification

- [x] 8.1 `uv run ruff check`, `ruff format --check`, `pyright`, `uv run pytest` (default markers), `cargo` checks untouched, `pnpm check`.
- [x] 8.2 Manual (documented in `docs/calendar-manual-test.md`, not CI): personal Microsoft, a work Microsoft tenant (admin consent), Google built-in (the warning, the waiting-time help, and, if the cap can be reached, what Google shows and whether it redirects, recorded into the design and the contract fixtures), own registration still works, reconnect of each.
- [x] 8.3 `openspec validate add-builtin-calendar-registrations --strict` passes; `superpowers:verification-before-completion` evidence in the PR.

## Workflow follow-up

- Archive with `openspec archive add-builtin-calendar-registrations`; update the `calendar-accounts` Purpose line ("with their own app registrations") when syncing, since deltas cannot change it.
