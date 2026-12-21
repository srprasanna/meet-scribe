# Spec Delta

## ADDED Requirements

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
