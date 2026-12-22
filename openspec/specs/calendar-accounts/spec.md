# calendar-accounts Specification

## Purpose

Lets the user connect Microsoft 365 and Google calendar accounts read-only, signing in with Meet Scribe's built-in app registration or their own, and choose which calendars are watched.

## Requirements

### Requirement: Accounts are connected per vendor, several at once
The system SHALL let the user connect any number of accounts of each calendar vendor, including several of the same vendor. Each account is identified by the vendor and the account's own sign-in address, and the same account MUST NOT be connected twice.

#### Scenario: Two accounts of one vendor
- **WHEN** the user has connected a work Microsoft account and then connects a second Microsoft account
- **THEN** both are listed, each with its vendor and address

#### Scenario: Same account again
- **WHEN** the user signs in with an account that is already connected
- **THEN** no second account is created
- **AND** the existing account is signed in again and its previous failure state is cleared

### Requirement: Each account signs in with an app registration, built in by default
The system SHALL sign in each account with one app registration chosen when it is connected: Meet Scribe's built-in one (the default) or the user's own ("use my own app registration"). For an own registration it asks for the vendor's declared values (Microsoft: client ID and authority; Google: client ID and client secret) and keeps the client secret only in the credential vault. The registration an account uses MUST be recorded and shown. Blank own values MUST NOT select the built-in one.

#### Scenario: Default is the built-in registration
- **WHEN** the user connects a Microsoft or Google account and does not ask for their own registration
- **THEN** sign-in uses Meet Scribe's built-in registration and the user is asked for no registration value

#### Scenario: Built-in Microsoft authority
- **WHEN** a Microsoft account signs in with the built-in registration
- **THEN** sign-in uses the authority "common"

#### Scenario: Microsoft registration
- **WHEN** the user chooses "use my own app registration" and gives a Microsoft client ID and the authority "common"
- **THEN** sign-in uses that client ID and that authority, and the account is recorded as using its own registration

#### Scenario: Specific tenant
- **WHEN** the user chooses their own registration and gives a tenant as the authority
- **THEN** sign-in is limited to that tenant

#### Scenario: Google client secret
- **WHEN** the user connects a Google account with their own registration
- **THEN** the client secret is stored only in the credential vault and shown only masked afterwards

#### Scenario: Required value missing
- **WHEN** the user chooses their own registration and starts sign-in without a required value
- **THEN** nothing is sent and the missing value is identified, and the built-in registration is not used instead

#### Scenario: Existing accounts keep their registration
- **WHEN** the app is updated and an account that was connected with an own registration is used
- **THEN** it keeps signing in and syncing with that registration

#### Scenario: Credential store fails
- **WHEN** the client secret or a token cannot be stored
- **THEN** the account is not shown as connected and none of the values from that attempt are kept

### Requirement: Sign-in uses the system browser and a loopback address
The system SHALL sign in with the authorization code flow with PKCE. It SHALL open the vendor's sign-in page in the user's system browser and receive the result on a loopback address (127.0.0.1) with a random port that is open only until the sign-in ends. A result whose state value does not match the one sent MUST be refused.

#### Scenario: Sign-in on Windows
- **WHEN** the user starts sign-in on Windows
- **THEN** the sign-in page opens in the default browser
- **AND** when the user finishes, the browser shows a short page saying they can return to the app

#### Scenario: Sign-in on Linux
- **WHEN** the user starts sign-in on a Linux desktop
- **THEN** the sign-in page opens through the desktop's default-browser mechanism

#### Scenario: No browser can be opened
- **WHEN** the system browser cannot be opened
- **THEN** the app shows the sign-in address for the user to open by hand, and keeps waiting

#### Scenario: Wrong state value
- **WHEN** a request reaches the loopback address with a state value that was not sent
- **THEN** it is refused and the sign-in keeps waiting

#### Scenario: User gives up or does not finish
- **WHEN** the user cancels, or no result arrives within 10 minutes
- **THEN** the loopback address is closed and no account is added

#### Scenario: Consent refused in the browser
- **WHEN** the user declines the permissions at the vendor
- **THEN** the app says that sign-in was cancelled and no account is added

### Requirement: Only read-only permissions are requested
The system SHALL request only read access to calendars and the account's name and address: for Microsoft `Calendars.Read`, `User.Read` and `offline_access`; for Google `calendar.readonly`, `openid` and `email`. Nothing MUST ever be written to a calendar.

#### Scenario: Permissions asked
- **WHEN** sign-in starts
- **THEN** the request names exactly those permissions for the vendor

#### Scenario: Vendor offers write access
- **WHEN** any request to a calendar would create, change, delete or answer an event
- **THEN** the system does not send it

### Requirement: Sign-in and token failures are shown as clear states
The system SHALL show each sign-in or token failure as a state with a plain explanation and next step, never the vendor's raw error text. Microsoft AADSTS65001 and AADSTS90094 MUST show "administrator approval needed" and name the permissions the app asks for; with the built-in registration they also name "Meet Scribe" and suggest asking IT or using an own registration. AADSTS53003 MUST show "blocked by Conditional Access". Google `invalid_grant` MUST show "reconnect needed".

#### Scenario: Admin consent required with the built-in registration
- **WHEN** Microsoft reports AADSTS65001 or AADSTS90094 for an account or sign-in using the built-in registration
- **THEN** the state says an administrator must approve "Meet Scribe" and names Calendars.Read, User.Read and offline_access
- **AND** it suggests asking IT to approve it, or connecting with the user's own app registration

#### Scenario: Admin consent required
- **WHEN** Microsoft reports AADSTS65001 or AADSTS90094 for an account using its own registration
- **THEN** the state says an administrator must approve the app and names Calendars.Read, User.Read and offline_access

#### Scenario: Conditional Access
- **WHEN** Microsoft reports AADSTS53003
- **THEN** the state says that the organisation's Conditional Access policy blocks the sign-in

#### Scenario: Google access revoked
- **WHEN** Google answers a token request with invalid_grant
- **THEN** the account is shown as needing a reconnect and its meetings are kept
- **AND** the text says access was revoked, and for an account with its own registration that the app may be in Testing mode, where Google ends sign-ins after 7 days

#### Scenario: Token refresh rejects the app registration
- **WHEN** Microsoft or Google answers a token refresh with invalid_client or unauthorized_client
- **THEN** the account is shown as needing a reconnect, and its meetings and tokens are kept
- **AND** a code exchange at sign-in that is answered this way still ends as a failed sign-in

#### Scenario: Own registration incomplete at a token refresh
- **WHEN** a token refresh is due for an account using its own registration, and a value its vendor declares required is not stored
- **THEN** the account is shown as needing a reconnect and nothing is sent to the vendor
- **AND** a credential store that cannot be read does not change the account's state this way

#### Scenario: Failed sign-in with the built-in registration
- **WHEN** a sign-in or reconnect with the built-in registration fails with no more specific state
- **THEN** it says "Could not sign in with Meet Scribe's registration. Try again, or use your own app registration."
- **AND** it offers "use my own app registration"

#### Scenario: Network unavailable
- **WHEN** the vendor cannot be reached
- **THEN** the state is "could not reach the vendor", distinct from rejected access, and the account keeps its tokens

#### Scenario: Error text hidden
- **WHEN** a vendor returns an error description
- **THEN** it is not shown or logged at INFO or above

### Requirement: Accounts are listed with their state
The system SHALL list every connected account with its vendor, address, state (working, needs reconnect, administrator approval needed, blocked, or unreachable) and time of the last successful sync.

#### Scenario: List
- **WHEN** the user opens calendar settings
- **THEN** each account is shown with its state and last sync time

#### Scenario: No accounts
- **WHEN** no account is connected
- **THEN** the list says so and offers to connect one

### Requirement: An account can be reconnected
The system SHALL let the user sign in again to an account that needs it, keeping its watched calendars, rules and past meetings. The reconnect MUST use the registration the account was connected with (built-in, or its own values), without asking for the built-in one. A sign-in as a different address MUST NOT replace the account.

#### Scenario: Reconnect succeeds
- **WHEN** the user reconnects an account that needed it
- **THEN** it is shown as working and the next sync runs at once

#### Scenario: Built-in account reconnects
- **WHEN** the user reconnects an account that uses the built-in registration
- **THEN** no registration value is asked for

#### Scenario: Built-in registration missing from this build
- **WHEN** the user reconnects an account that uses the built-in registration, and this build has no built-in registration for the vendor
- **THEN** the app says so and offers to connect again with the user's own registration; nothing is changed

#### Scenario: Own registration values missing
- **WHEN** the user reconnects an account whose required registration values are not all stored
- **THEN** the app says so and offers "use my own app registration"; nothing is changed

#### Scenario: Restored backup and vault disagree about the registration
- **WHEN** a backup is restored and an account using the built-in registration has a client secret in the vault, or an account using its own registration has no client secret in the vault although its vendor requires one
- **THEN** the account is shown as needing a reconnect, and its meetings and tokens are kept

#### Scenario: Different address
- **WHEN** the user reconnects and signs in as another address
- **THEN** the app says it is a different account and changes nothing

### Requirement: An account can be removed
The system SHALL let the user remove an account. Removal MUST delete its tokens and client secret from the credential vault, its settings, and its meetings from the local agenda, and MUST NOT touch the calendar itself. Meetings also seen through another account stay.

#### Scenario: Removing
- **WHEN** the user removes an account
- **THEN** it is no longer listed, its vault entries are gone, and meetings only it supplied disappear from the agenda

#### Scenario: Removal fails
- **WHEN** a secret cannot be deleted from the credential store
- **THEN** the user is told and the account is still shown, so that removing again finishes the job

#### Scenario: Pending reminders
- **WHEN** an account is removed
- **THEN** reminders for meetings only it supplied are not shown

### Requirement: The user chooses which calendars are watched
The system SHALL list the calendars of each connected account and let the user choose which are watched. The account's primary calendar MUST be watched until the user changes it. Only watched calendars are synced and reminded.

#### Scenario: Default
- **WHEN** an account is first connected
- **THEN** only its primary calendar is watched

#### Scenario: Watching another calendar
- **WHEN** the user turns on a shared calendar
- **THEN** its meetings appear in the agenda after the next sync, which starts at once

#### Scenario: Unwatching
- **WHEN** the user turns off a calendar
- **THEN** its meetings that no other watched calendar supplies leave the agenda

#### Scenario: Calendar list cannot be read
- **WHEN** the vendor cannot be reached while listing calendars
- **THEN** the user is told, and the previous choices are kept

#### Scenario: A watched calendar disappears
- **WHEN** a watched calendar no longer exists at the vendor
- **THEN** it is dropped from the watched list and the user is told in the account's state

### Requirement: Setup help is one click away
The system SHALL link from the account settings, from the sign-in form and from the administrator-approval and reconnect states to the repository's calendar setup guide, which says that the built-in registration needs no setup and covers, for an own registration, app registration for each vendor, the administrator-consent case, and Google's Testing and In production modes. The link opens in the system browser.

#### Scenario: Link on the form
- **WHEN** the user opens the form to connect an account
- **THEN** a link to the setup guide is shown

#### Scenario: Administrator approval needed
- **WHEN** an account or sign-in shows that an administrator must approve the app
- **THEN** the same link is shown next to the explanation

#### Scenario: Link cannot be opened
- **WHEN** the system browser cannot be opened
- **THEN** the address is shown for the user to copy

### Requirement: The built-in registration comes from the build, not the repository
The system SHALL take the built-in values from the environment variables `MEET_SCRIBE_MS_CLIENT_ID`, `MEET_SCRIBE_GOOGLE_CLIENT_ID` and `MEET_SCRIBE_GOOGLE_CLIENT_SECRET`: at build time for an installed app, and when the core runs from source, from the same variables at run time. A vendor is offered a built-in registration only when all of its values are set and non-blank. The values MUST NOT be committed to the repository.

#### Scenario: Build with the values
- **WHEN** the app is built with all three variables set
- **THEN** both vendors offer the built-in registration as the default

#### Scenario: Build without the values
- **WHEN** a build has no values for a vendor
- **THEN** that vendor offers only the own registration, and the form says that this build has no built-in registration

#### Scenario: Partial values
- **WHEN** only some of a vendor's values are set
- **THEN** that vendor is treated as having no built-in registration

#### Scenario: Development
- **WHEN** the core runs from source with the variables set in the environment
- **THEN** the built-in registration is offered without a build

### Requirement: Built-in registration values stay confidential
The system SHALL NOT store the built-in values in the credential vault or the database, and MUST NOT write them to a log, return them in an API response or include them in a diagnostics bundle. Calls that use them (for example the Google token request) SHALL treat the built-in client secret as a secret for log redaction, like the secrets in the vault. An account that uses the built-in registration MUST NOT have the built-in client ID or secret in its stored settings or vault entries.

#### Scenario: Account row and vault
- **WHEN** an account is connected with the built-in registration
- **THEN** the database row and the vault hold that account's tokens only, not the built-in client ID or secret

#### Scenario: API and bundle
- **WHEN** the vendor list, the account list or a diagnostics bundle is produced
- **THEN** none contains a built-in value; the vendor list says only whether a built-in registration is available

#### Scenario: Sign-in address
- **WHEN** a sign-in or reconnect with the built-in registration returns the vendor's sign-in address
- **THEN** the address carries the built-in client ID, as OAuth requires, and no client secret
- **AND** no other API response holds the built-in client ID

#### Scenario: Logs
- **WHEN** the built-in Google client secret would appear in a log entry, in any form the redactor recognises
- **THEN** it is replaced by the redaction marker

### Requirement: A privacy policy is published
The repository SHALL contain `PRIVACY.md`, which states what calendar data the app reads (event details, calendar list, the account's name and address), that it is kept only on the user's device, that nothing is written to a calendar, what is sent to Microsoft and Google and under which registration, that there is no Meet Scribe server, and how a user removes their data and revokes access. It MUST be addressable by a stable public URL for the app registrations' privacy-policy fields.

#### Scenario: Policy covers the data
- **WHEN** a reviewer reads `PRIVACY.md`
- **THEN** it names the permissions requested, the data read, where it is stored and what is sent to each vendor

#### Scenario: Policy matches the app
- **WHEN** the permissions requested by the app change
- **THEN** `PRIVACY.md` is changed in the same change

### Requirement: The built-in Google registration's limits are explained
When a Google account uses the built-in registration, the system SHALL tell the user before sign-in that Google may show an unverified-app warning while the registration is unverified. Google may refuse the sign-in on its own page (for example when the registration has reached its user limit) without returning to the app, so the app MUST NOT depend on detecting that: while the sign-in waits, and when it times out or is cancelled, it SHALL offer help and the own-registration choice.

#### Scenario: Help while a built-in Google sign-in waits
- **WHEN** a built-in Google sign-in is waiting for the browser
- **THEN** the app shows "Seeing an error from Google?" and explains that Meet Scribe's shared registration may be full or blocked
- **AND** it offers "use my own app registration" and Cancel

#### Scenario: Help after a timeout or cancel
- **WHEN** a built-in Google sign-in times out or the user cancels it
- **THEN** the same help is shown
- **AND** no account is added

#### Scenario: Choosing the own registration while waiting
- **WHEN** the user chooses "use my own app registration" while the sign-in waits
- **THEN** the waiting sign-in is cancelled, its loopback address is closed, and the form for their own registration is opened
- **AND** no account is added

#### Scenario: Google reports a recognisable limit error
- **WHEN** Google does return a recognisable error that the registration cannot take another user
- **THEN** the sign-in ends with a state saying that the shared registration is full and offers the own registration
- **AND** nothing else in this capability depends on this error being returned

#### Scenario: Google unverified-app warning
- **WHEN** the user starts a Google sign-in with the built-in registration while that registration is unverified
- **THEN** before the browser opens the app says that Google may show "Google hasn't verified this app", that this is because Meet Scribe's registration is not yet verified, which permissions are read-only, and how to continue
- **AND** the user can cancel or continue
