//! The tray icon and its menu (design D4, D7). The core decides the contents; the shell
//! parses and renders them, with a fixed menu of its own for when the core is not ready.

use std::collections::{HashMap, HashSet};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Mutex;

use serde::Deserialize;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager};

use crate::core_process::{self, CoreState, CoreStatus};
use crate::window;

pub const NAVIGATE_EVENT: &str = "ui://navigate";

#[derive(Clone, Copy, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum TrayAction {
    Open,
    Navigate,
    Quit,
    Retry,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct TrayItem {
    pub id: String,
    pub label: String,
    pub action: TrayAction,
    pub page: Option<String>,
    /// Only the shell's own status line is disabled; the protocol has no such field.
    #[serde(skip)]
    pub disabled: bool,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct TrayModel {
    pub items: Vec<TrayItem>,
}

/// What a click asks for.
#[derive(Debug, PartialEq)]
enum TrayCommand {
    Open,
    Navigate(Option<String>),
    Quit,
    Retry,
}

/// Returns `None` for anything that is not a complete, well-formed `TRAY` line.
pub fn parse_menu(line: &str) -> Option<TrayModel> {
    serde_json::from_str(line.trim().strip_prefix("TRAY ")?).ok()
}

/// The core's menu while it is ready, otherwise the fallback. A core menu with no way to
/// quit is never used.
pub fn menu_for(status: &CoreStatus, core: Option<&TrayModel>) -> TrayModel {
    if let (CoreStatus::Ready, Some(menu)) = (status, core)
        && menu.items.iter().any(|i| i.action == TrayAction::Quit)
    {
        return menu.clone();
    }
    fallback(matches!(status, CoreStatus::Failed { .. }))
}

fn fallback(failed: bool) -> TrayModel {
    let item = |id: &str, label: &str, action, page: Option<&str>| TrayItem {
        id: id.into(),
        label: label.into(),
        action,
        page: page.map(Into::into),
        disabled: false,
    };
    let mut items = Vec::new();
    if failed {
        items.push(TrayItem {
            disabled: true,
            ..item("status", "Meet Scribe core failed", TrayAction::Open, None)
        });
        items.push(item("retry", "Try again", TrayAction::Retry, None));
    }
    items.push(item("open", "Open", TrayAction::Open, None));
    items.push(item(
        "settings",
        "Settings",
        TrayAction::Navigate,
        Some("/settings"),
    ));
    items.push(item("quit", "Quit", TrayAction::Quit, None));
    TrayModel { items }
}

/// The native menu id carries the whole command, so a click means what its item meant even
/// if the menu has been rebuilt since. The core's own id goes last: it only tells items apart.
fn menu_id(item: &TrayItem) -> String {
    let action = match item.action {
        _ if item.disabled => "none",
        TrayAction::Open => "open",
        TrayAction::Navigate => "navigate",
        TrayAction::Quit => "quit",
        TrayAction::Retry => "retry",
    };
    let page = item.page.as_deref().unwrap_or_default();
    format!("{action}\n{page}\n{}", item.id)
}

fn command_for(menu_id: &str) -> Option<TrayCommand> {
    let mut parts = menu_id.splitn(3, '\n');
    let (action, page, _id) = (parts.next()?, parts.next()?, parts.next()?);
    match action {
        "open" => Some(TrayCommand::Open),
        "navigate" => Some(TrayCommand::Navigate(
            Some(page).filter(|p| !p.is_empty()).map(Into::into),
        )),
        "quit" => Some(TrayCommand::Quit),
        "retry" => Some(TrayCommand::Retry),
        _ => None,
    }
}

/// The one native menu the tray ever has. It is changed in place and its items are reused,
/// so a click on an open or just replaced menu still reaches the app.
struct NativeMenu {
    menu: Menu<tauri::Wry>,
    /// Only locked on the main thread.
    rendered: Mutex<Rendered>,
}

#[derive(Default)]
struct Rendered {
    items: HashMap<String, MenuItem<tauri::Wry>>,
    model: Option<TrayModel>,
}

/// Adds the tray icon. A desktop that cannot have one is logged and the app carries on:
/// launching it again still opens the window.
pub fn create(app: &AppHandle) {
    if let Err(reason) = guard(|| build(app)) {
        log::warn!("no tray icon: {reason}");
    }
}

/// On Linux a missing appindicator library panics instead of returning an error.
fn guard<T, E: ToString>(create: impl FnOnce() -> Result<T, E>) -> Result<T, String> {
    match catch_unwind(AssertUnwindSafe(create)) {
        Ok(result) => result.map_err(|e| e.to_string()),
        Err(panic) => Err(panic
            .downcast_ref::<&str>()
            .map(ToString::to_string)
            .or_else(|| panic.downcast_ref::<String>().cloned())
            .unwrap_or_else(|| "tray creation panicked".into())),
    }
}

fn build(app: &AppHandle) -> tauri::Result<()> {
    let menu = Menu::new(app)?;
    let mut builder = TrayIconBuilder::new()
        .tooltip("Meet Scribe")
        .menu(&menu)
        .on_menu_event(|app, event| {
            if let Some(command) = command_for(event.id().as_ref()) {
                run(app, command);
            }
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    app.manage(NativeMenu {
        menu,
        rendered: Mutex::default(),
    });
    refresh(app);
    Ok(())
}

/// Shows the menu that fits the core's state now. Safe to call from any thread.
pub fn refresh(app: &AppHandle) {
    // The state is read on the main thread, so the last render always has the latest state.
    on_main_thread(app, |app| {
        apply(app, &app.state::<CoreState>().tray_model());
    });
}

/// Replaces the tray menu's items. Does nothing without a tray icon.
pub fn apply(app: &AppHandle, model: &TrayModel) {
    let model = model.clone();
    on_main_thread(app, move |app| {
        if let Some(native) = app.try_state::<NativeMenu>()
            && let Err(e) = render(app, &native, model)
        {
            log::warn!("could not update the tray menu: {e}");
        }
    });
}

/// Runs at once when already on the main thread, and is otherwise queued without waiting,
/// so no caller can deadlock against the main thread.
fn on_main_thread(app: &AppHandle, task: impl FnOnce(&AppHandle) + Send + 'static) {
    let handle = app.clone();
    if let Err(e) = app.run_on_main_thread(move || task(&handle)) {
        log::debug!("tray not updated: {e}");
    }
}

fn render(app: &AppHandle, native: &NativeMenu, model: TrayModel) -> tauri::Result<()> {
    let Ok(mut rendered) = native.rendered.lock() else {
        return Ok(());
    };
    if rendered.model.as_ref() == Some(&model) {
        return Ok(());
    }
    // Forgotten until the whole menu is in place, so a failed render is tried again.
    rendered.model = None;
    while native.menu.remove_at(0)?.is_some() {}
    let mut added = HashSet::new();
    for item in &model.items {
        let id = menu_id(item);
        if !added.insert(id.clone()) {
            continue;
        }
        let entry = match rendered.items.get(&id) {
            Some(entry) => {
                entry.set_text(&item.label)?;
                entry.clone()
            }
            None => {
                let entry = MenuItem::with_id(app, &id, &item.label, !item.disabled, None::<&str>)?;
                rendered.items.insert(id, entry.clone());
                entry
            }
        };
        native.menu.append(&entry)?;
    }
    rendered.model = Some(model);
    Ok(())
}

fn run(app: &AppHandle, command: TrayCommand) {
    match command {
        TrayCommand::Open => window::show_main(app),
        TrayCommand::Navigate(page) => {
            window::show_main(app);
            if let Some(page) = page
                && let Err(e) = app.emit(NAVIGATE_EVENT, page)
            {
                log::warn!("could not open the page: {e}");
            }
        }
        TrayCommand::Quit => window::quit_app(app.clone()),
        TrayCommand::Retry => core_process::retry_from_tray(app),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_a_menu() {
        let line = r#"TRAY {"items":[{"id":"open","label":"Open","action":"open"}]}"#;
        assert_eq!(parse_menu(line).map(|m| m.items.len()), Some(1));
    }

    #[test]
    fn parses_every_action_and_a_page_from_a_crlf_line() {
        let line = concat!(
            r#"TRAY {"items":[{"id":"a","label":"A","action":"open"},"#,
            r#"{"id":"b","label":"B","action":"navigate","page":"/settings"},"#,
            r#"{"id":"c","label":"C","action":"quit"},"#,
            r#"{"id":"d","label":"D","action":"retry"}]}"#,
            "\r\n"
        );
        assert_eq!(parse_menu(line).map(|m| m.items.len()), Some(4));
    }

    #[test]
    fn ignores_garbage() {
        for l in [
            "TRAY nope",
            "TRAY {}",
            r#"TRAY {"items":[{"id":"x","label":"X","action":"format-disk"}]}"#,
            "hello",
        ] {
            assert!(parse_menu(l).is_none());
        }
    }

    const MENU: &str = concat!(
        r#"TRAY {"items":[{"id":"open","label":"Open","action":"open"},"#,
        r#"{"id":"update","label":"Update","action":"navigate","page":"/settings/updates"},"#,
        r#"{"id":"quit","label":"Quit","action":"quit"}]}"#
    );

    fn core_menu(line: &str) -> TrayModel {
        parse_menu(line).expect("a valid TRAY line")
    }

    fn labels(model: &TrayModel) -> Vec<&str> {
        model.items.iter().map(|i| i.label.as_str()).collect()
    }

    fn failed() -> CoreStatus {
        CoreStatus::Failed {
            reason: "boom".into(),
            log_dir: "logs".into(),
        }
    }

    #[test]
    fn a_ready_core_decides_the_menu() {
        let m = core_menu(MENU);
        assert_eq!(menu_for(&CoreStatus::Ready, Some(&m)), m);
    }

    #[test]
    fn a_core_that_is_not_ready_gets_the_fallback_menu() {
        let m = core_menu(MENU);
        for status in [CoreStatus::Starting, CoreStatus::Restarting { attempt: 1 }] {
            assert_eq!(labels(&menu_for(&status, Some(&m))), ["Open", "Settings", "Quit"]);
        }
        assert_eq!(
            labels(&menu_for(&failed(), Some(&m)))[0],
            "Meet Scribe core failed"
        );
        assert_eq!(
            labels(&menu_for(&CoreStatus::Ready, None)),
            ["Open", "Settings", "Quit"]
        );
    }

    #[test]
    fn a_failed_core_offers_retry() {
        let menu = menu_for(&failed(), None);
        let ids: Vec<&str> = menu.items.iter().map(|i| i.id.as_str()).collect();
        for id in ["open", "settings", "quit", "retry"] {
            assert!(ids.contains(&id), "{id} is missing");
        }
        assert!(menu.items[0].disabled);
        assert_eq!(command_for(&menu_id(&menu.items[0])), None);
    }

    #[test]
    fn a_core_menu_without_quit_is_not_used() {
        for line in [
            r#"TRAY {"items":[]}"#,
            r#"TRAY {"items":[{"id":"open","label":"Open","action":"open"}]}"#,
        ] {
            let menu = menu_for(&CoreStatus::Ready, Some(&core_menu(line)));
            assert_eq!(labels(&menu), ["Open", "Settings", "Quit"]);
        }
    }

    #[test]
    fn a_click_carries_its_own_command() {
        let line = concat!(
            r#"TRAY {"items":[{"id":"a","label":"A","action":"open"},"#,
            r#"{"id":"b","label":"B","action":"navigate","page":"/settings"},"#,
            r#"{"id":"c","label":"C","action":"navigate"},"#,
            r#"{"id":"d","label":"D","action":"quit"},"#,
            r#"{"id":"e\nf","label":"E","action":"retry"}]}"#
        );
        let commands: Vec<_> = core_menu(line)
            .items
            .iter()
            .map(|i| command_for(&menu_id(i)))
            .collect();
        assert_eq!(
            commands,
            [
                Some(TrayCommand::Open),
                Some(TrayCommand::Navigate(Some("/settings".into()))),
                Some(TrayCommand::Navigate(None)),
                Some(TrayCommand::Quit),
                Some(TrayCommand::Retry),
            ]
        );
    }

    #[test]
    fn unknown_menu_ids_do_nothing() {
        for id in ["", "quit", "copy", "format-disk\n\nx"] {
            assert_eq!(command_for(id), None);
        }
    }

    #[test]
    fn a_panic_while_creating_the_tray_is_an_error() {
        let result = guard(|| -> Result<(), String> { panic!("no appindicator library") });
        assert!(result.is_err_and(|e| e.contains("no appindicator library")));
        assert_eq!(guard(|| Ok::<_, String>(1)), Ok(1));
    }
}
