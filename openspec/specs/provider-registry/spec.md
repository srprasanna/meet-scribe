# provider-registry Specification

## Purpose

Gives every bring-your-own-key vendor, of any provider kind, one way to describe itself, be configured with the user's credentials and be tested.

## Requirements

### Requirement: Vendors are listed by provider kind
The system SHALL list available vendors by provider kind (transcription, LLM and calendar), showing for each its declared capabilities, the credentials or sign-in it needs and whether it is configured. A kind with no vendors MUST be shown as having none.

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
The system SHALL ask for the credentials a vendor declares and keep the secret ones as the credential vault requires. A vendor is configured only when every required value is saved. Saving MUST NOT contact the vendor. Each key-based vendor has one set of credentials; a vendor with accounts has one set per account.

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

### Requirement: Calendar is a provider kind
The system SHALL offer calendar vendors as a provider kind alongside transcription and LLM, so that adding a vendor means adding one vendor module and nothing else. A caller MUST use a vendor only through its declared capabilities.

#### Scenario: Calendar vendors listed
- **WHEN** the calendar vendors are listed
- **THEN** each available vendor is shown with its name and capabilities

#### Scenario: A vendor is added later
- **WHEN** a new calendar vendor module is added
- **THEN** it appears in the list, can sign in, sync and be reminded about without any change to the callers

#### Scenario: Undeclared capability
- **WHEN** a caller asks a vendor for something it did not declare
- **THEN** the system reports that the vendor does not support it

### Requirement: A vendor can declare an OAuth sign-in
The system SHALL let a vendor declare a sign-in with the user's account instead of credential fields. The declaration states the sign-in and token addresses, the permissions asked, and the app registration values the user supplies, each marked secret or not. A declaration that has both credential fields and a sign-in, or neither, MUST be refused.

#### Scenario: OAuth vendor listed
- **WHEN** a vendor with an OAuth sign-in is listed
- **THEN** it shows the registration values it needs and that it signs in through the browser

#### Scenario: Invalid declaration
- **WHEN** a declaration has both credential fields and a sign-in, or neither
- **THEN** that vendor is not offered and the others are listed normally

#### Scenario: Registration value kinds
- **WHEN** a registration value is marked secret
- **THEN** it is kept only in the credential vault and shown only masked

### Requirement: A vendor can have several connected accounts
The system SHALL let a vendor that declares so have any number of connected accounts, each with its own registration values and tokens. Operations on one account MUST NOT change another. Vendors that do not declare it keep exactly one set of credentials.

#### Scenario: Two accounts, one vendor
- **WHEN** two accounts of one vendor are connected
- **THEN** each can be used, reconnected and removed on its own

#### Scenario: Key-based vendor
- **WHEN** a transcription or LLM vendor is configured twice
- **THEN** the second save replaces the first, as before

### Requirement: A default app registration can be added later
The system SHALL read an OAuth vendor's registration values from the account, and fall back to a registration built into the app only if the vendor declares one. Callers MUST NOT need to know which was used.

#### Scenario: No built-in registration
- **WHEN** a vendor declares no built-in registration
- **THEN** the user must supply the values, and sign-in without them is refused

#### Scenario: Built-in registration declared
- **WHEN** a vendor declares a built-in registration and the user supplies none
- **THEN** sign-in uses the built-in one and everything else behaves the same
