# Spec Delta

## MODIFIED Requirements

### Requirement: Automatic update checks
Unless the user turns them off, the system SHALL check the project's release feed at startup and every 24 hours while running, as a recurring background job in the core. A check MUST send no identifier or user data beyond what the request needs, such as the app version. A failed automatic check MUST NOT interrupt the user.

#### Scenario: Newer version published
- **WHEN** an automatic check finds a newer version
- **THEN** the user is told
- **AND** the Updates page shows it without being reloaded

#### Scenario: Checks turned off
- **WHEN** the user has turned automatic checks off
- **THEN** no update request is made unless the user asks

#### Scenario: Offline
- **WHEN** an automatic check cannot reach the release feed
- **THEN** no dialog or alert appears
- **AND** the update settings show when a check last succeeded

### Requirement: The user is told what changed
When a newer version exists, the system SHALL show its version number and what changed, in the app window and through the tray, without installing it. When notifications for updates are on, the system SHALL also send a notification once per version, with an Install action.

#### Scenario: Update available
- **WHEN** a newer version is found while the window is closed
- **THEN** the tray indicates an update
- **AND** the window shows the version and its changes when opened

#### Scenario: No release notes
- **WHEN** the release has no description of changes
- **THEN** the app shows the version and says no notes were provided

#### Scenario: Notification
- **WHEN** a newer version is found and the updates category is on
- **THEN** a notification names the version and offers Install
- **AND** it is shown once for that version

#### Scenario: Install from the notification
- **WHEN** the user clicks Install on the notification and installing is allowed
- **THEN** the window opens on the Updates page and the install starts as if the user had pressed Install there

#### Scenario: Install not allowed
- **WHEN** the user clicks Install while a recording is in progress or the install is not updated by the app
- **THEN** nothing is installed and a message says why
