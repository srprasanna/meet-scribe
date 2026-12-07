//! Starts the Python core, reads its READY line, restarts it if it dies, and hands the
//! endpoint (base URL + per-launch token) to the UI via the `core_endpoint` command.
//!
//! Dev builds run `uv run python -m scribe` from the repo root; release builds run the
//! bundled `scribe-core` sidecar (see scripts/build_sidecar.py and tauri.bundle.conf.json).

use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_shell::ShellExt;
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tokio::sync::watch;

const TOKEN_ENV: &str = "SCRIBE_CORE_TOKEN";
const MAX_RESTARTS: u32 = 5;
const READY_TIMEOUT: Duration = Duration::from_secs(20);

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CoreEndpoint {
    base_url: String,
    token: String,
}

#[derive(Clone, Debug, Serialize)]
#[serde(tag = "state", rename_all = "camelCase")]
pub enum CoreStatus {
    Starting,
    Ready,
    Restarting { attempt: u32 },
    Failed { reason: String },
}

#[derive(Deserialize)]
struct ReadyLine {
    port: u16,
}

pub struct CoreState {
    endpoint: watch::Sender<Option<CoreEndpoint>>,
    child: Mutex<Option<CommandChild>>,
}

impl Default for CoreState {
    fn default() -> Self {
        Self {
            endpoint: watch::channel(None).0,
            child: Mutex::new(None),
        }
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
        loop {
            emit_status(
                &app,
                if attempt == 0 {
                    CoreStatus::Starting
                } else {
                    CoreStatus::Restarting { attempt }
                },
            );
            match run_once(&app).await {
                Ok(()) => return, // clean exit requested by the shell
                Err(reason) => {
                    log::warn!("core exited: {reason}");
                    clear_endpoint(&app);
                    attempt += 1;
                    if attempt > MAX_RESTARTS {
                        emit_status(&app, CoreStatus::Failed { reason });
                        return;
                    }
                    tokio::time::sleep(Duration::from_secs(1 << attempt.min(4))).await;
                }
            }
        }
    });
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
    let command = core_command(app)?.env(TOKEN_ENV, &token);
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
    let _ = app.emit("core://status", status);
}
