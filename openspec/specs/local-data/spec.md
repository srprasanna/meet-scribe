# local-data Specification

## Purpose

Keeps the app's own data on the user's computer, intact across app versions, and under the user's control to back up, restore or delete.

## Requirements

### Requirement: App data lives in one place in the user's data folder
The system SHALL keep its data in one local database in a per-user data folder, and SHALL show the user where that folder is. If the folder cannot be created, read or written, the app MUST report it and MUST NOT carry on with temporary or alternative storage.

#### Scenario: Location on Windows
- **WHEN** the app first runs on Windows
- **THEN** its data folder is created under the user's local (non-roaming) application data folder

#### Scenario: Location on Linux
- **WHEN** the app first runs on Linux
- **THEN** its data folder is created under `$XDG_DATA_HOME`, or `~/.local/share` when that is not set

#### Scenario: Data folder not writable
- **WHEN** the app starts and cannot write to its data folder
- **THEN** it shows an error naming the folder and the problem
- **AND** no data is saved elsewhere

### Requirement: Large files are kept beside the database
The system SHALL keep recordings and other large files as files in the data folder, with the database holding only their details and location. A listed file that is missing or unreadable MUST be reported as such, and its details MUST NOT be silently discarded.

#### Scenario: Large file saved
- **WHEN** the app saves a recording or other large file
- **THEN** it exists as a file in the data folder
- **AND** the database records its details and location, not its contents

#### Scenario: File removed outside the app
- **WHEN** a listed file has been deleted or moved by another program
- **THEN** the app shows it as missing and keeps its details

#### Scenario: Disk full while saving
- **WHEN** there is not enough space to save a large file completely
- **THEN** the failure is reported
- **AND** the incomplete file is not listed as complete

### Requirement: Upgrades migrate data automatically
When a newer app version opens data written by an older one, the system SHALL migrate it without user action and preserve its content. If migration fails or is interrupted, the data as it was before MUST remain recoverable and the app MUST NOT use partly migrated data.

#### Scenario: Successful upgrade
- **WHEN** the user starts a newer version with existing data
- **THEN** settings, setup progress and provider configuration are all still present

#### Scenario: Migration fails
- **WHEN** a migration step fails
- **THEN** the app reports that the data could not be upgraded
- **AND** the data remains as it was before the upgrade

#### Scenario: Interrupted migration
- **WHEN** the computer loses power during a migration and the app is started again
- **THEN** the app completes the migration from intact data, or reports the failure

### Requirement: Data from a newer version is refused
The system MUST NOT open or modify data written by a newer app version. It SHALL tell the user that a newer version is needed.

#### Scenario: Downgrade
- **WHEN** the user starts an older version against data written by a newer one
- **THEN** the app says the data was written by a newer version and asks the user to update
- **AND** the database and files are left unchanged

### Requirement: A corrupt database is reported, never replaced
When the database is damaged, the system SHALL report it and show where it is. It MUST NOT delete, overwrite or replace it with an empty one unless the user chooses to delete all data or restore a backup.

#### Scenario: Damage found at startup
- **WHEN** the app starts and the database cannot be read as valid
- **THEN** it reports that the data is damaged and shows the data folder
- **AND** it does not start the first-run setup
- **AND** the damaged file is left unchanged

#### Scenario: Damage found while running
- **WHEN** a read or write reveals damage while the app is running
- **THEN** the app reports it and stops writing to the database

### Requirement: The user can back up their data
The system SHALL let the user save a backup, to a place they choose, containing the database and every file it lists, consistent as of one moment. A backup MUST NOT contain secrets. A backup that cannot be completed MUST be reported as failed and MUST NOT be left looking complete.

#### Scenario: Successful backup
- **WHEN** the user backs up their data
- **THEN** the backup contains the database and all recordings and other large files
- **AND** it contains no API keys or tokens

#### Scenario: Destination fails
- **WHEN** the destination runs out of space, is not writable or is disconnected during a backup
- **THEN** the user is told the backup failed
- **AND** no partial result is presented as a backup
- **AND** the app's own data is unchanged

#### Scenario: Listed file missing
- **WHEN** a listed file is missing at the time of a backup
- **THEN** the user is told which files could not be included
- **AND** the backup is not reported as complete

#### Scenario: Destination inside the data folder
- **WHEN** the user chooses a destination inside the app's data folder
- **THEN** the app refuses it and asks for another

### Requirement: The user can restore a backup
After explicit confirmation, the system SHALL replace the database and its files with those in a backup the user chooses. It replaces rather than merges. Restore MUST be available when the database is damaged. Secrets are not in backups, so stored credentials are left as they are.

#### Scenario: Successful restore
- **WHEN** the user confirms restoring a valid backup
- **THEN** the data and files are as they were when the backup was made
- **AND** a vendor whose credential is not in this computer's credential store is shown as not configured

#### Scenario: Backup from an older version
- **WHEN** the backup was written by an older app version
- **THEN** it is restored and upgraded

#### Scenario: Backup from a newer version
- **WHEN** the backup was written by a newer app version
- **THEN** it is refused and the current data is unchanged

#### Scenario: Invalid backup
- **WHEN** the chosen file is not a complete, readable backup
- **THEN** the app says so and the current data is unchanged

#### Scenario: Restore fails or is interrupted
- **WHEN** the disk fills, the backup becomes unreadable or the app stops during a restore
- **THEN** the data from before the restore is still there and usable as it was
- **AND** a mix of old and restored data is never used

#### Scenario: Restoring over a damaged database
- **WHEN** the user restores a backup while the database is damaged
- **THEN** the restored data is used
- **AND** the damaged database is kept aside in the data folder

#### Scenario: During a recording
- **WHEN** a recording is in progress
- **THEN** restore is unavailable and the app says why

### Requirement: The user can delete all app data
After explicit confirmation, the system SHALL delete the database, recordings and other large files, logs and stored credentials, and turn off start at login. The confirmation MUST state that this cannot be undone. Backups saved outside the data folder are not touched.

#### Scenario: Successful deletion
- **WHEN** the user confirms deleting all data
- **THEN** the database, large files, logs and stored credentials are gone
- **AND** the app next behaves as on first run

#### Scenario: Cancelled
- **WHEN** the user cancels at the confirmation
- **THEN** nothing is deleted

#### Scenario: Locked file on Windows
- **WHEN** another program on Windows holds a data file open during deletion
- **THEN** the app reports which items remain and does not claim that all data was deleted

#### Scenario: Permission denied on Linux
- **WHEN** a data file on Linux cannot be removed because of its permissions
- **THEN** the app reports which items remain and does not claim that all data was deleted

#### Scenario: Credential store unavailable
- **WHEN** stored credentials cannot be removed during deletion
- **THEN** the app says that credentials remain in the credential store
