//! Thin desktop shell: window, tray, single instance, and supervision of the Python core sidecar.
//! No business logic lives here — it belongs in the Python core (src/scribe).

mod autostart;
mod core_process;
mod process_tree;
mod restart;
mod show;
mod tray;
mod window;

use tauri::{AppHandle, RunEvent};
use tauri_plugin_log::{RotationStrategy, Target, TargetKind};

/// Logs to stdout and to `shell.log` beside the core's log. A log file that cannot be used
/// must not stop the app, so any failure leaves stdout only.
fn init_logging(app: &AppHandle) {
    let register = |file: Option<Target>| {
        let stdout = Target::new(TargetKind::Stdout);
        app.plugin(
            tauri_plugin_log::Builder::default()
                .level(log::LevelFilter::Info)
                .targets(std::iter::once(stdout).chain(file))
                .max_file_size(5_000_000)
                .rotation_strategy(RotationStrategy::KeepAll)
                .build(),
        )
    };
    let with_file = core_process::data_dir(app).and_then(|dir| {
        register(Some(Target::new(TargetKind::Folder {
            path: dir.join("logs"),
            file_name: Some("shell".into()),
        })))
        .map_err(|e| e.to_string())
    });
    if let Err(reason) = with_file {
        // The plugin that failed was never installed, so a second one can take its place.
        if register(None).is_ok() {
            log::warn!("no log file: {reason}");
        }
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        // First, so a second launch ends before it can start a core.
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            if !window::start_hidden(&args) {
                window::show_main(app);
            }
        }))
        .plugin(tauri_plugin_shell::init())
        // Update checks and install are driven from the UI (ui/src/api/updates.ts).
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(autostart::plugin())
        .manage(core_process::CoreState::default())
        .invoke_handler(tauri::generate_handler![
            core_process::core_endpoint,
            core_process::core_status,
            core_process::retry_core,
            core_process::stop_core,
            window::quit_app,
            window::relaunch_app,
            autostart::autostart_blocked
        ])
        .on_window_event(window::on_event)
        .setup(|app| {
            init_logging(app.handle());
            // The window is configured hidden so a start at login never flashes it.
            let args: Vec<String> = std::env::args_os()
                .map(|arg| arg.to_string_lossy().into_owned())
                .collect();
            if !window::start_hidden(&args) {
                window::show_main(app.handle());
            }
            autostart::refresh_entry(app.handle());
            tray::create(app.handle());
            core_process::start(app.handle().clone());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            core_process::stop(handle);
        }
    });
}
