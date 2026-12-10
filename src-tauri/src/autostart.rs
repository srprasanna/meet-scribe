//! Start at login (design D5). The plugin owns the registration, and what the OS will do is
//! the only record of the setting: nothing here creates an entry the user has not turned on.

use std::{io, path::Path};

use tauri::{AppHandle, Manager, Wry, plugin::TauriPlugin};
use tauri_plugin_autostart::ManagerExt;

use crate::window;

/// The entry starts the app with the flag that keeps its window hidden.
pub fn plugin() -> TauriPlugin<Wry> {
    tauri_plugin_autostart::Builder::new()
        .arg(window::AUTOSTART_FLAG)
        .build()
}

/// A Linux desktop may turn an entry off by editing it rather than removing it, which the
/// plugin still reports as on.
fn disabled_in_entry(entry: &str) -> bool {
    entry
        .lines()
        .filter_map(|line| line.split_once('='))
        .any(|(key, value)| {
            matches!(
                (key.trim(), value.trim()),
                ("Hidden", "true") | ("X-GNOME-Autostart-enabled", "false")
            )
        })
}

fn entry_blocked(file: &Path) -> io::Result<bool> {
    match std::fs::read_to_string(file) {
        Ok(entry) => Ok(disabled_in_entry(&entry)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e),
    }
}

/// Whether the desktop has turned the entry off. On Windows the plugin sees this itself.
fn blocked(app: &AppHandle) -> Result<bool, String> {
    if !cfg!(target_os = "linux") {
        return Ok(false);
    }
    // Where, and under which name, the plugin writes the entry.
    let file = app
        .path()
        .home_dir()
        .map_err(|e| e.to_string())?
        .join(".config/autostart")
        .join(format!("{}.desktop", app.package_info().name));
    entry_blocked(&file).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn autostart_blocked(app: AppHandle) -> Result<bool, String> {
    blocked(&app)
}

fn should_refresh(appimage: bool, registered: bool, blocked: bool) -> bool {
    appimage && registered && !blocked
}

/// A moved AppImage leaves the entry pointing at its old path, so an entry that is on is
/// written again. Anything that cannot be read counts as not on.
pub fn refresh_entry(app: &AppHandle) {
    let appimage = std::env::var_os("APPIMAGE").is_some();
    let manager = app.autolaunch();
    let registered = matches!(manager.is_enabled(), Ok(true));
    if should_refresh(appimage, registered, blocked(app).unwrap_or(true))
        && let Err(e) = manager.enable()
    {
        log::warn!("could not refresh the start-at-login entry: {e}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const WRITTEN: &str = "[Desktop Entry]\nType=Application\nName=Meet Scribe\n\
        Exec=\"/opt/Meet Scribe.AppImage\" --autostart\nTerminal=false";

    #[test]
    fn an_entry_as_the_plugin_writes_it_is_on() {
        assert!(!disabled_in_entry(WRITTEN));
    }

    #[test]
    fn a_desktop_can_turn_an_entry_off_without_removing_it() {
        for line in [
            "Hidden=true",
            "X-GNOME-Autostart-enabled=false",
            "Hidden = true\r",
        ] {
            assert!(disabled_in_entry(&format!("{WRITTEN}\n{line}\n")), "{line}");
        }
        for line in ["Hidden=false", "X-GNOME-Autostart-enabled=true", "#Hidden=true"] {
            assert!(!disabled_in_entry(&format!("{WRITTEN}\n{line}\n")), "{line}");
        }
    }

    #[test]
    fn no_entry_is_not_a_blocked_one_but_an_unreadable_one_is_an_error() {
        let missing = std::env::temp_dir().join("meet-scribe-no-such-entry.desktop");
        assert!(matches!(entry_blocked(&missing), Ok(false)));
        // Not text, so it cannot be read as an entry.
        let binary = Path::new(env!("CARGO_MANIFEST_DIR")).join("icons/icon.ico");
        assert!(entry_blocked(&binary).is_err());
    }

    #[test]
    fn only_a_moved_appimage_entry_that_is_on_is_written_again() {
        assert!(should_refresh(true, true, false));
        assert!(!should_refresh(false, true, false));
        // Never creates an entry, nor undoes the user turning it off.
        assert!(!should_refresh(true, false, false));
        assert!(!should_refresh(true, true, true));
    }
}
