# calendar-sync Specification

## Purpose

Keeps one merged local agenda of the next 14 days up to date from every watched calendar, so that the app can show and remind about meetings without waiting for the network.

## Requirements

### Requirement: The agenda covers the next 14 days
The system SHALL keep in the local agenda the meetings of every watched calendar that start from now to 14 days ahead, and meetings still in progress. Meetings that ended are kept for 7 days, then removed.

#### Scenario: Window
- **WHEN** a sync completes
- **THEN** meetings starting within the next 14 days are in the agenda and later ones are not

#### Scenario: Window moves
- **WHEN** a day passes
- **THEN** meetings that now fall inside the 14 days appear after the next sync

#### Scenario: Old meetings
- **WHEN** a meeting ended more than 7 days ago
- **THEN** it is removed from the agenda

### Requirement: Sync is incremental
The system SHALL ask each vendor only for what changed since the last sync of a calendar, using the vendor's change tracking (delta queries for Microsoft, sync tokens for Google). When the vendor says the saved position is no longer valid, the system MUST discard it, read the whole window again, and replace that calendar's meetings with the result.

#### Scenario: Nothing changed
- **WHEN** a sync runs and the vendor reports no changes
- **THEN** the agenda is unchanged and the sync ends quickly

#### Scenario: One event changed
- **WHEN** one event changed at the vendor
- **THEN** only that meeting is updated in the agenda

#### Scenario: Position invalid
- **WHEN** the vendor rejects the saved position as expired or invalid
- **THEN** a full read of the window follows in the same sync and meetings that no longer exist at the vendor are removed

#### Scenario: Interrupted full read
- **WHEN** a full read fails before it finishes
- **THEN** the meetings from before are kept and the old position is not replaced

### Requirement: Sync runs on a schedule and when the situation changes
The system SHALL run sync as a recurring background job every 5 minutes, and SHALL also run it when the device wakes from sleep, when the network returns, and when an account is connected or reconnected or its watched calendars change. Requests to run it while it is running MUST NOT start a second run.

#### Scenario: Every five minutes
- **WHEN** the app runs
- **THEN** a sync runs about every 5 minutes

#### Scenario: Wake on Windows
- **WHEN** Windows resumes from sleep or hibernation
- **THEN** a sync runs within one minute

#### Scenario: Wake on Linux
- **WHEN** a Linux desktop reports resume from suspend through its login manager
- **THEN** a sync runs within one minute

#### Scenario: Wake cannot be detected
- **WHEN** the system cannot report wake events
- **THEN** the 5-minute schedule alone applies, and a run that is overdue by more than the interval counts as a wake

#### Scenario: Network returns
- **WHEN** the network comes back after being down
- **THEN** a sync runs within one minute

#### Scenario: Sync already running
- **WHEN** a wake event arrives while a sync is running
- **THEN** no second sync starts and the running one is not interrupted

### Requirement: Failures of one account do not stop the others
The system SHALL sync accounts and calendars independently. A failure MUST be recorded on that account as a clear state and MUST NOT stop other accounts. A failure that cannot succeed until the user acts, such as access revoked, MUST stop retrying for that account.

#### Scenario: One account fails
- **WHEN** one account's sign-in has been revoked
- **THEN** that account shows that it needs a reconnect and the other accounts still sync

#### Scenario: Vendor outage
- **WHEN** a vendor answers with a server error or rate limit
- **THEN** that account is tried again later, honouring the vendor's retry delay, and its meetings stay in the agenda

#### Scenario: Offline
- **WHEN** the network is down
- **THEN** the agenda stays as it was and no error is shown to the user beyond the account's "could not reach" state

### Requirement: The same meeting seen twice appears once
The system SHALL show a meeting once even if it comes from several calendars or accounts. Two events are the same meeting when they have the same iCalUID and start time. Events without an iCalUID are the same meeting when they have the same join URL and start time.

#### Scenario: Invited at work and at home
- **WHEN** the same invitation reaches two connected accounts with the same iCalUID
- **THEN** the agenda has one meeting that records both sources

#### Scenario: No iCalUID, same link
- **WHEN** two events have no iCalUID, the same join URL and the same start time
- **THEN** they are one meeting

#### Scenario: Same link, different time
- **WHEN** two events share a join URL but start at different times
- **THEN** they are two meetings

#### Scenario: Recurring series
- **WHEN** a recurring meeting has several occurrences in the window
- **THEN** each occurrence is its own meeting, all marked as part of one series

#### Scenario: One source removed
- **WHEN** one of the sources of a meeting is removed or unwatched
- **THEN** the meeting stays while another source supplies it

### Requirement: Declined and all-day events are left out
The system SHALL leave out events the user has declined and all-day events. An event the user has not yet answered, or tentatively accepted, MUST be kept.

#### Scenario: Declined
- **WHEN** the user declines a meeting
- **THEN** it leaves the agenda after the next sync

#### Scenario: All-day
- **WHEN** an event lasts all day, such as a holiday
- **THEN** it is not in the agenda

#### Scenario: Declined in one account only
- **WHEN** the user declined in one account and accepted the same meeting in another
- **THEN** the meeting stays

### Requirement: Cancelled and moved events update within one sync
The system SHALL reflect cancellation, a changed time, and a changed join URL after the next sync, and MUST keep a user's choice made for the meeting (skip, snooze, marked for recording) only while the meeting still starts at the same time.

#### Scenario: Cancelled
- **WHEN** the organiser cancels a meeting
- **THEN** it leaves the agenda after the next sync and its pending reminder is dropped

#### Scenario: Moved
- **WHEN** a meeting moves to a later time
- **THEN** the agenda shows the new time and the reminder follows the new time

#### Scenario: Moved after skipping
- **WHEN** the user skipped a meeting and it then moves to another time
- **THEN** the skip is cleared and the meeting is reminded at its new time

### Requirement: Each meeting records its platform and join link
The system SHALL record for each meeting its title, start and end, organiser, series, and, when the event has one, its join URL and platform: Teams, Meet, Zoom, Webex, other, or none. The join URL is taken from the event's online-meeting data, then from its location, then from its description.

#### Scenario: Teams meeting
- **WHEN** an event has a Teams online meeting
- **THEN** the meeting has platform Teams and that join URL

#### Scenario: Zoom link in the description
- **WHEN** an event has no online-meeting data but its description holds a Zoom link
- **THEN** the meeting has platform Zoom and that link

#### Scenario: Other link
- **WHEN** the only link is a video-call address of another service
- **THEN** the platform is "other" and the link is kept

#### Scenario: No link
- **WHEN** an event has no join link
- **THEN** the platform is "none" and there is no join URL

#### Scenario: Unsafe link
- **WHEN** a link is not an https address
- **THEN** it is not kept as a join URL

### Requirement: The agenda is stored locally and migrated safely
The system SHALL keep accounts, watched calendars, meetings, sync positions and reminder state in the local database through a reviewed migration. Upgrading from any released version with data MUST keep that data, and a failing migration MUST leave the old data untouched. Times MUST be stored in UTC. Tokens and client secrets MUST NOT be stored in the database.

#### Scenario: Upgrade with data
- **WHEN** a database from each earlier released version is upgraded
- **THEN** its existing data is intact and the calendar tables exist and are empty

#### Scenario: Restore of an older backup
- **WHEN** a backup made by an earlier released version is restored
- **THEN** it works and the calendar tables are empty

#### Scenario: Delete all data
- **WHEN** the user deletes all app data
- **THEN** accounts, meetings and their vault entries are deleted too

#### Scenario: Time zone
- **WHEN** the user's time zone changes
- **THEN** meetings show at the same instants in the new local time

### Requirement: The agenda never exposes sensitive data in logs or events
The system MUST NOT log meeting titles, attendees, join URLs, tokens or vendor error text at INFO or above, and events about the agenda MUST name only what changed.

#### Scenario: Sync logged
- **WHEN** a sync completes
- **THEN** the log holds counts and states only
