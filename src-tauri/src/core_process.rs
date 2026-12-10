//! Starts the Python core, reads its READY line, restarts it if it dies, and hands the
//! endpoint (base URL + per-launch token) to the UI via the `core_endpoint` command.
//!
//! One supervision loop runs at a time and owns one core at a time. It ends when stopped,
//! or when `RestartPolicy` gives up.
//!
//! Dev builds run `uv run python -m scribe` from the repo root; release builds run the
//! bundled `scribe-core` sidecar (see scripts/build_sidecar.py and tauri.bundle.conf.json).

use std::future::Future;
use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tauri::utils::config::BundleType;
use tauri::utils::platform::bundle_type;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_shell::ShellExt;
use tauri_plugin_shell::process::CommandEvent;
use tokio::sync::{mpsc, watch};
use tokio::time::{Instant, sleep, timeout};

use crate::restart::RestartPolicy;
use crate::tray::{self, TrayModel};

const TOKEN_ENV: &str = "SCRIBE_CORE_TOKEN";
const DATA_DIR_ENV: &str = "SCRIBE_DATA_DIR";
const INSTALL_TYPE_ENV: &str = "SCRIBE_INSTALL_TYPE";
const READY_TIMEOUT: Duration = Duration::from_secs(20);
/// How long a killed core may take to close its output before it is given up on.
const KILL_TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CoreEndpoint {
    base_url: String,
    token: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "camelCase", rename_all_fields = "camelCase")]
pub enum CoreStatus {
    #[default]
    Starting,
    Ready,
    Restarting {
        attempt: u32,
    },
    Failed {
        reason: String,
        log_dir: String,
    },
}

#[derive(Deserialize)]
struct ReadyLine {
    port: u16,
}

/// A running core. Dropping it kills the process and everything it started.
type Process = Box<dyn Send>;

#[derive(Default)]
struct Supervision {
    /// The current loop's stop signal. The loop holds the only receiver, so the channel is
    /// closed exactly when that loop has ended.
    stop: Option<watch::Sender<bool>>,
    /// The core now running. Kept here so that quitting can kill it without the loop.
    process: Option<Process>,
}

pub struct CoreState {
    endpoint: watch::Sender<Option<CoreEndpoint>>,
    supervision: Mutex<Supervision>,
    status: Mutex<CoreStatus>,
    /// Held while a status is published, so a new loop cannot be overtaken by the last one.
    publishing: Mutex<()>,
    /// The latest menu the running core sent.
    menu: Mutex<Option<TrayModel>>,
}

impl Default for CoreState {
    fn default() -> Self {
        Self {
            endpoint: watch::channel(None).0,
            supervision: Mutex::default(),
            status: Mutex::default(),
            publishing: Mutex::default(),
            menu: Mutex::new(None),
        }
    }
}

/// Nothing guarded here can be left half changed, and giving up on a poisoned lock could
/// leave a core running.
fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

impl CoreState {
    fn status(&self) -> CoreStatus {
        lock(&self.status).clone()
    }

    fn set_status(&self, status: CoreStatus) {
        *lock(&self.status) = status;
    }

    fn set_menu(&self, menu: TrayModel) {
        *lock(&self.menu) = Some(menu);
    }

    /// A menu belongs to the core that sent it, not to the next one.
    fn forget_menu(&self) {
        *lock(&self.menu) = None;
    }

    /// What the tray should show now.
    pub fn tray_model(&self) -> TrayModel {
        let status = self.status();
        let menu = lock(&self.menu).clone();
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

#[tauri::command]
pub fn core_status(state: tauri::State<'_, CoreState>) -> CoreStatus {
    state.status()
}

/// Starts supervising again with a fresh restart count. Does nothing while a loop runs.
#[tauri::command]
pub fn retry_core(app: AppHandle) {
    start(app);
}

/// Stops the core. Resolves once supervision has ended, so `retry_core` then restarts it.
#[tauri::command]
pub async fn stop_core(app: AppHandle) {
    stop_and_wait(&app.state::<CoreState>()).await;
}

pub fn start(app: AppHandle) {
    if let Some(run) = supervision(AppHost(app)) {
        tauri::async_runtime::spawn(run);
    }
}

/// The tray's "Try again".
pub fn retry_from_tray(app: &AppHandle) {
    if let Some(run) = tray_retry(AppHost(app.clone())) {
        tauri::async_runtime::spawn(run);
    }
}

/// Kills the core without waiting, for when the app is exiting.
pub fn stop(app: &AppHandle) {
    let _ = request_stop(&app.state::<CoreState>());
}

/// What supervision needs from the app around it.
trait Host: Send + Sync + 'static {
    fn state(&self) -> &CoreState;
    /// Starts one core.
    fn launch(&self) -> Result<Launched, String>;
    fn status_changed(&self);
    fn menu_changed(&self);
    /// Where the user can find the logs.
    fn log_dir(&self) -> String;
}

struct Launched {
    events: mpsc::Receiver<CommandEvent>,
    process: Process,
    token: String,
}

struct AppHost(AppHandle);

impl Host for AppHost {
    fn state(&self) -> &CoreState {
        self.0.state::<CoreState>().inner()
    }

    fn launch(&self) -> Result<Launched, String> {
        let app = &self.0;
        let token = new_token()?;
        // Empty means "no data folder": the core reports that instead of storing data elsewhere.
        let data_dir = data_dir(app).unwrap_or_else(|e| {
            log::warn!("{e}");
            PathBuf::new()
        });
        // The core is a child of `uv` or of the PyInstaller bootloader, so only killing the
        // whole tree is sure to end it.
        let (events, child) = core_command(app)?
            .env(TOKEN_ENV, &token)
            .env(DATA_DIR_ENV, data_dir)
            .env(INSTALL_TYPE_ENV, install_type_name(bundle_type()))
            .set_process_group(true)
            .kill_on_drop(true)
            .spawn()
            .map_err(|e| format!("spawn failed: {e}"))?;
        Ok(Launched {
            events,
            process: Box::new(child),
            token,
        })
    }

    fn status_changed(&self) {
        tray::refresh(&self.0);
        let _ = self.0.emit("core://status", self.state().status());
    }

    fn menu_changed(&self) {
        tray::refresh(&self.0);
    }

    fn log_dir(&self) -> String {
        data_dir(&self.0)
            .map(|dir| dir.join("logs").to_string_lossy().into_owned())
            .unwrap_or_default()
    }
}

/// A new supervision loop for the caller to run, or `None` if one is already running.
fn supervision<H: Host>(host: H) -> Option<impl Future<Output = ()> + Send + 'static> {
    let stop = {
        let mut slot = lock(&host.state().supervision);
        if slot.stop.as_ref().is_some_and(|stop| !stop.is_closed()) {
            return None;
        }
        let (sender, receiver) = watch::channel(false);
        slot.stop = Some(sender);
        receiver
    };
    Some(supervise(host, stop))
}

/// A click left over from an earlier failure must not undo a deliberate stop.
fn tray_retry<H: Host>(host: H) -> Option<impl Future<Output = ()> + Send + 'static> {
    if !matches!(host.state().status(), CoreStatus::Failed { .. }) {
        return None;
    }
    supervision(host)
}

/// Tells the current loop to stop and kills its core. Returns that loop's stop channel,
/// which closes when the loop has ended.
fn request_stop(state: &CoreState) -> Option<watch::Sender<bool>> {
    let (stop, process) = {
        let mut slot = lock(&state.supervision);
        if let Some(stop) = &slot.stop {
            stop.send_replace(true);
        }
        (slot.stop.clone(), slot.process.take())
    };
    drop(process);
    stop
}

async fn stop_and_wait(state: &CoreState) {
    if let Some(stop) = request_stop(state) {
        stop.closed().await;
    }
}

async fn supervise<H: Host>(host: H, mut stop: watch::Receiver<bool>) {
    let state = host.state();
    let mut policy = RestartPolicy::default();
    publish(&host, CoreStatus::Starting);
    loop {
        let failure = run_once(&host, &mut stop).await;
        state.forget_menu();
        state.endpoint.send_replace(None);
        // A core that ends because it was told to has not failed.
        let Some(failure) = failure.filter(|_| !*stop.borrow()) else {
            break;
        };
        log::warn!("core failed: {}", failure.reason);
        let Some(delay) = policy.on_failure(failure.ready_for) else {
            let failed = CoreStatus::Failed {
                reason: failure.reason,
                log_dir: host.log_dir(),
            };
            let _publishing = lock(&state.publishing);
            // Ended before anyone can see the failure, so "Try again" is never ignored.
            drop(stop);
            state.set_status(failed);
            host.status_changed();
            return;
        };
        // Before the delay: the core is already gone.
        publish(
            &host,
            CoreStatus::Restarting {
                attempt: policy.attempt(),
            },
        );
        tokio::select! {
            () = sleep(delay) => {}
            _ = stop.wait_for(|stop| *stop) => break,
        }
    }
    publish(&host, CoreStatus::Starting);
}

fn publish<H: Host>(host: &H, status: CoreStatus) {
    let _publishing = lock(&host.state().publishing);
    host.state().set_status(status);
    host.status_changed();
}

struct Failure {
    reason: String,
    ready_for: Option<Duration>,
}

/// Runs one core until it fails or is stopped (`None`). Either way it is dead on return.
async fn run_once<H: Host>(host: &H, stop: &mut watch::Receiver<bool>) -> Option<Failure> {
    let (mut events, token) = {
        // Launched under the lock, so a stop either prevents the launch or kills the result.
        let mut slot = lock(&host.state().supervision);
        if *stop.borrow() {
            return None;
        }
        match host.launch() {
            Ok(launched) => {
                slot.process = Some(launched.process);
                (launched.events, launched.token)
            }
            Err(reason) => {
                return Some(Failure {
                    reason,
                    ready_for: None,
                });
            }
        }
    };
    let mut ready_at = None;
    let reason = tokio::select! {
        reason = watch_core(host, &mut events, &token, &mut ready_at) => Some(reason),
        _ = stop.wait_for(|stop| *stop) => None,
    };
    let ready_for = ready_at.map(|at: Instant| at.elapsed());
    let process = lock(&host.state().supervision).process.take();
    drop(process);
    // The output closes only once every process holding it has gone.
    let drain = async { while events.recv().await.is_some() {} };
    if timeout(KILL_TIMEOUT, drain).await.is_err() {
        log::warn!("the core did not close its output after being stopped");
    }
    reason.map(|reason| Failure { reason, ready_for })
}

/// Follows a core's output until it has failed, and says why. The reason is shown to the
/// user and logged, so it never quotes anything the core wrote.
async fn watch_core<H: Host>(
    host: &H,
    events: &mut mpsc::Receiver<CommandEvent>,
    token: &str,
    ready_at: &mut Option<Instant>,
) -> String {
    let deadline = sleep(READY_TIMEOUT);
    tokio::pin!(deadline);
    let mut stdout_buf = String::new();
    loop {
        let event = tokio::select! {
            event = events.recv() => event,
            () = &mut deadline, if ready_at.is_none() => {
                return format!(
                    "the core was not ready within {} seconds",
                    READY_TIMEOUT.as_secs()
                );
            }
        };
        match event {
            Some(CommandEvent::Stdout(bytes)) => {
                stdout_buf.push_str(&String::from_utf8_lossy(&bytes));
                while let Some(pos) = stdout_buf.find('\n') {
                    let line: String = stdout_buf.drain(..=pos).collect();
                    if let Some(json) = line.trim().strip_prefix("READY ") {
                        let Ok(ready) = serde_json::from_str::<ReadyLine>(json) else {
                            return "the core sent a bad READY line".into();
                        };
                        host.state().endpoint.send_replace(Some(CoreEndpoint {
                            base_url: format!("http://127.0.0.1:{}", ready.port),
                            token: token.to_owned(),
                        }));
                        *ready_at = Some(Instant::now());
                        log::info!("core ready");
                        publish(host, CoreStatus::Ready);
                    } else if let Some(menu) = tray::parse_menu(&line) {
                        host.state().set_menu(menu);
                        host.menu_changed();
                    }
                }
            }
            // Core logs go to stderr; never forward them at INFO (they may name meetings).
            Some(CommandEvent::Stderr(bytes)) => {
                log::debug!("core: {}", String::from_utf8_lossy(&bytes).trim_end())
            }
            Some(CommandEvent::Error(e)) => log::warn!("core error: {e}"),
            Some(CommandEvent::Terminated(payload)) => {
                return match (payload.code, payload.signal) {
                    (Some(code), _) => format!("the core stopped with exit code {code}"),
                    (None, Some(signal)) => format!("the core was ended by signal {signal}"),
                    (None, None) => "the core stopped".into(),
                };
            }
            Some(_) => {}
            None => return "the core's output closed".into(),
        }
    }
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

    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};

    use tauri_plugin_shell::process::TerminatedPayload;
    use tokio::sync::mpsc;
    use tokio::time::{Instant, sleep};

    type EventTx = Arc<Mutex<Option<mpsc::Sender<CommandEvent>>>>;

    /// One launched core. Dropping its `Process` guard kills it, as the real one does.
    #[derive(Clone)]
    struct FakeCore {
        events: EventTx,
        alive: Arc<AtomicBool>,
    }

    impl FakeCore {
        async fn send(&self, event: CommandEvent) {
            let tx = self.events.lock().expect("lock").clone();
            tx.expect("an open core").send(event).await.expect("send");
        }

        async fn say(&self, line: &str) {
            self.send(CommandEvent::Stdout(format!("{line}\n").into_bytes()))
                .await;
        }

        async fn ready(&self) {
            self.say(r#"READY {"port": 4321}"#).await;
            settle().await;
        }

        async fn exit(&self, code: i32) {
            self.alive.store(false, Ordering::SeqCst);
            self.send(CommandEvent::Terminated(TerminatedPayload {
                code: Some(code),
                signal: None,
            }))
            .await;
            self.close();
            settle().await;
        }

        fn close(&self) {
            self.events.lock().expect("lock").take();
        }

        fn alive(&self) -> bool {
            self.alive.load(Ordering::SeqCst)
        }
    }

    struct Guard {
        core: FakeCore,
        /// Whether the output pipes stay open after the kill, until the test closes them.
        linger: bool,
    }

    impl Drop for Guard {
        fn drop(&mut self) {
            self.core.alive.store(false, Ordering::SeqCst);
            if !self.linger {
                self.core.close();
            }
        }
    }

    #[derive(Clone, Default)]
    struct FakeHost {
        state: Arc<CoreState>,
        cores: Arc<Mutex<Vec<FakeCore>>>,
        statuses: Arc<Mutex<Vec<CoreStatus>>>,
        linger: Arc<AtomicBool>,
        broken: Arc<AtomicBool>,
    }

    impl Host for FakeHost {
        fn state(&self) -> &CoreState {
            &self.state
        }

        fn launch(&self) -> Result<Launched, String> {
            let mut cores = self.cores.lock().expect("lock");
            assert!(!cores.iter().any(FakeCore::alive), "two cores at once");
            if self.broken.load(Ordering::SeqCst) {
                return Err("spawn failed".into());
            }
            let (tx, rx) = mpsc::channel(8);
            let core = FakeCore {
                events: Arc::new(Mutex::new(Some(tx))),
                alive: Arc::new(AtomicBool::new(true)),
            };
            cores.push(core.clone());
            Ok(Launched {
                events: rx,
                process: Box::new(Guard {
                    core,
                    linger: self.linger.load(Ordering::SeqCst),
                }),
                token: "secret-token".into(),
            })
        }

        fn status_changed(&self) {
            let status = self.state.status();
            self.statuses.lock().expect("lock").push(status);
        }

        fn menu_changed(&self) {}

        fn log_dir(&self) -> String {
            "the-logs".into()
        }
    }

    impl FakeHost {
        fn launched(&self) -> usize {
            self.cores.lock().expect("lock").len()
        }

        fn core(&self) -> FakeCore {
            self.cores.lock().expect("lock").last().expect("a core").clone()
        }

        fn status(&self) -> CoreStatus {
            self.state.status()
        }

        fn endpoint(&self) -> Option<CoreEndpoint> {
            self.state.endpoint.borrow().clone()
        }
    }

    async fn settle() {
        sleep(Duration::from_millis(1)).await;
    }

    async fn running() -> FakeHost {
        let host = FakeHost::default();
        tokio::spawn(supervision(host.clone()).expect("no loop yet"));
        settle().await;
        host
    }

    /// A host whose supervision has given up.
    async fn failed_host() -> FakeHost {
        let host = FakeHost::default();
        host.broken.store(true, Ordering::SeqCst);
        supervision(host.clone()).expect("no loop yet").await;
        host.broken.store(false, Ordering::SeqCst);
        host
    }

    fn restarting(attempt: u32) -> CoreStatus {
        CoreStatus::Restarting { attempt }
    }

    #[tokio::test(start_paused = true)]
    async fn a_ready_core_is_published() {
        let host = running().await;
        assert_eq!(host.status(), CoreStatus::Starting);
        host.core().ready().await;
        assert_eq!(host.status(), CoreStatus::Ready);
        assert_eq!(
            host.endpoint().map(|e| e.base_url),
            Some("http://127.0.0.1:4321".into())
        );
    }

    #[tokio::test(start_paused = true)]
    async fn a_core_not_ready_in_20_seconds_is_killed_and_restarted() {
        let host = running().await;
        let first = host.core();
        sleep(Duration::from_secs(19)).await;
        assert!(first.alive());
        sleep(Duration::from_secs(1)).await;
        assert!(!first.alive());
        assert_eq!(host.status(), restarting(1));
        sleep(Duration::from_secs(2)).await;
        assert_eq!(host.launched(), 2);
    }

    #[tokio::test(start_paused = true)]
    async fn a_ready_core_is_not_timed_out() {
        let host = running().await;
        host.core().ready().await;
        sleep(Duration::from_secs(3600)).await;
        assert!(host.core().alive());
        assert_eq!(host.launched(), 1);
    }

    #[tokio::test(start_paused = true)]
    async fn an_exit_with_code_0_that_was_not_requested_is_a_failure() {
        let host = running().await;
        host.core().ready().await;
        host.core().exit(0).await;
        assert_eq!(host.status(), restarting(1));
        assert!(host.endpoint().is_none());
        sleep(Duration::from_secs(2)).await;
        assert_eq!(host.launched(), 2);
    }

    #[tokio::test(start_paused = true)]
    async fn a_bad_ready_line_kills_the_core_without_quoting_the_line() {
        let host = running().await;
        let core = host.core();
        core.say(r#"READY {"port": "secret-token"}"#).await;
        settle().await;
        assert!(!core.alive());
        for _ in 0..5 {
            sleep(Duration::from_secs(16)).await;
            host.core().say(r#"READY {"port": "secret-token"}"#).await;
            settle().await;
        }
        let CoreStatus::Failed { reason, .. } = host.status() else {
            panic!("not failed: {:?}", host.status());
        };
        assert!(!reason.contains("secret-token"), "{reason}");
    }

    #[tokio::test(start_paused = true)]
    async fn it_gives_up_after_five_restarts_and_names_the_log_folder() {
        let host = failed_host().await;
        let CoreStatus::Failed { log_dir, reason } = host.status() else {
            panic!("not failed: {:?}", host.status());
        };
        assert_eq!(log_dir, "the-logs");
        assert_eq!(reason, "spawn failed");
        let statuses = host.statuses.lock().expect("lock").clone();
        let mut expected = vec![CoreStatus::Starting];
        expected.extend((1..=5).map(restarting));
        assert_eq!(statuses[..6], expected[..]);
        assert_eq!(statuses.len(), 7);
        sleep(Duration::from_secs(3600)).await;
        assert_eq!(host.launched(), 0);
    }

    #[tokio::test(start_paused = true)]
    async fn ten_minutes_ready_gives_new_restarts() {
        let host = running().await;
        host.core().exit(1).await;
        sleep(Duration::from_secs(2)).await;
        host.core().exit(1).await;
        assert_eq!(host.status(), restarting(2));
        sleep(Duration::from_secs(4)).await;
        host.core().ready().await;
        sleep(Duration::from_secs(600)).await;
        host.core().exit(1).await;
        assert_eq!(host.status(), restarting(1));
    }

    #[tokio::test(start_paused = true)]
    async fn retry_starts_again_with_a_fresh_count() {
        let host = failed_host().await;
        tokio::spawn(supervision(host.clone()).expect("the loop ended"));
        settle().await;
        assert_eq!(host.status(), CoreStatus::Starting);
        host.core().exit(1).await;
        assert_eq!(host.status(), restarting(1));
    }

    #[tokio::test(start_paused = true)]
    async fn there_is_never_a_second_loop() {
        let host = running().await;
        assert!(supervision(host.clone()).is_none());
        host.core().exit(1).await;
        // Also while waiting to restart.
        assert!(supervision(host.clone()).is_none());
        sleep(Duration::from_secs(2)).await;
        assert_eq!(host.launched(), 2);
    }

    #[test]
    fn concurrent_retries_start_one_loop() {
        let host = FakeHost::default();
        let started: Vec<_> = std::thread::scope(|scope| {
            let threads: Vec<_> = (0..8)
                .map(|_| scope.spawn(|| supervision(host.clone())))
                .collect();
            threads
                .into_iter()
                .filter_map(|t| t.join().expect("no panic"))
                .collect()
        });
        assert_eq!(started.len(), 1);
    }

    #[tokio::test(start_paused = true)]
    async fn the_tray_retries_only_a_failed_core() {
        let host = running().await;
        assert!(tray_retry(host.clone()).is_none());
        host.core().ready().await;
        assert!(tray_retry(host.clone()).is_none());
        stop_and_wait(&host.state).await;
        // Stopped on purpose is not failed.
        assert!(tray_retry(host.clone()).is_none());
        let failed = failed_host().await;
        assert!(tray_retry(failed).is_some());
    }

    #[tokio::test(start_paused = true)]
    async fn stop_resolves_only_after_the_loop_has_ended_so_retry_restarts() {
        let host = FakeHost::default();
        host.linger.store(true, Ordering::SeqCst);
        tokio::spawn(supervision(host.clone()).expect("no loop yet"));
        settle().await;
        let core = host.core();
        core.ready().await;

        let state = host.state.clone();
        let stopping = tokio::spawn(async move { stop_and_wait(&state).await });
        settle().await;
        // Killed, but its processes still hold the output pipes.
        assert!(!core.alive());
        assert!(!stopping.is_finished());
        assert!(supervision(host.clone()).is_none());

        core.close();
        stopping.await.expect("stopped");
        assert!(host.endpoint().is_none());
        assert_eq!(host.status(), CoreStatus::Starting);
        tokio::spawn(supervision(host.clone()).expect("the loop has ended"));
        settle().await;
        assert_eq!(host.launched(), 2);
    }

    #[tokio::test(start_paused = true)]
    async fn stop_ends_a_core_that_is_still_starting() {
        let host = running().await;
        let began = Instant::now();
        stop_and_wait(&host.state).await;
        assert!(began.elapsed() < Duration::from_secs(1));
        assert!(!host.core().alive());
        sleep(Duration::from_secs(3600)).await;
        assert_eq!(host.launched(), 1);
    }

    #[tokio::test(start_paused = true)]
    async fn stop_ends_the_delay_before_a_restart() {
        let host = running().await;
        host.core().exit(1).await;
        let began = Instant::now();
        stop_and_wait(&host.state).await;
        assert!(began.elapsed() < Duration::from_secs(1));
        sleep(Duration::from_secs(3600)).await;
        assert_eq!(host.launched(), 1);
    }

    #[tokio::test(start_paused = true)]
    async fn stop_before_the_loop_first_runs_starts_no_core() {
        let host = FakeHost::default();
        let run = supervision(host.clone()).expect("no loop yet");
        let _ = request_stop(&host.state);
        run.await;
        assert_eq!(host.launched(), 0);
    }

    #[tokio::test(start_paused = true)]
    async fn quit_kills_the_core_before_it_returns() {
        let host = running().await;
        host.core().ready().await;
        // The exit handler cannot wait for the loop.
        let _ = request_stop(&host.state);
        assert!(!host.core().alive());
        settle().await;
        assert_eq!(host.launched(), 1);
    }

    #[tokio::test(start_paused = true)]
    async fn stopping_without_a_loop_returns_at_once() {
        stop_and_wait(&CoreState::default()).await;
        let host = failed_host().await;
        stop_and_wait(&host.state).await;
        assert!(matches!(host.status(), CoreStatus::Failed { .. }));
    }

    #[test]
    fn failed_status_fields_are_camel_case() {
        let status = CoreStatus::Failed {
            reason: "boom".into(),
            log_dir: "x".into(),
        };
        assert_eq!(
            serde_json::to_value(status).expect("serialisable"),
            serde_json::json!({"state": "failed", "reason": "boom", "logDir": "x"})
        );
    }
}
