# Proposal

## Why

Today every user must register their own app with Microsoft Entra or Google Cloud before connecting a calendar (`docs/calendar-setup.md`). That is the largest barrier to first use, and impossible for people whose organisation blocks app registration. The archived `add-calendar-and-reminders` change left a hook for this (`default_registration`, `registration_source`); this change fills it with Meet Scribe's own registrations.

## What Changes

- Connecting a Microsoft or Google account uses **Meet Scribe's built-in registration by default**: Microsoft with the built-in client ID and authority `common` (work, school and personal accounts); Google with the built-in client ID and client secret.
- **Advanced, per account:** "use my own app registration" keeps today's bring-your-own flow. The choice is explicit; blank own values no longer silently fall back to the built-in registration.
- Existing accounts keep the registration they were connected with; `registration_source` (`own` or `builtin`) records it. A reconnect uses the same source.
- Built-in values come from `MEET_SCRIBE_MS_CLIENT_ID`, `MEET_SCRIBE_GOOGLE_CLIENT_ID` and `MEET_SCRIBE_GOOGLE_CLIENT_SECRET`: written into the frozen core by `scripts/build_sidecar.py`, read from the same variables in development, supplied to CI from GitHub Actions secrets, never committed. A build without them offers only bring-your-own, with a clear message.
- Built-in values are not stored in the vault or database and never appear in logs, the API or diagnostics bundles; the built-in Google secret is registered with the logging redactor like other secrets.
- New clear states for what the built-in registration cannot fix: a work tenant needing admin consent (names the app and permissions, suggests IT or an own registration), Google's unverified-app warning, and help for Google's user cap or other browser errors (shown while a built-in Google sign-in waits, since Google may not redirect back).
- `docs/calendar-setup.md`: the default needs no setup; the own-registration steps move to an advanced section.
- New `PRIVACY.md` (calendar data read, that it stays on the device, what is sent to Microsoft and Google), needed for Google verification and the Entra app's privacy URL.

Not in scope: Microsoft publisher verification, the Google verification submission itself, shared registrations for other vendors.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `calendar-accounts`: registration choice (built-in default, own as advanced), where built-in values come from and how they are kept confidential, new failure states, per-registration reconnect, setup help and privacy policy.

## Impact

- `src/scribe/core/registry.py` (`registration_for` takes an explicit choice), `calendar_accounts.py`, `calendar_account_writes.py`, `providers/calendar/base.py` (token refresh must resolve built-in values at use time, since the account row no longer carries them), `microsoft.py`, `google.py` (new error classification), a new `scribe/core/builtin_registrations.py` loader and the generated module written by the build script.
- `src/scribe/server` calendar routes and pydantic models (vendor info: built-in availability; connect request: registration choice; account info: source), then `pnpm gen:api`.
- `ui/src/calendar/` (RegistrationForm, CalendarConnect, AccountList states), tests.
- `scripts/build_sidecar.py`, `.github/workflows/*.yml` (secrets passed to the sidecar build), `.gitignore`.
- `docs/calendar-setup.md`, new `PRIVACY.md`, README link.
- Database: none. `registration_source` exists already; for built-in accounts `client_id` is stored as an empty string (see design D2), so no migration.
