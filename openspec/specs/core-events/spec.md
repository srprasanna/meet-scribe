# core-events Specification

## Purpose

Lets the core tell the open window that something changed, so the window refetches what it shows instead of polling, without exposing anything sensitive.

## Requirements

### Requirement: The event stream is authenticated
The system SHALL provide a stream of events from the core to the UI that requires the same bearer token as every other request. The token MUST NOT appear in a URL.

#### Scenario: No token
- **WHEN** the stream is requested without a valid token
- **THEN** the request is refused and no events are sent

#### Scenario: Valid token
- **WHEN** the UI opens the stream with the token in the Authorization header
- **THEN** events are delivered as they happen

### Requirement: Events have typed payloads
The system SHALL describe every event payload in the API's published schema, and the UI MUST validate each payload before using it. A payload that fails validation, or an event type the UI does not know, MUST be ignored without breaking the stream.

#### Scenario: Known event
- **WHEN** a job changes status
- **THEN** an event naming the job, its kind and its new status is sent

#### Scenario: Malformed or unknown event
- **WHEN** the UI receives a payload it cannot validate
- **THEN** it ignores that event and keeps reading the stream

### Requirement: Events carry no sensitive data
Events MUST NOT contain secrets, tokens, transcript text, file paths or error text. They identify what changed and nothing more.

#### Scenario: A failed job
- **WHEN** a job fails
- **THEN** the event carries its id, kind and status but not the error message

### Requirement: Events only prompt refetching
The UI SHALL use events only to mark the affected cached data as stale so it is read again from the core. Events MUST NOT be written into UI state or caches directly.

#### Scenario: Update state changed
- **WHEN** an update-state event arrives while the Updates page is open
- **THEN** the page shows the new state after it is read again from the core

#### Scenario: Setting changed elsewhere
- **WHEN** a settings event arrives for an area the window is showing
- **THEN** that area is read again

### Requirement: A dead connection is noticed and recovered
The system SHALL send a heartbeat at least every 15 seconds. The UI MUST treat 45 seconds without data as a lost connection, reconnect with increasing delay, and read again what it shows once connected. Events missed meanwhile are not replayed.

#### Scenario: Core restarted
- **WHEN** the core restarts and the stream drops
- **THEN** the UI reconnects when the core is ready and shows current data

#### Scenario: Silent connection
- **WHEN** no heartbeat or event arrives for 45 seconds
- **THEN** the UI closes the connection and reconnects

### Requirement: Slow listeners do not hold up the core
The system SHALL drop a listener that falls too far behind rather than block or grow without limit. The UI then reconnects and reads current data.

#### Scenario: Listener stalls
- **WHEN** a listener does not read for long enough to fill its queue
- **THEN** its connection is closed and other listeners and the core are unaffected

### Requirement: First events
The system SHALL send events when a job's status changes, when settings change, when the update state changes, and when the in-app notices change.

#### Scenario: Settings saved
- **WHEN** the user saves update settings
- **THEN** a settings event for that area is sent

#### Scenario: Update found
- **WHEN** a check finds a new version
- **THEN** an update-state event is sent

### Requirement: Calendar events prompt refetching
The system SHALL send events when calendar accounts change (connected, reconnected, removed, state changed, calendars chosen), when the agenda changes after a sync, when a meeting's mark, skip or rules change, and when reminder settings change. They name only the kind of change and MUST NOT contain titles, addresses, links, tokens or error text. The UI uses them only to read the affected data again.

#### Scenario: Sync changed the agenda
- **WHEN** a sync adds, changes or removes a meeting
- **THEN** one agenda event is sent, and the open agenda reads its data again

#### Scenario: Sync changed nothing
- **WHEN** a sync finds no change
- **THEN** no agenda event is sent

#### Scenario: Account needs reconnect
- **WHEN** an account's state changes to needing a reconnect
- **THEN** an accounts event is sent and the open settings read the accounts again

#### Scenario: Setting changed
- **WHEN** the user saves the lead time
- **THEN** a settings event for the reminders area is sent
