# calendar-accounts Specification

## Purpose

Lets the user connect Microsoft 365 and Google calendar accounts read-only, with their own app registrations, and choose which calendars are watched.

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

### Requirement: Each account uses the user's own app registration
The system SHALL ask for the app registration values the vendor declares and use them for that account only. For Microsoft these are a client ID and an authority (common, or a specific tenant). For Google these are a client ID and a client secret. The client ID and authority MUST be kept as account settings. The client secret MUST be kept only as the credential vault requires.

#### Scenario: Microsoft registration
- **WHEN** the user connects a Microsoft account with a client ID and the authority "common"
- **THEN** sign-in uses that client ID and that authority

#### Scenario: Specific tenant
- **WHEN** the user gives a tenant as the authority
- **THEN** sign-in is limited to that tenant

#### Scenario: Google client secret
- **WHEN** the user connects a Google account
- **THEN** the client secret is stored only in the credential vault and shown only masked afterwards

#### Scenario: Required value missing
- **WHEN** the user starts sign-in without a required registration value
- **THEN** nothing is sent and the missing value is identified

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
The system SHALL show each sign-in or token failure as a state with a plain explanation and the next step, never the vendor's raw error text. Microsoft error codes AADSTS65001 and AADSTS90094 MUST show "administrator approval needed", say that an administrator must approve the app and name the permissions it asks for. AADSTS53003 MUST show "blocked by Conditional Access". Google `invalid_grant` MUST show "reconnect needed", saying access was revoked or the app is still in Testing mode.

#### Scenario: Admin consent required
- **WHEN** Microsoft reports AADSTS65001 or AADSTS90094
- **THEN** the account or sign-in attempt shows that an administrator must approve the app
- **AND** it names Calendars.Read, User.Read and offline_access

#### Scenario: Conditional Access
- **WHEN** Microsoft reports AADSTS53003
- **THEN** the state says that the organisation's Conditional Access policy blocks the sign-in

#### Scenario: Google access revoked
- **WHEN** Google answers a token request with invalid_grant
- **THEN** the account is shown as needing a reconnect and its meetings are kept
- **AND** the text says access was revoked or the app is left in Testing mode, where Google ends sign-ins after 7 days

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
The system SHALL let the user sign in again to an account that needs it, keeping its watched calendars, rules and past meetings. A sign-in as a different address MUST NOT replace the account.

#### Scenario: Reconnect succeeds
- **WHEN** the user reconnects an account that needed it
- **THEN** it is shown as working and the next sync runs at once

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
The system SHALL link from the account settings, from the sign-in form and from the administrator-approval and reconnect states to the repository's calendar setup guide, which covers app registration for each vendor, the administrator-consent case, and Google's Testing and In production modes. The link opens in the system browser.

#### Scenario: Link on the form
- **WHEN** the user opens the form to connect an account
- **THEN** a link to the setup guide is shown

#### Scenario: Administrator approval needed
- **WHEN** an account or sign-in shows that an administrator must approve the app
- **THEN** the same link is shown next to the explanation

#### Scenario: Link cannot be opened
- **WHEN** the system browser cannot be opened
- **THEN** the address is shown for the user to copy
