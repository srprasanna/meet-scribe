# onboarding Specification

## Purpose

Guides a new user through first-run setup in steps that later features add to, without ever trapping the user in it.

## Requirements

### Requirement: Setup is offered on first run
On first run the system SHALL open a setup flow made of ordered steps. Once the flow has been completed or skipped, it MUST NOT open by itself again for the same steps.

#### Scenario: First run
- **WHEN** the app starts with no existing data
- **THEN** the window opens on the setup flow

#### Scenario: Later runs
- **WHEN** the user has completed or skipped setup and starts the app again
- **THEN** the setup flow does not open

### Requirement: Foundation setup steps
The flow SHALL include a check that the credential store is usable, the choice of start at login (off unless chosen) and the choice of automatic update checks (on unless turned off).

#### Scenario: Credential store check on Windows
- **WHEN** the check runs on Windows and Credential Manager is usable
- **THEN** the step shows that keys can be stored safely

#### Scenario: Credential store check on Linux
- **WHEN** the check runs on Linux with no usable Secret Service provider
- **THEN** the step says which kind of provider is needed and offers to check again
- **AND** the user can continue without it

#### Scenario: A choice cannot be applied
- **WHEN** turning on start at login fails
- **THEN** the step reports it, is not marked complete, and can be skipped

### Requirement: The user can skip and resume
The system SHALL let the user skip any step or leave the whole flow, SHALL remember progress across restarts and upgrades, and SHALL let the user return from Settings. Skipped steps MUST NOT be marked complete.

#### Scenario: Leaving partway
- **WHEN** the user leaves setup after the first step and later returns from Settings
- **THEN** the flow resumes at the first step not completed
- **AND** completed steps keep their answers

#### Scenario: Quit during setup
- **WHEN** the app is closed or crashes during setup
- **THEN** the next start resumes at the first step neither completed nor skipped

#### Scenario: Skipping a step
- **WHEN** the user skips a step
- **THEN** the flow moves on and that step is listed as not done

### Requirement: Later features can add steps
Setup steps SHALL be extensible by later features. When an upgrade adds steps, a user who already finished or skipped setup MUST be told about the new steps without being forced through the flow, and earlier progress MUST be kept.

#### Scenario: Upgrade adds a step
- **WHEN** a new version adds a step and the user had completed setup
- **THEN** the app shows that a new setup step is available
- **AND** the app stays usable without doing it

#### Scenario: New user after the upgrade
- **WHEN** a new user starts a version with added steps
- **THEN** those steps appear in their defined order

### Requirement: Calendar setup steps
The setup flow SHALL include steps to connect calendar accounts, to choose which of their calendars are watched, and to set the reminder lead time. Each step can be skipped, and a skipped step MUST NOT be marked complete. The choice of calendars is offered only after an account is connected.

#### Scenario: Connect during setup
- **WHEN** the user connects an account in the step
- **THEN** the account is listed and another can be added

#### Scenario: Choose calendars
- **WHEN** the user reaches the calendar choice with a connected account
- **THEN** its primary calendar is selected and the others can be added

#### Scenario: No account connected
- **WHEN** the user skipped connecting
- **THEN** the calendar choice is shown as not applicable and is not marked complete

#### Scenario: Sign-in fails during setup
- **WHEN** sign-in fails in the step
- **THEN** the step shows the state and next step for that failure, is not marked complete, and can be skipped

#### Scenario: Lead time
- **WHEN** the user sets the lead time
- **THEN** it is saved with the same limits as in settings

#### Scenario: Existing user after upgrade
- **WHEN** a user who finished setup starts the version that adds these steps
- **THEN** the app shows that new setup steps are available and stays usable without doing them
