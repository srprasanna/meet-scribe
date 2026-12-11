# provider-registry Specification

## Purpose

Gives every bring-your-own-key vendor, of any provider kind, one way to describe itself, be configured with the user's credentials and be tested.

## Requirements

### Requirement: Vendors are listed by provider kind
The system SHALL list available vendors by provider kind (transcription and LLM), showing for each its declared capabilities, the credentials it needs and whether it is configured. A kind with no vendors MUST be shown as having none.

#### Scenario: A vendor is available
- **WHEN** a vendor of the LLM kind is available
- **THEN** it is listed under that kind with its capabilities and required credentials

#### Scenario: No vendors yet
- **WHEN** no vendor of a kind is available
- **THEN** the app says none is available yet

#### Scenario: Invalid declaration
- **WHEN** a vendor's declaration is incomplete or invalid
- **THEN** that vendor is not offered
- **AND** the other vendors are listed normally

### Requirement: The user can add a vendor's credentials
The system SHALL ask for the credentials a vendor declares and keep the secret ones as the credential vault requires. A vendor is configured only when every required value is saved. Saving MUST NOT contact the vendor. Each vendor has one set of credentials.

#### Scenario: Saving credentials
- **WHEN** the user saves all required values
- **THEN** the vendor is shown as configured
- **AND** nothing is sent over the network

#### Scenario: Required value missing
- **WHEN** the user tries to save without a required value
- **THEN** nothing is saved and the missing value is identified

#### Scenario: Credential store fails
- **WHEN** a secret cannot be stored
- **THEN** the vendor is not shown as newly configured
- **AND** none of the values from that attempt are kept

### Requirement: The user can replace and remove a vendor's credentials
The system SHALL let the user replace or remove a configured vendor's credentials. Removing MUST delete both the secrets and the vendor's other saved settings.

#### Scenario: Replacing
- **WHEN** the user saves a new key for a configured vendor
- **THEN** later operations use the new key
- **AND** any earlier test result is no longer shown as current

#### Scenario: Removing
- **WHEN** the user removes a configured vendor
- **THEN** it is shown as not configured and its secrets are gone from the credential store

#### Scenario: Removal fails
- **WHEN** a secret cannot be deleted from the credential store
- **THEN** the user is told and the vendor is still shown as configured

### Requirement: The user can test a connection
When the user asks to test a configured vendor, and only then, the system SHALL send its credentials to that vendor and no other, and report the result. No meeting content is sent. A failed test MUST NOT change or remove the credentials.

#### Scenario: Success
- **WHEN** the user tests a vendor and it accepts the credentials
- **THEN** the app reports that the connection works

#### Scenario: Credentials rejected
- **WHEN** the vendor rejects the credentials
- **THEN** the app says they were rejected, without showing them

#### Scenario: Network unavailable
- **WHEN** the vendor cannot be reached or does not answer within 30 seconds
- **THEN** the app says it could not reach the vendor, as distinct from rejected credentials

#### Scenario: Vendor error
- **WHEN** the vendor answers with an error unrelated to the credentials, such as an outage or rate limit
- **THEN** the app reports a vendor error and does not call the credentials invalid

#### Scenario: Secret unreadable
- **WHEN** the stored secret cannot be read from the credential store
- **THEN** the app reports that and sends nothing to the vendor
