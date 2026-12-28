# Spec Delta

## MODIFIED Requirements

### Requirement: The user can export a diagnostics bundle
When the user asks, the system SHALL save a bundle where they choose with recent logs, app and operating system versions, the architecture of the app and of the computer, install type and core status. It MUST NOT contain the database, recordings, secrets, transcript text or meeting file paths, and MUST NOT be sent anywhere.

#### Scenario: Export
- **WHEN** the user exports a diagnostics bundle
- **THEN** a single file is saved at the chosen place and nothing is sent over the network
- **AND** the user's home folder path is replaced with a placeholder

#### Scenario: Architectures in the bundle
- **WHEN** the user exports a bundle from an x64 build on a Windows ARM64 computer
- **THEN** the bundle gives the app's architecture as x64 and the computer's as ARM64

#### Scenario: Detailed entries
- **WHEN** the logs hold entries below INFO level
- **THEN** those entries are left out of the bundle

#### Scenario: Export fails
- **WHEN** the destination is full or not writable
- **THEN** the user is told it failed and no partial bundle is left

## ADDED Requirements

### Requirement: The app and computer architectures are visible
The Diagnostics page SHALL show the architecture of the running app and that of the computer, as the operating system reports it.

#### Scenario: Native build on Windows or Linux
- **WHEN** the user opens the Diagnostics page of an ARM64 build on an ARM64 computer
- **THEN** both the app and the computer are shown as ARM64

#### Scenario: x64 build on a Windows ARM64 computer
- **WHEN** the user opens the Diagnostics page of an x64 build on a Windows ARM64 computer
- **THEN** the app is shown as x64 and the computer as ARM64

#### Scenario: Computer's architecture not known
- **WHEN** the operating system does not report the computer's architecture
- **THEN** the computer is shown as unknown and the rest of the page works
