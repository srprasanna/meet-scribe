# diagnostics Specification

## Purpose

Records enough on the user's computer to diagnose problems, without leaking secrets or meeting content and without reporting anything to anyone.

## Requirements

### Requirement: Problems are logged locally
The system SHALL write timestamped logs of INFO level and above, from the shell and the core, to log files in the app's data folder. A failure to write logs MUST NOT stop the app from working.

#### Scenario: Logs on Windows
- **WHEN** the app runs on Windows
- **THEN** log files appear in the logs folder inside its Windows data folder

#### Scenario: Logs on Linux
- **WHEN** the app runs on Linux
- **THEN** log files appear in the logs folder inside its Linux data folder

#### Scenario: Log cannot be written
- **WHEN** the disk is full or the log file is not writable
- **THEN** the app keeps running

### Requirement: Secrets and meeting content stay out of logs
Logs MUST NOT contain secrets or tokens at any level. Transcript text and meeting file paths MUST NOT appear at INFO level or above. A secret that reaches a log message, including inside an error from another component, MUST be redacted before it is written.

#### Scenario: Error containing a key
- **WHEN** a provider error message includes the API key used
- **THEN** the log shows the error with the key redacted

#### Scenario: Failure involving a meeting file
- **WHEN** an operation on a meeting file fails
- **THEN** entries at INFO and above describe the failure without the file's path or any transcript text

### Requirement: Logs are limited in age and size
The system SHALL delete log files older than 14 days and SHALL keep all log files together within 50 MB, removing the oldest first.

#### Scenario: Old logs
- **WHEN** a log file is more than 14 days old
- **THEN** it is deleted

#### Scenario: Heavy logging
- **WHEN** new entries would take the logs over 50 MB
- **THEN** the oldest log files are removed and logging continues

### Requirement: The user can open the log folder
The system SHALL let the user open the log folder, and MUST show its path if it cannot be opened.

#### Scenario: Open on Windows
- **WHEN** the user chooses to open the log folder on Windows
- **THEN** it opens in File Explorer

#### Scenario: Open on Linux
- **WHEN** the user chooses to open the log folder on Linux
- **THEN** it opens in the desktop's file manager

#### Scenario: No file manager
- **WHEN** the folder cannot be opened
- **THEN** the app shows the folder's path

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

### Requirement: No telemetry or usage analytics
The system MUST NOT collect or send telemetry, usage analytics or crash reports, and SHALL offer no setting that turns them on.

#### Scenario: Normal use
- **WHEN** the user uses the app, opening pages and changing settings
- **THEN** no information about that use is sent to anyone

#### Scenario: After a crash
- **WHEN** the app or its core crashes
- **THEN** details stay in local logs and nothing is sent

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
