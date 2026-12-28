# platform-support Specification

## Purpose

States which operating systems and processor architectures Meet Scribe is delivered for, and guarantees that what a user downloads runs natively on their computer and that each platform can be developed on.

## Requirements

### Requirement: Supported platforms
The system SHALL install, start and reach a ready core on x64 and ARM64 computers with: Windows 10 (2004 or later) and Windows 11 on x64, Windows 11 on ARM64, and Linux desktops running PipeWire on x64 and ARM64.

#### Scenario: Windows 11 on ARM64
- **WHEN** the user installs and starts the ARM64 build on a Windows 11 ARM64 computer
- **THEN** the window opens and the core reports that it is ready

#### Scenario: Linux on ARM64
- **WHEN** the user installs and starts the ARM64 build on a Linux ARM64 desktop
- **THEN** the window opens and the core reports that it is ready

#### Scenario: Existing x64 users
- **WHEN** a user on x64 Windows or x64 Linux updates to a release that adds ARM64
- **THEN** the app is updated with an x64 build and works as before

### Requirement: Builds are native throughout
Every program and native library delivered in a build, including those packed inside the core or placed in an installer, MUST have the architecture the build is for. The programs that only install or uninstall the app are exempt.

#### Scenario: Windows ARM64 build
- **WHEN** the installed Windows ARM64 app is running
- **THEN** the shell and the core both run as ARM64 processes, not under emulation

#### Scenario: Linux ARM64 build
- **WHEN** the installed Linux ARM64 app is running
- **THEN** the shell and the core both run as ARM64 processes

#### Scenario: Wrong architecture in a build
- **WHEN** the shell, the core, a library packed in the core or any other program or library in an installer has another architecture than the build is for
- **THEN** the automated build fails and names the file, the architecture found and the one expected
- **AND** none of that build's files are added to a release

### Requirement: The core is never packaged for the wrong architecture
Building the core MUST stop before anything is packaged when the Python interpreter's own architecture differs from the Rust target's. The error SHALL name both architectures and say how to get a matching interpreter. The computer's architecture MUST NOT decide the result.

#### Scenario: x64 Python on a Windows ARM64 computer
- **WHEN** the core is built with x64 Python and an ARM64 Rust target on a Windows ARM64 computer
- **THEN** the build stops with an error naming x64 and ARM64
- **AND** no core file is written or replaced

#### Scenario: Mismatch on Linux
- **WHEN** the Python interpreter and the Rust target differ in architecture on Linux
- **THEN** the build stops with the same kind of error, with instructions for Linux

#### Scenario: Interpreter and Linux kernel disagree
- **WHEN** Linux reports another architecture for the computer than the Python interpreter was built for
- **THEN** the interpreter's own architecture is the one compared

#### Scenario: Left-over core file
- **WHEN** a core file from an earlier build has another architecture than its name states
- **THEN** building the installers stops and names the file

#### Scenario: x64 tools throughout on an ARM64 computer
- **WHEN** both the Python interpreter and the Rust target are x64 on an ARM64 computer
- **THEN** the build goes ahead and produces an x64 core

#### Scenario: Unknown architecture
- **WHEN** the interpreter or the Rust target has an architecture that is not supported
- **THEN** the build stops and names it

### Requirement: Installers for every platform
Each release SHALL offer NSIS and MSI installers for Windows x64, an NSIS installer for Windows ARM64, and a deb package and an AppImage for each of Linux x64 and Linux ARM64. Each file name MUST state the architecture.

#### Scenario: Choosing a Windows installer
- **WHEN** a user looks at the Windows files of a release
- **THEN** each name contains `x64` or `arm64`

#### Scenario: Choosing a Linux package
- **WHEN** a user looks at the Linux files of a release
- **THEN** each name contains `amd64` for x64, or `arm64` or `aarch64` for ARM64

#### Scenario: A name without its architecture
- **WHEN** a build produces an installer whose name does not state the build's architecture
- **THEN** the automated build fails

### Requirement: The Windows ARM64 installer runs only on ARM64
The Windows ARM64 installer MUST refuse to install on a computer that is not ARM64, before it changes or removes anything. Unless it runs silently or as an unattended update, it SHALL say that the x64 installer is needed.

#### Scenario: x64 computer with Meet Scribe installed
- **WHEN** the ARM64 installer is started on an x64 computer that has the x64 app
- **THEN** it stops with an error
- **AND** the installed x64 app still starts and works

#### Scenario: Silent install on an x64 computer
- **WHEN** the ARM64 installer is run silently on an x64 computer
- **THEN** it ends with a failure code and installs nothing

#### Scenario: ARM64 computer
- **WHEN** the ARM64 installer is started on a Windows 11 ARM64 computer
- **THEN** it installs the app

### Requirement: The release feed covers every platform
The release feed of a release SHALL hold an entry with a download address and signature for each of Windows x64, Windows ARM64, Linux x64 and Linux ARM64, whatever order the builds finish in.

#### Scenario: Builds finish in any order
- **WHEN** the four platform builds of a release finish in any order, or at the same time
- **THEN** the feed holds all four platforms
- **AND** each entry points to a file for that platform

#### Scenario: One build fails
- **WHEN** the build for one platform fails
- **THEN** the release holds no feed, including one from an earlier run
- **AND** the release stays an unpublished draft

#### Scenario: A signature is missing
- **WHEN** an update file for a platform has no signature
- **THEN** producing the feed fails and names the platform

#### Scenario: Release is not published automatically
- **WHEN** all builds and the feed are complete
- **THEN** the release is still a draft until the maintainer publishes it

#### Scenario: Release already published
- **WHEN** the release build runs again for a version that is already published
- **THEN** it fails and changes nothing in that release

### Requirement: Every supported platform can be developed on
The project SHALL document how to set up, test, build and run it natively on Windows and Linux, on x64 and ARM64. Every native dependency MUST support all four targets.

#### Scenario: Setting up Windows ARM64
- **WHEN** a developer follows the setup steps on a Windows 11 ARM64 computer
- **THEN** the full local check passes and the build produces an ARM64 installer
- **AND** the steps say how to confirm that each tool is ARM64

#### Scenario: Setting up Linux ARM64
- **WHEN** the documented packages and tools are installed on Linux ARM64
- **THEN** the checks pass and the build produces ARM64 packages

#### Scenario: Wrong Python on Windows ARM64
- **WHEN** the project's environment uses x64 Python on a Windows ARM64 computer
- **THEN** the setup steps say how to detect this and switch to ARM64 Python

#### Scenario: Dependency without ARM64 support
- **WHEN** a native dependency does not support one of the four targets
- **THEN** the automated checks fail on that platform
