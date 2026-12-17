# notifications Specification

## Purpose

Reaches the user with native desktop notifications that have action buttons, with categories the user controls and an in-app fallback when the OS cannot show them.

## Requirements

### Requirement: Native notifications with actions
The system SHALL show a native desktop notification with a title, text and up to three action buttons. On Windows it SHALL use a toast. On Linux it SHALL use the freedesktop notification service.

#### Scenario: Windows toast
- **WHEN** a notification is sent on an installed Windows copy
- **THEN** a toast appears with its action buttons

#### Scenario: Linux notification
- **WHEN** a notification is sent on a Linux desktop whose notification server supports actions
- **THEN** a notification appears with its action buttons

### Requirement: Clicking the notification opens the app
The system SHALL bring the app window forward when the user clicks the notification body, and open the page the notification names, if any.

#### Scenario: Window hidden
- **WHEN** the user clicks the body of a notification while the window is closed to the tray
- **THEN** the window is shown and focused, on the named page when there is one

#### Scenario: Window minimised
- **WHEN** the user clicks the body while the window is minimised
- **THEN** the window is restored and focused

### Requirement: Action buttons run their action
The system SHALL run an action in the core when the user clicks its button, and MUST run a given action at most once per notification.

#### Scenario: Action clicked
- **WHEN** the user clicks an action button
- **THEN** that action runs

#### Scenario: Clicked twice
- **WHEN** the same action is activated twice for one notification
- **THEN** it runs once

#### Scenario: Core restarted since
- **WHEN** a button is clicked on a notification sent before the core restarted
- **THEN** nothing is run and nothing is reported as done

### Requirement: Categories can be turned off
Every notification SHALL belong to a category. The user can turn each category on or off in settings, categories start on, and notifications in an off category MUST NOT appear natively or in the app.

#### Scenario: Category off
- **WHEN** the "updates" category is off and an update is found
- **THEN** no notification or banner is shown for it

#### Scenario: Category on again
- **WHEN** the user turns a category back on
- **THEN** later notifications in it appear normally

#### Scenario: Setting cannot be read
- **WHEN** the settings cannot be read
- **THEN** the category is treated as on

### Requirement: In-app fallback
When the OS refuses a notification, does not support action buttons for one that needs them, or is unavailable, the system SHALL show the message in the app as a banner with the same actions.

#### Scenario: Notifications disabled in the OS
- **WHEN** the OS refuses the notification
- **THEN** the app shows a banner with the same text and actions

#### Scenario: Server without actions
- **WHEN** a Linux notification server does not support action buttons
- **THEN** the app shows the banner with the actions instead of a notification that would lose them

#### Scenario: No notification server
- **WHEN** no notification service is running on Linux
- **THEN** the banner is shown

#### Scenario: Banner dismissed
- **WHEN** the user dismisses a banner or runs one of its actions
- **THEN** it disappears

### Requirement: Windows needs the installed app
On Windows, native toasts SHALL be used only by an installed copy, which has the app's identity. A development or other uninstalled copy MUST use the in-app banner and say why in the debug log.

#### Scenario: Development build
- **WHEN** a notification is sent from a copy that is not installed
- **THEN** the in-app banner is used and no error is shown to the user

### Requirement: Notifications carry no sensitive data
Notification text and banners MUST NOT contain secrets, tokens, transcript text or audio file paths.

#### Scenario: Notification text
- **WHEN** any notification is built
- **THEN** its title, text and actions hold only text meant for the user
