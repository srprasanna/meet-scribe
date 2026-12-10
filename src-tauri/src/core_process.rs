//! Starts the Python core, reads its READY line, restarts it if it dies, and hands the
//! endpoint (base URL + per-launch token) to the UI via the `core_endpoint` command.
//!
//! Dev builds run `uv run python -m scribe` from the repo root; release builds run the
//! bundled `scribe-core` sidecar (see scripts/build_sidecar.py and tauri.bundle.conf.json).

use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::utils::config::BundleType;
use tauri::utils::platform::bundle_type;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_shell::ShellExt;
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tokio::sync::watch;

use crate::tray::{self, TrayModel};

const TOKEN_ENV: &str = "SCRIBE_CORE_TOKEN";
const DATA_DIR_ENV: &str = "SCRIBE_DATA_DIR";
const INSTALL_TYPE_ENV: &str = "SCRIBE_INSTALL_TYPE";
const MAX_RESTARTS: u32 = 5;
const READY_TIMEOUT: Duration = Duration::from_secs(20);

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CoreEndpoint {
    base_url: String,
    token: String,
}

#[derive(Clone, Debug, Default, Serialize)]
#[serde(tag = "state", rename_all = "camelCase")]
pub enum CoreStatus {
    #[default]
    Starting,
    Ready,
    Restarting {
        attempt: u32,
    },
    Failed {
        reason: String,
    },
}

#[derive(Deserialize)]
struct ReadyLine {
    port: u16,
}

pub struct CoreState {
    endpoint: watch::Sender<Option<CoreEndpoint>>,
    child: Mutex<Option<CommandChild>>,
    status: Mutex<CoreStatus>,
    /// The latest menu the running core sent.
    menu: Mutex<Option<TrayModel>>,
}

impl Default for CoreState {
    fn default() -> Self {
        Self {
            endpoint: watch::channel(None).0,
            child: Mutex::new(None),
            status: Mutex::default(),
            menu: Mutex::new(None),
        }
    }
}

impl CoreState {
    fn set_status(&self, status: CoreStatus) {
        if let Ok(mut slot) = self.status.lock() {
            *slot = status;
        }
    }

    fn set_menu(&self, menu: TrayModel) {
        if let Ok(mut slot) = self.menu.lock() {
            *slot = Some(menu);
        }
    }

    /// A menu belongs to the core that sent it, not to the next one.
    fn forget_menu(&self) {
        if let Ok(mut slot) = self.menu.lock() {
            *slot = None;
        }
    }

    /// What the tray should show now.
    pub fn tray_model(&self) -> TrayModel {
        let status = self.status.lock().map(|s| s.clone()).unwrap_or_default();
        let menu = self.menu.lock().ok().and_then(|m| m.clone());
        tray::menu_for(&status, menu.as_ref())
    }
}

/// Waits until the core is ready, then returns where to reach it.
#[tauri::command]
pub async fn core_endpoint(state: tauri::State<'_, CoreState>) -> Result<CoreEndpoint, String> {
    let mut rx = state.endpoint.subscribe();
    let ready = tokio::time::timeout(READY_TIMEOUT, rx.wait_for(Option::is_some))
        .await
        .map_err(|_| "core did not become ready in time".to_string())?
        .map_err(|e| e.to_string())?;
    ready.clone().ok_or_else(|| "core endpoint missing".to_string())
}

pub fn start(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let mut attempt = 0;
        emit_status(&app, CoreStatus::Starting);
        loop {
            let result = run_once(&app).await;
            app.state::<CoreState>().forget_menu();
            match result {
                Ok(()) => {
                    // clean exit requested by the shell
                    tray::refresh(&app);
                    return;
                }
                Err(reason) => {
                    log::warn!("core exited: {reason}");
                    clear_endpoint(&app);
                    attempt += 1;
                    if attempt > MAX_RESTARTS {
                        emit_status(&app, CoreStatus::Failed { reason });
                        return;
                    }
                    // Before the delay: the core is already gone.
                    emit_status(&app, CoreStatus::Restarting { attempt });
                    tokio::time::sleep(Duration::from_secs(1 << attempt.min(4))).await;
                }
            }
        }
    });
}

/// The tray's "Try again". Supervision (task 5.3) fills this in.
pub fn retry_core(_app: &AppHandle) {
    log::warn!("retrying the core is not available yet");
}

pub fn stop(app: &AppHandle) {
    let state = app.state::<CoreState>();
    let child = state.child.lock().ok().and_then(|mut c| c.take());
    if let Some(child) = child {
        let _ = child.kill();
    }
}

async fn run_once(app: &AppHandle) -> Result<(), String> {
    let token = new_token()?;
    // Empty means "no data folder": the core reports that instead of storing data elsewhere.
    let data_dir = data_dir(app).unwrap_or_else(|e| {
        log::warn!("{e}");
        PathBuf::new()
    });
    let command = core_command(app)?
        .env(TOKEN_ENV, &token)
        .env(DATA_DIR_ENV, data_dir)
        .env(INSTALL_TYPE_ENV, install_type_name(bundle_type()));
    let (mut events, child) = command.spawn().map_err(|e| format!("spawn failed: {e}"))?;
    if let Ok(mut slot) = app.state::<CoreState>().child.lock() {
        *slot = Some(child);
    }

    let mut stdout_buf = String::new();
    while let Some(event) = events.recv().await {
        match event {
            CommandEvent::Stdout(bytes) => {
                stdout_buf.push_str(&String::from_utf8_lossy(&bytes));
                while let Some(pos) = stdout_buf.find('\n') {
                    let line: String = stdout_buf.drain(..=pos).collect();
                    if let Some(json) = line.trim().strip_prefix("READY ") {
                        let ready: ReadyLine =
                            serde_json::from_str(json).map_err(|e| format!("bad READY line: {e}"))?;
                        set_endpoint(
                            app,
                            CoreEndpoint {
                                base_url: format!("http://127.0.0.1:{}", ready.port),
                                token: token.clone(),
                            },
                        );
                        log::info!("core ready");
                        emit_status(app, CoreStatus::Ready);
                    } else if let Some(menu) = tray::parse_menu(&line) {
                        app.state::<CoreState>().set_menu(menu);
                        tray::refresh(app);
                    }
                }
            }
            // Core logs go to stderr; never forward them at INFO (they may name meetings).
            CommandEvent::Stderr(bytes) => {
                log::debug!("core: {}", String::from_utf8_lossy(&bytes).trim_end())
            }
            CommandEvent::Error(e) => log::warn!("core error: {e}"),
            CommandEvent::Terminated(payload) => {
                return if payload.code == Some(0) {
                    Ok(())
                } else {
                    Err(format!(
                        "terminated with code {:?} signal {:?}",
                        payload.code, payload.signal
                    ))
                };
            }
            _ => {}
        }
    }
    Err("core event stream closed".into())
}

#[cfg(debug_assertions)]
fn core_command(app: &AppHandle) -> Result<tauri_plugin_shell::process::Command, String> {
    let repo_root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("..");
    Ok(app
        .shell()
        .command("uv")
        .args(["run", "python", "-m", "scribe"])
        .current_dir(repo_root))
}

#[cfg(not(debug_assertions))]
fn core_command(app: &AppHandle) -> Result<tauri_plugin_shell::process::Command, String> {
    app.shell()
        .sidecar("scribe-core")
        .map_err(|e| format!("sidecar not found: {e}"))
}

/// The app's data folder (design D9). Debug builds use a `dev` subfolder so development
/// never touches installed data.
pub fn data_dir(app: &AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .app_local_data_dir()
        .map_err(|e| format!("no local data folder: {e}"))?;
    Ok(if cfg!(debug_assertions) {
        dir.join("dev")
    } else {
        dir
    })
}

fn install_type_name(bundle: Option<BundleType>) -> &'static str {
    match bundle {
        Some(BundleType::Nsis) => "nsis",
        Some(BundleType::Msi) => "msi",
        Some(BundleType::AppImage) => "appimage",
        Some(BundleType::Deb) => "deb",
        _ => "unknown",
    }
}

fn new_token() -> Result<String, String> {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).map_err(|e| e.to_string())?;
    Ok(bytes.iter().map(|b| format!("{b:02x}")).collect())
}

fn set_endpoint(app: &AppHandle, endpoint: CoreEndpoint) {
    app.state::<CoreState>().endpoint.send_replace(Some(endpoint));
}

fn clear_endpoint(app: &AppHandle) {
    app.state::<CoreState>().endpoint.send_replace(None);
}

fn emit_status(app: &AppHandle, status: CoreStatus) {
    app.state::<CoreState>().set_status(status.clone());
    tray::refresh(app);
    let _ = app.emit("core://status", status);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn install_type_name_covers_every_arm() {
        assert_eq!(install_type_name(Some(BundleType::Nsis)), "nsis");
        assert_eq!(install_type_name(Some(BundleType::Msi)), "msi");
        assert_eq!(install_type_name(Some(BundleType::AppImage)), "appimage");
        assert_eq!(install_type_name(Some(BundleType::Deb)), "deb");
        assert_eq!(install_type_name(Some(BundleType::Rpm)), "unknown");
        assert_eq!(install_type_name(None), "unknown");
    }

    #[test]
    fn a_dead_cores_menu_is_not_shown() {
        let line = r#"TRAY {"items":[{"id":"q","label":"Core quit","action":"quit"}]}"#;
        let menu = tray::parse_menu(line).expect("a valid TRAY line");
        let state = CoreState::default();
        state.set_menu(menu.clone());
        assert_ne!(state.tray_model(), menu);
        state.set_status(CoreStatus::Ready);
        assert_eq!(state.tray_model(), menu);
        state.set_status(CoreStatus::Restarting { attempt: 1 });
        assert_ne!(state.tray_model(), menu);
        // The next core is ready before it has sent its own menu.
        state.forget_menu();
        state.set_status(CoreStatus::Ready);
        assert_ne!(state.tray_model(), menu);
    }
}
