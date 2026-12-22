# Design

## Context

`add-calendar-and-reminders` D3 left `OAuthSignIn.default_registration` (always `None`), `registry.registration_for(vendor, own)` (own values if complete, else the default, else `MissingRegistration`) and the `registration_source` column (`own`/`builtin`) on the account row. Three things in the current code do not fit "built-in values are never stored":

1. `AccountWriter.add/replace` writes `client_id`/`authority` from the session's registration into the row, so a built-in account would store the built-in client ID.
2. `CalendarProviderBase.__registration(account)` rebuilds the registration for token refresh from the row and the vault's client secret, so a built-in account would have no secret to refresh with.
3. `registration_for` chooses built-in implicitly when own values are blank; the request wants an explicit per-account choice.

See proposal.md for scope and motivation.

## Goals / Non-Goals

**Goals:** one explicit registration choice per account; built-in values resolved at use time from a single holder, never persisted or serialised; clear states for built-in-only failures.

**Non-Goals:** publisher verification, the Google verification submission, shared registrations for other vendors, switching an existing account's registration in place (the user connects again).

## Decisions

### D1. A `BuiltinRegistrations` holder in the core, filled from the build or the environment

New `scribe/core/builtin_registrations.py`: `BuiltinRegistrations.load()` returns an object with `for_vendor(vendor_id) -> Registration | None`. Values come from the generated module `scribe/_builtin_values.py` if present (written by the build script, not committed, listed in `.gitignore`), else from `os.environ`. A vendor's registration exists only if all its values are non-blank (Microsoft: `MEET_SCRIBE_MS_CLIENT_ID`, authority fixed to `common`; Google: client ID and secret). The `Registration` type already hides values from `repr`; the holder has no `__repr__` or serialisation of values either, and on load adds the Google secret to the logging redactor (`REDACTOR.add_secret`) as the vault does. The client ID is not secret but is kept out of logs and the API anyway, for one rule that is easy to test. The one exception is the vendor's sign-in address returned by the sign-in and reconnect routes, which OAuth requires to carry the client ID.

*Alternative: env vars only, read at run time.* Rejected: an installed app has no such environment. *Alternative: ship a config file beside the binary.* Rejected: it is editable and readable; the frozen core is the same exposure a native app cannot avoid, but a plain file invites copying.

*Honest limit:* a desktop app's embedded client secret can be extracted from the binary. Google treats installed-app secrets as non-confidential and it is not a user's credential; the rules above protect against leaking it through the app's own surfaces, not against a determined reader of the binary. `PRIVACY.md` and the setup guide must not claim otherwise.

The vendor declaration keeps `default_registration` out of the module-level constant (it would put values in a frozen dataclass that is logged and inspected). Instead `OAuthSignIn` gains `builtin: bool` (the vendor *has a built-in design*, e.g. Microsoft authority `common`), and the holder supplies values. `default_registration` is removed (nothing sets it). The change to `VendorDeclaration` is in the base layer, not per vendor: vendor modules declare only `builtin=True`.

### D2. Built-in accounts store no registration values

For `registration_source == "builtin"` the row stores `client_id = ""` and `authority = None`, and the vault holds no client secret. No migration: the columns exist and `client_id` is `NOT NULL` text, so `""` is valid. A CHECK is not added (SQLite batch rebuild for little gain); the writer and a test enforce it.

At use time `CalendarProviderBase.__registration(account)` branches on `registration_source`: `own` as today; `builtin` asks the injected `BuiltinRegistrations` for the vendor. If none (a build without values, a restored backup from another build), the call raises a new `BuiltinRegistrationMissing`, mapped to state `needsReconnect` with the text from the "built-in registration missing" scenario. The account's tokens and meetings are kept.

A restored backup's row and the vault (which the restore does not replace) can disagree about an account's registration. After a restore the account is set to `needsReconnect` when a built-in row has a client secret in the vault (its tokens belong to an own registration), or an own row has none although its vendor declares one required. Nothing is removed from the vault. The restore check is skipped when the store is locked or missing, so the base class also refuses, at the next refresh, an own registration lacking a required value: `ACCESS_REVOKED`, with nothing sent. A store that cannot be read at that point fails as before.

*Alternative: store the built-in client ID in the row.* Rejected: it breaks "not stored", and a rotated client ID would leave stale rows. Resolving at use time also lets a new build change the built-in client.

### D3. Explicit choice replaces the fallback

`registration_for(vendor, own, use_own: bool, builtin)`: if `use_own`, require the declared required fields and never fall back (`MissingRegistration` names missing ones); else return the holder's registration, or raise `BuiltinRegistrationUnavailable` when the holder has none. `reconnect` passes `use_own=(source == "own")` and the stored values. The existing tests of the fallback in `tests/core/test_registration_for.py` change accordingly.

### D4. API

`CalendarVendorInfo.builtin_registration: bool` already exists and keeps its meaning, now true only when this build has the values. `CalendarVendorInfo.builtin_warns_unverified: bool` says whether a built-in sign-in may show Google's unverified-app warning (D6). The connect request gains `use_own_registration: bool = False` (default builtin). `AccountInfo` gains `registration_source` (`own`/`builtin`; the existing masked registration info continues for own accounts; empty for built-in). A built-in request with registration values in it is a 422 (`invalid_registration`) rather than ignored, so values are never silently dropped. Asking for a built-in registration the build does not have, on connect or reconnect, is a 409 (`builtin_registration_unavailable`). `pnpm gen:api` regenerates `schema.d.ts`.

### D5. UI

`RegistrationForm`: when the vendor offers a built-in registration, the default view is a single "Connect" button with a short note and the setup link; an "Advanced: use my own app registration" disclosure (Chakra `Collapsible`) shows today's fields. When a vendor offers no built-in registration, the form shows today's fields with a message that this build has no built-in registration. For Google built-in, a confirmation dialog (Chakra dialog snippet) explains the unverified-app warning before the browser opens, with Cancel/Continue. Account rows show the registration source. TanStack Query mutation/keys unchanged.

### D6. Vendor error mapping

Base class gains a `VendorProblem` member `USER_CAP_REACHED` (Google, best effort only, see below) and keeps `ADMIN_CONSENT_REQUIRED`. The state text is built by the core from the problem plus the account's `registration_source`, never from vendor text.

- Admin consent: unchanged detection (AADSTS65001/90094); text differs by source (D6 of the spec).
- Google user cap: Google most likely shows the cap as an error page in the browser and never redirects back, so the app cannot rely on detecting it. The behaviour is therefore driven by what the app can observe: the built-in Google sign-in is waiting. The sign-in status already reports `waiting`, `cancelled` and `failed` with code `sign_in_timeout` (and the session is for a known vendor and registration source), so the UI shows the help ("Seeing an error from Google?": the shared registration may be full or blocked; buttons "use my own app registration" and Cancel) whenever a built-in Google sign-in is `waiting`, and again when it ends `cancelled` or as `failed` with `sign_in_timeout`. No new core state is needed. "Use my own app registration" calls cancel on the waiting session (the existing cancel closes the loopback listener), then opens the advanced form; no account is added by any of these paths.
- `USER_CAP_REACHED` stays as best effort: if Google does redirect with `access_denied` and a description that matches a small set of cap wordings, the hook returns it and the sign-in ends with a "shared registration is full" state offering the own registration. Any other `access_denied` stays a cancel, so a wrong match cannot lose an account, and no requirement or UI path needs this to fire. For this, the loopback listener keeps the first 500 characters of the redirect's `error_description` and the base passes them to the redirect hook (`_classify_redirect_error`), in memory only: never logged, stored or shown.
- Rejected registration: a token refresh answered with the OAuth error `invalid_client` or `unauthorized_client` (the client was deleted, or its secret rotated or expired) means the account cannot continue on its sign-in. The base class maps it to `ACCESS_REVOKED`, so the account shows `needsReconnect` with the existing reconnect texts, keeping its tokens and meetings. Only a refresh, and only when the vendor's classifier found nothing more specific; `invalid_request` is not included. A code exchange at sign-in is classified as before.
- Failed built-in sign-in: a `sign_in_failed` of a built-in sign-in cannot be fixed by checking registration values, so it says "Could not sign in with Meet Scribe's registration. Try again, or use your own app registration." and offers the own registration. The sign-in status carries the registration source for this. A reconnect that answers `missing_registration` offers the own registration too.
- Unverified-app warning: not an error code; Google shows it before redirecting. The app cannot detect it, so it warns in advance (D5) for the built-in Google registration. Once the registration is verified, a build constant `GOOGLE_BUILTIN_VERIFIED` (default false, set in the generated values module via `MEET_SCRIBE_GOOGLE_VERIFIED=1`) turns the warning off, so the verification step needs no code change.

### D7. Build and CI

`scripts/build_sidecar.py` reads the three variables, writes `src/scribe/_builtin_values.py` (a few assignments) before PyInstaller runs, and always deletes it afterwards (`try/finally`), so a later development run cannot pick up a stale file. The PyInstaller invocation includes it as a normal module. If none of the variables is set the file is not written and the script prints that the build offers bring-your-own only; if some but not all of a vendor's are set it fails the build, since that is almost certainly a CI misconfiguration. The release workflow passes the variables from GitHub Actions secrets of the same names to the sidecar build step only. CI test jobs do not get them: tests use fakes. The script never prints the values.

*Alternative: PyInstaller `--runtime-hook` or string replacement in the binary.* Rejected: more moving parts than a generated module with the same exposure.

### D8. Docs

`docs/calendar-setup.md` is restructured: intro says the default needs no setup; "Connect with the built-in registration" covers the states users may meet (admin approval, Google's unverified-app warning, and "Seeing an error from Google?": the shared registration may be full or blocked, with the steps to use their own); everything that exists today moves under "Advanced: use your own app registration", unchanged in substance. The "What leaves the machine" section is changed to describe both registrations and links to `PRIVACY.md`. `PRIVACY.md` at the repository root is written for both audiences (users, and Google/Entra reviewers): data read, local-only storage, nothing written, permissions, what each vendor receives, no Meet Scribe server, revocation and removal, retention, contact via GitHub issues. `calendar_links.py` gets a `PRIVACY_URL` for use in the registrations' console fields documentation.

## Risks / Trade-offs

- **Embedded secret can be extracted from the binary** → inherent to installed apps; Google accepts it; mitigated by never persisting or logging it and by documenting the limit (D1). A leaked secret is rotated by the owner and shipped in the next build; old builds then get `invalid_client`: a connected account's refresh shows `needsReconnect`, and a new sign-in says it could not sign in with Meet Scribe's registration and offers the own one (D6). Accounts marked this way stay marked after the app update until each user reconnects.
- **Google unverified-app limit (100 users) and warning screen until verification** → the confirm dialog (D5), the waiting-time help (D6) and the own-registration escape hatch; `GOOGLE_BUILTIN_VERIFIED` flips the warning off after verification.
- **Work tenants often block user consent to a multi-tenant, unverified-publisher app** → the admin-approval state names the app and permissions; own registration remains.
- **Google probably shows the cap as a browser error page and never redirects back** → the app does not depend on detecting it: help is shown while the sign-in waits and after a timeout or cancel (D6); the best-effort classifier is a bonus.
- **Waiting-time help is shown to every built-in Google user, not only those who hit the cap** → it is a collapsed, low-key prompt, not an error, and disappears when the sign-in finishes.
- **Behaviour change: blank own values no longer fall back** → today no build has a default, so no user relied on it.
- **Backups restored across builds** may hold built-in accounts on a build with no values → `BuiltinRegistrationMissing` state (D2).

## Migration Plan

No schema change. Existing accounts all have `registration_source = "own"` (no build had a default) and keep working. Rollout order: merge, add the three GitHub Actions secrets, build a release. To roll back, ship a build without the values: built-in accounts show the "missing" state and can reconnect with an own registration; own accounts are unaffected.

## Open Questions

- What Google actually shows (page, and whether it ever redirects) when the user cap is reached; observed during manual testing (task 8.2). It can only affect the best-effort classifier and the help's wording, not the specs or the task breakdown.
