# Spec Delta

## ADDED Requirements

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
