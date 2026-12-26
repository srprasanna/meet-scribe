# Spec Delta

## ADDED Requirements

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
