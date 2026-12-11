//! The main window's life (design D5): closing it only hides it, and the app ends only
//! through Quit.

use std::ffi::OsString;

use tauri::{AppHandle, Manager, Window, WindowEvent};

use crate::core_process;

const MAIN_WINDOW: &str = "main";

/// Passed by the start-at-login entry, which must open no window.
pub const AUTOSTART_FLAG: &str = "--autostart";

/// Whether a launch with these arguments leaves the window hidden.
pub fn start_hidden(args: &[String]) -> bool {
    args.iter().any(|arg| arg == AUTOSTART_FLAG)
}

/// The arguments to restart with: the start-at-login flag is left out, because a restart that
/// the user asked for in a visible window must come back visible.
pub fn restart_args(args: &[OsString]) -> Vec<OsString> {
    args.iter()
        .filter(|arg| arg.as_os_str() != AUTOSTART_FLAG)
        .cloned()
        .collect()
}

/// Starts the app again, for the end of an update on a platform whose installer does not.
#[tauri::command]
pub fn relaunch_app(app: AppHandle) {
    let mut env = app.env();
    env.args_os = restart_args(&env.args_os);
    tauri::process::restart(&env)
}

fn hides_on_close(label: &str) -> bool {
    label == MAIN_WINDOW
}

pub fn show_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN_WINDOW) {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

/// Only a user's request to close arrives here as `CloseRequested`; quitting, restarting
/// for an update and the end of the OS session do not, so none of them is held back.
pub fn on_event(window: &Window, event: &WindowEvent) {
    if let WindowEvent::CloseRequested { api, .. } = event
        && hides_on_close(window.label())
    {
        api.prevent_close();
        if let Err(e) = window.hide() {
            log::warn!("could not hide the window: {e}");
        }
    }
}

/// Ends the app once the core has had its chance to shut down, whether or not the window is
/// showing. Returns at once, so the main thread is never held up.
#[tauri::command]
pub fn quit_app(app: AppHandle) {
    if let Some(window) = app.get_webview_window(MAIN_WINDOW) {
        let _ = window.hide();
    }
    tauri::async_runtime::spawn(async move {
        core_process::quit(&app).await;
        app.exit(0);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(ToString::to_string).collect()
    }

    #[test]
    fn hidden_only_for_autostart() {
        assert!(start_hidden(&args(&["app", "--autostart"])));
        assert!(!start_hidden(&args(&["app"])));
    }

    #[test]
    fn a_restart_drops_the_autostart_flag_and_nothing_else() {
        let args: Vec<OsString> = ["app", "--autostart", "--autostart-later", "x"]
            .map(OsString::from)
            .to_vec();
        let kept: Vec<OsString> = ["app", "--autostart-later", "x"].map(OsString::from).to_vec();
        assert_eq!(restart_args(&args), kept);
        assert_eq!(restart_args(&[]), Vec::<OsString>::new());
    }

    #[test]
    fn a_flag_that_only_resembles_autostart_does_not_hide() {
        assert!(!start_hidden(&args(&["app", "--autostart-later"])));
        assert!(!start_hidden(&[]));
    }

    #[test]
    fn closing_hides_the_main_window_only() {
        assert!(hides_on_close("main"));
        assert!(!hides_on_close("other"));
    }
}
