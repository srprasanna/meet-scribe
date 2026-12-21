# Spec Delta

## ADDED Requirements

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
