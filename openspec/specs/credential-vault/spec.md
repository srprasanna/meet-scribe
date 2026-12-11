# credential-vault Specification

## Purpose

Keeps the user's own API keys and OAuth tokens in the operating system's credential store, so that no Meet Scribe file ever holds them in a readable form.

## Requirements

### Requirement: Secrets are kept only in the OS credential store
The system SHALL store API keys and OAuth tokens only in the operating system's credential store. It MUST NOT write them to the app database, settings or other files, environment variables, or backups.

#### Scenario: Saving a secret on Windows
- **WHEN** the user saves an API key on Windows
- **THEN** the key is held in Windows Credential Manager for the current user
- **AND** no file written by the app contains the key

#### Scenario: Saving a secret on Linux
- **WHEN** the user saves an API key on a Linux desktop with an unlocked Secret Service provider
- **THEN** the key is held in that provider
- **AND** no file written by the app contains the key

#### Scenario: Secret survives a restart
- **WHEN** the user saves a secret, quits the app and starts it again
- **THEN** the secret is shown as stored and can be used without being entered again

### Requirement: No insecure fallback
When no usable credential store is available, the system MUST refuse to store a secret and SHALL say what is missing. It MUST NOT fall back to a file, database or environment variable, even if the user asks. Features that need no secret SHALL keep working.

#### Scenario: No Secret Service on Linux
- **WHEN** the user tries to save a secret on a Linux desktop with no Secret Service provider
- **THEN** the secret is not stored
- **AND** the message says that a Secret Service provider such as GNOME Keyring or KWallet is required

#### Scenario: Credential Manager unavailable on Windows
- **WHEN** the user tries to save a secret and Windows Credential Manager cannot be used
- **THEN** the secret is not stored
- **AND** the message says that Windows Credential Manager is unavailable

#### Scenario: Rest of the app without a credential store
- **WHEN** the app starts on a machine with no usable credential store
- **THEN** the app starts and its settings can be viewed and changed

### Requirement: A locked or failing credential store is reported
When the credential store is locked, denies access or fails, the system SHALL report that the operation did not happen and why. It MUST NOT report the secret as saved, nor treat an unreadable secret as one that was never configured.

#### Scenario: Locked store on Linux
- **WHEN** a secret is needed while the Linux keyring is locked and the user does not unlock it
- **THEN** the operation fails with a message that the keyring is locked
- **AND** the secret is still listed as configured

#### Scenario: Access fails on Windows
- **WHEN** Windows Credential Manager returns an error while the app reads a stored secret
- **THEN** the operation fails with a message that the stored credential could not be read
- **AND** the secret is not removed

#### Scenario: Retrying after unlocking
- **WHEN** the user unlocks the store and repeats the operation
- **THEN** it succeeds without restarting the app

### Requirement: Stored secrets are only ever shown masked
The system MUST NOT reveal a stored secret in full: not in the UI, in responses from the core, in error messages or in logs. It SHALL show that a secret is stored, with at most its last four characters, and no characters of a secret shorter than 12.

#### Scenario: Viewing a stored key
- **WHEN** the user opens the settings for a stored API key
- **THEN** the key appears masked with at most its last four characters
- **AND** there is no control that reveals or copies the full key

#### Scenario: Short secret
- **WHEN** a stored secret is shorter than 12 characters
- **THEN** it appears fully masked

#### Scenario: Error involving a secret
- **WHEN** an operation using a secret fails
- **THEN** the error shown and logged does not contain the secret

### Requirement: The user can replace a stored secret
The system SHALL let the user replace a stored secret with a new one. If saving the new value fails, the previous secret MUST remain stored and usable.

#### Scenario: Successful replacement
- **WHEN** the user saves a new value for a stored secret
- **THEN** later operations use only the new value

#### Scenario: Replacement fails
- **WHEN** the credential store rejects the new value
- **THEN** the user is told the secret was not changed
- **AND** the previous secret is still used

### Requirement: The user can remove a stored secret
The system SHALL let the user remove a stored secret, deleting it from the credential store. If it cannot be deleted, the system MUST say so and keep listing it.

#### Scenario: Successful removal
- **WHEN** the user removes a stored secret
- **THEN** it is no longer in Windows Credential Manager or the Linux Secret Service provider
- **AND** it is shown as not configured

#### Scenario: Removal fails
- **WHEN** the user removes a secret while the credential store is locked or unavailable
- **THEN** the user is told it was not removed
- **AND** it is still listed

#### Scenario: Already removed outside the app
- **WHEN** a secret was deleted using the operating system's own tools
- **THEN** the app shows it as not configured and asks for it again when needed

### Requirement: Long tokens are stored whole
The system SHALL store and return secrets of up to 16 KB unchanged, including OAuth tokens longer than a single credential store entry allows. A secret it cannot store whole MUST be rejected, never truncated.

#### Scenario: Long token on Windows
- **WHEN** an 8 KB token is stored on Windows and read back
- **THEN** it is identical to the original

#### Scenario: Long token on Linux
- **WHEN** an 8 KB token is stored on Linux and read back
- **THEN** it is identical to the original

#### Scenario: Partial write
- **WHEN** the credential store fails partway through saving a long token
- **THEN** the save is reported as failed
- **AND** no truncated or mixed value is ever returned
