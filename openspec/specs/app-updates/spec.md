# app-updates Specification

## Purpose

Gets fixes to installed copies while leaving the user in control of when anything is installed or restarted.

## Requirements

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

### Requirement: Checking on demand
The system SHALL let the user check for updates at any time and MUST report one of: a newer version exists, the app is up to date, or the check failed.

#### Scenario: Up to date
- **WHEN** the user checks and no newer version exists
- **THEN** the app says it is up to date

#### Scenario: Check fails
- **WHEN** the release feed is unreachable or returns something invalid
- **THEN** the app says the check failed and does not claim to be up to date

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

### Requirement: Installing requires consent
On installs that update themselves, the system MUST NOT install or restart until the user agrees. The user can decline or postpone and keep using the current version.

#### Scenario: Windows installer
- **WHEN** the user agrees on a copy installed by a Windows installer
- **THEN** the update is installed in place using the same installer type and the app restarts on the new version

#### Scenario: Linux AppImage
- **WHEN** the user agrees on an AppImage copy
- **THEN** the AppImage is replaced and the app restarts on the new version

#### Scenario: Postponed
- **WHEN** the user postpones an update
- **THEN** nothing is installed and the update stays available from update settings

### Requirement: A failed update leaves the app usable
The system MUST NOT install a download that is incomplete or fails verification against the project's signing key. When download or installation fails, it SHALL say so and the installed version MUST keep working.

#### Scenario: Verification fails
- **WHEN** a downloaded update's signature does not verify
- **THEN** it is not installed and the user is told

#### Scenario: Download interrupted
- **WHEN** the network drops during a download
- **THEN** the app reports the failure and the user can try again

#### Scenario: AppImage not writable
- **WHEN** the AppImage is in a location the user cannot write to
- **THEN** the app reports that it cannot update itself and says where to get the new version

#### Scenario: Windows installer refused
- **WHEN** Windows blocks or the user cancels the installer
- **THEN** the current version still starts and works

### Requirement: Debian package installs are guided, not updated
On a `.deb` install, the system SHALL say that a newer version exists and how to get it, and MUST NOT offer to install it itself.

#### Scenario: Update on a deb install
- **WHEN** a newer version is found on a `.deb` install
- **THEN** the app shows the version, its changes, a link to the download and how to install the package
- **AND** there is no install button

### Requirement: Never interrupt a recording
The system MUST NOT install an update or restart for one while a recording is in progress, even if the user agreed earlier.

#### Scenario: Agreeing during a recording
- **WHEN** a recording is in progress and an update is available
- **THEN** installing is unavailable and the app says why

#### Scenario: Recording starts during a download
- **WHEN** a recording starts after the user agreed but before installation
- **THEN** installation waits
- **AND** after the recording ends the user is asked again

### Requirement: Updates match the installed build
The system SHALL look for updates for the architecture of the installed build, not the computer's. It MUST NOT offer an update that this copy cannot install.

#### Scenario: x64 build on a Windows ARM64 computer
- **WHEN** an x64 build running on a Windows ARM64 computer checks for updates
- **THEN** it looks for the Windows x64 update
- **AND** installing it leaves an x64 build that works

#### Scenario: ARM64 build on Windows
- **WHEN** an ARM64 build on Windows checks for updates
- **THEN** it looks for the Windows ARM64 update

#### Scenario: ARM64 build on Linux
- **WHEN** an ARM64 build on Linux checks for updates
- **THEN** it looks for the Linux ARM64 update

#### Scenario: Release without this architecture
- **WHEN** a newer version is published without an update for the installed build's architecture
- **THEN** an automatic check does not tell the user that an update is available
- **AND** a check the user asks for says that it failed
- **AND** no update for another architecture is offered

#### Scenario: Update listed for one installer type
- **WHEN** the release lists an update for this build's architecture and installer type only
- **THEN** the user is told about it
