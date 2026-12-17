# app-shell Specification

## Purpose

Gives the app an always-available desktop presence and makes it plain to the user whether the core behind it is working.

## Requirements

### Requirement: Tray icon and menu
While the app runs, the system SHALL show a tray icon whose menu offers at least Open, Settings and Quit. Later capabilities can add items. Where the desktop cannot show a tray icon, every one of those actions MUST still be reachable.

#### Scenario: Tray on Windows
- **WHEN** the app is running on Windows
- **THEN** its icon is in the notification area with Open, Settings and Quit

#### Scenario: Tray on Linux
- **WHEN** the app is running on a Linux desktop that supports tray icons
- **THEN** its icon is in the tray with Open, Settings and Quit

#### Scenario: Linux desktop without a tray
- **WHEN** the desktop cannot show tray icons
- **THEN** launching the app again opens the window
- **AND** Settings and Quit are available inside the window

### Requirement: Closing the window keeps the app running
Closing the main window SHALL hide it and leave the app running. Quit SHALL end the app, including its core.

#### Scenario: Close and reopen
- **WHEN** the user closes the window and then chooses Open from the tray
- **THEN** the window reappears without the app having restarted

#### Scenario: Quit
- **WHEN** the user chooses Quit
- **THEN** the window and tray icon disappear
- **AND** no Meet Scribe process is left running

### Requirement: Single running instance
The system SHALL run at most one instance for each user session. Launching it again MUST bring the existing window forward instead of starting another.

#### Scenario: Second launch on Windows
- **WHEN** the user launches the app on Windows while it is running with its window hidden
- **THEN** the existing window is shown and focused
- **AND** no second tray icon or core appears

#### Scenario: Second launch on Linux
- **WHEN** the user launches the app on Linux while it is running with its window hidden
- **THEN** the existing window is shown
- **AND** no second tray icon or core appears

### Requirement: Optional start at login
The system SHALL let the user turn start at login on or off, and it MUST be off by default. A start at login opens no window. The setting shown MUST match what the operating system will do, and a failed change MUST be reported.

#### Scenario: Enabled on Windows
- **WHEN** the user has turned on start at login and signs in to Windows
- **THEN** the app starts with its tray icon and no window

#### Scenario: Enabled on Linux
- **WHEN** the user has turned on start at login and logs in to a Linux desktop
- **THEN** the app starts without opening a window

#### Scenario: Registration fails
- **WHEN** the operating system refuses the change
- **THEN** the user is told it failed
- **AND** the setting shows the previous value

#### Scenario: Disabled outside the app
- **WHEN** the user disables the startup entry using the operating system's own tools
- **THEN** the app shows start at login as off

### Requirement: Core status is visible
The system SHALL show whether the core is starting, ready, restarting or failed. While the core is not ready, the window MUST say so rather than appear empty or working.

#### Scenario: Normal start
- **WHEN** the app starts and the core becomes ready
- **THEN** the status changes from starting to ready

#### Scenario: Core not ready
- **WHEN** the user opens the window while the core is starting or restarting
- **THEN** the window shows that state and offers no actions that need the core

### Requirement: The core is restarted automatically
When the core stops unexpectedly or does not become ready within 20 seconds, the system SHALL restart it, up to five consecutive times with increasing delays. After the core has stayed ready for 10 minutes, the count MUST start again from zero.

#### Scenario: One crash
- **WHEN** the core stops while the app is running
- **THEN** the status shows restarting and returns to ready without user action

#### Scenario: Core hangs at startup
- **WHEN** the core has not become ready after 20 seconds
- **THEN** it is stopped and counted as a failed attempt

#### Scenario: Occasional crashes over a long session
- **WHEN** the core crashes again after staying ready for more than 10 minutes
- **THEN** it gets five new restart attempts

### Requirement: Persistent core failure is clear
When restarting does not succeed, the system SHALL show a failed state in the window and the tray, with where to find the logs, and SHALL offer to try again and to quit.

#### Scenario: Restarts exhausted
- **WHEN** the fifth consecutive restart fails
- **THEN** the window and tray show that the core has failed
- **AND** no further restarts happen on their own

#### Scenario: User retries
- **WHEN** the user chooses to try again
- **THEN** the core is started again with a fresh restart count

### Requirement: The core can ask the shell to show the window
The shell SHALL show and focus the app window, and open a page of the app, when the core asks. A request that is malformed or names anything but an app page MUST be ignored.

#### Scenario: Window in the tray
- **WHEN** the core asks to show the window on a page while the window is hidden
- **THEN** the window is shown, focused and on that page

#### Scenario: No page named
- **WHEN** the core asks to show the window without a page
- **THEN** the window is shown and focused where it was

#### Scenario: Not an app page
- **WHEN** the request names a web address or other non-app location
- **THEN** it is ignored and the window does not change
