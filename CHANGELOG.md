# Changelog

Each release has a `## <version>` section. The release workflow publishes that section as the
release notes, and the app shows them when an update is available.

## 0.1.0

First release: the app shell and the groundwork later features build on.

- Runs natively on x64 and ARM64, on Windows and Linux. Windows on ARM64 needs Windows 11. The
  Diagnostics page shows what the app and the computer are.
- Runs in the system tray. Closing the window hides it; Quit stops the app. A second launch
  brings the existing window forward.
- Starts at login if you turn it on in Settings.
- Credentials for providers are kept in the Windows Credential Manager or the Linux Secret
  Service, never in plain files. Settings shows a masked value and can test a connection.
- First-run setup walks through the credential store, start at login and update checks. You can
  skip it and resume it later from Settings.
- Backup and restore your data as a zip file, and delete all data from within the app.
- Diagnostics: open the log folder or export a diagnostics bundle with secrets removed. The app
  collects no telemetry.
- Checks for updates at startup and every 24 hours, tells you what changed, and installs only
  after you agree. Debian packages are not updated in place.
