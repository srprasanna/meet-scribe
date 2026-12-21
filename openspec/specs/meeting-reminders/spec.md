# meeting-reminders Specification

## Purpose

Reminds the user shortly before each meeting, lets them act on the reminder, and applies the user's rules per meeting series and organiser, without ever starting a recording by itself.

## Requirements

### Requirement: A reminder is shown before each meeting
The system SHALL show one notification in the "reminders" category at the lead time before each meeting in the agenda. The lead time is set by the user, in whole minutes from 0 to 60, and is 2 minutes until changed. The notification names the meeting and its start time.

#### Scenario: Reminder on time
- **WHEN** a meeting is 2 minutes away and the lead time is the default
- **THEN** a reminder for it is shown

#### Scenario: Changed lead time
- **WHEN** the user sets the lead time to 10 minutes
- **THEN** reminders for meetings not yet reminded appear 10 minutes ahead

#### Scenario: Lead time out of range
- **WHEN** the user enters a lead time below 0 or above 60, or not a whole number
- **THEN** it is refused and the old value is kept

#### Scenario: Reminders category off
- **WHEN** the "reminders" category is off
- **THEN** no reminder appears natively or in the app, and meetings stay in the agenda

#### Scenario: Windows
- **WHEN** a reminder is due on an installed Windows copy
- **THEN** it appears as a toast with its action buttons

#### Scenario: Linux without action support
- **WHEN** the Linux notification server does not support action buttons
- **THEN** the reminder appears as the in-app banner with its actions

#### Scenario: Notification refused
- **WHEN** the OS refuses the notification
- **THEN** the reminder is shown as the in-app banner

### Requirement: A reminder is shown once per meeting
The system MUST show a given meeting's reminder at most once, including across restarts, syncs that only refresh the meeting, and the same meeting arriving from two accounts. A meeting moved to another time is a new reminder.

#### Scenario: Restart after reminder
- **WHEN** the app restarts after a reminder was shown
- **THEN** it is not shown again

#### Scenario: Sync refresh
- **WHEN** a sync updates a meeting's title but not its time
- **THEN** no new reminder appears

#### Scenario: Moved
- **WHEN** a reminded meeting is moved to a later time and has not started
- **THEN** a reminder appears for the new time

### Requirement: Reminders offer Record, Join & record, Snooze and Skip
Each reminder SHALL offer Record, Snooze and Skip, and Join & record when the meeting has a join URL. Record and Join & record MUST only mark the meeting for recording in this version. Join & record also opens the join URL. Snooze shows the reminder again after 1 minute, and no later than the meeting's start. Skip removes the reminder and shows none for that meeting.

#### Scenario: Record
- **WHEN** the user chooses Record
- **THEN** the meeting is marked for recording and the agenda shows that mark
- **AND** nothing is recorded

#### Scenario: Join & record on Windows
- **WHEN** the user chooses Join & record for a meeting with a join URL on Windows
- **THEN** the meeting is marked for recording and the URL opens in the default handler

#### Scenario: Join & record on Linux
- **WHEN** the user chooses Join & record on a Linux desktop
- **THEN** the meeting is marked for recording and the URL opens through the desktop's default handler

#### Scenario: URL cannot be opened
- **WHEN** the join URL cannot be opened
- **THEN** the meeting is still marked, and the app tells the user the link did not open and shows it for copying

#### Scenario: No join URL
- **WHEN** a meeting has no join URL
- **THEN** the reminder has no Join & record action

#### Scenario: Snooze
- **WHEN** the user chooses Snooze with 10 minutes left
- **THEN** the reminder is shown again about 1 minute later

#### Scenario: Snooze near the start
- **WHEN** the user chooses Snooze less than a minute before the start
- **THEN** the reminder is shown again at the start time, not later

#### Scenario: Skip
- **WHEN** the user chooses Skip
- **THEN** no further reminder is shown for that meeting

#### Scenario: Clicked twice
- **WHEN** one action is activated twice for one reminder
- **THEN** it runs once

#### Scenario: Reminder from before a core restart
- **WHEN** an action is clicked on a reminder shown before the core restarted
- **THEN** nothing runs and nothing is reported as done

### Requirement: A meeting can be marked for recording without recording
The system SHALL keep a "marked for recording" state on a meeting that the user can set and clear from the reminder and the agenda. Marking MUST NOT start recording, capture audio, or show a recording indicator, and the state is shown as a plain mark with text saying recording arrives in a later version.

#### Scenario: Mark from the agenda
- **WHEN** the user marks a meeting from the agenda
- **THEN** the mark is shown and nothing is recorded

#### Scenario: Clear
- **WHEN** the user clears the mark
- **THEN** the meeting is no longer marked

#### Scenario: Meeting cancelled
- **WHEN** a marked meeting is cancelled
- **THEN** it leaves the agenda together with its mark

### Requirement: Meetings already started are reminded as in progress after wake
After the device wakes, and after the app starts, the system SHALL show a reminder labelled "in progress" for each meeting that started within the last 10 minutes and has not ended, was not reminded, skipped or marked, and is not covered by a never-remind rule. Meetings that started earlier MUST NOT be reminded.

#### Scenario: Slept through the start
- **WHEN** the device wakes 4 minutes after a meeting began
- **THEN** an "in progress" reminder for it is shown

#### Scenario: Too late
- **WHEN** the device wakes 25 minutes after a meeting began
- **THEN** no reminder is shown for it

#### Scenario: Already reminded
- **WHEN** a meeting was reminded before the device slept
- **THEN** no second reminder is shown

#### Scenario: Several missed meetings
- **WHEN** the device wakes with three meetings inside the 10 minutes
- **THEN** each has its own "in progress" reminder

### Requirement: Overlapping meetings each get a reminder
The system SHALL remind each meeting separately, even when meetings overlap or start at the same time, and MUST NOT merge or drop one because of another.

#### Scenario: Same start time
- **WHEN** two meetings start at the same time
- **THEN** two reminders are shown, one for each

#### Scenario: Overlap
- **WHEN** a meeting starts while another is in progress
- **THEN** it is reminded at its own lead time

### Requirement: The user can set rules per series and per organiser
The system SHALL let the user create a rule for a meeting series or an organiser: always remind, never remind, or auto-record. With no rule, a meeting is reminded. A series rule MUST win over an organiser rule. A never-remind rule MUST stop reminders for matching meetings, which stay in the agenda.

#### Scenario: Never remind a series
- **WHEN** the user sets never remind for a weekly meeting
- **THEN** no reminder is shown for any occurrence, and they stay in the agenda

#### Scenario: Always remind an organiser
- **WHEN** the user sets always remind for an organiser
- **THEN** that organiser's meetings are reminded

#### Scenario: Series beats organiser
- **WHEN** a series has never remind and its organiser has always remind
- **THEN** the series is not reminded

#### Scenario: Rule listed and removable
- **WHEN** the user opens the rules
- **THEN** each rule is listed with what it matches, and can be changed or removed

#### Scenario: Rule created from a meeting
- **WHEN** the user makes a rule for a series or an organiser from a meeting in the agenda
- **THEN** the rule is made for that meeting's series or organiser, and a meeting with neither is refused

#### Scenario: Series matched across accounts
- **WHEN** the same series arrives through two accounts
- **THEN** one rule applies to both

### Requirement: Auto-record only marks, and only on the user's own rule
The system SHALL create an auto-record rule only when the user explicitly asks for it for a series or an organiser, and MUST NOT create one from a reminder choice, a default, an import or a suggestion. In this version a meeting matching an auto-record rule is marked for recording, and nothing is recorded. The rule is shown with text saying what it will do once recording exists.

#### Scenario: Rule created by the user
- **WHEN** the user chooses auto-record for a series
- **THEN** its upcoming occurrences are marked for recording

#### Scenario: Recording never starts
- **WHEN** a meeting matches an auto-record rule
- **THEN** it is marked and nothing is recorded

#### Scenario: Never created implicitly
- **WHEN** the user chooses Record on a reminder
- **THEN** no rule is created

#### Scenario: Rule removed
- **WHEN** the user removes an auto-record rule
- **THEN** marks it set on future meetings are cleared, but marks the user set by hand stay

### Requirement: The agenda screen shows today and the next days
The system SHALL show an agenda of meetings grouped by day, starting with today, with each meeting's time, title, platform, account, whether it is marked for recording and whether a rule applies. It SHALL offer join, mark, skip and rule actions, and say plainly when there are no meetings or no accounts.

#### Scenario: Today's meetings
- **WHEN** the user opens the agenda
- **THEN** today's meetings are listed in time order, then the following days

#### Scenario: Empty
- **WHEN** there are no meetings in the window
- **THEN** the agenda says so

#### Scenario: No accounts
- **WHEN** no account is connected
- **THEN** the agenda says so and offers to connect one

#### Scenario: Account needs attention
- **WHEN** an account needs a reconnect
- **THEN** the agenda shows that and offers to reconnect, while still showing the meetings it has

#### Scenario: Core data changes
- **WHEN** a sync changes the agenda while the screen is open
- **THEN** the screen shows the new data without the user reloading

### Requirement: Reminders carry only what the user needs
Reminder text MUST NOT contain tokens, secrets, the join URL, attendee lists or transcript text. It names the meeting, its time and its state.

#### Scenario: Notification text
- **WHEN** a reminder is built
- **THEN** it holds the title, the time and the actions, and no link
