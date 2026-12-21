# Spec Delta

## ADDED Requirements

### Requirement: Reminders are a category
The system SHALL have a notification category "reminders" for meeting reminders. It starts on, can be turned off in settings like every category, and MUST NOT affect the other categories.

#### Scenario: Listed in settings
- **WHEN** the user opens notification settings
- **THEN** "reminders" is listed with its switch, on by default

#### Scenario: Turned off
- **WHEN** the user turns "reminders" off
- **THEN** meeting reminders do not appear, and update notices still do

### Requirement: A notification can name the page it opens
A notification for a meeting SHALL open the agenda when its body is clicked, whatever the action the user took before. The page is named by the notification and MUST NOT carry meeting details.

#### Scenario: Body clicked
- **WHEN** the user clicks the body of a meeting reminder while the window is closed to the tray
- **THEN** the window is shown on the agenda

## MODIFIED Requirements

### Requirement: Native notifications with actions
The system SHALL show a native desktop notification with a title, text and up to four action buttons. On Windows it SHALL use a toast. On Linux it SHALL use the freedesktop notification service.

#### Scenario: Windows toast
- **WHEN** a notification is sent on an installed Windows copy
- **THEN** a toast appears with its action buttons

#### Scenario: Linux notification
- **WHEN** a notification is sent on a Linux desktop whose notification server supports actions
- **THEN** a notification appears with its action buttons

#### Scenario: Four actions
- **WHEN** a notification with four actions is sent
- **THEN** all four are offered, natively or in the in-app banner
