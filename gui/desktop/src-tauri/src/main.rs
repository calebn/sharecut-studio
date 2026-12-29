// Prevents additional console window on Windows in release
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io;
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use sharecut::{
    bundled_sidecar_path, detach_to_sidecar_log, engine, parse_listen_json, random_boot_token,
    sidecar_listen_path, sidecar_log_path, sidecar_owns_listen,
};
use tauri::{Manager, RunEvent, WebviewWindow, Window};
use tauri_plugin_deep_link::DeepLinkExt;
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
use tauri_plugin_shell::ShellExt;

#[cfg(unix)]
use sharecut::cli_links;
mod media_capture;
mod updater;

struct SidecarHandle {
    child: Child,
    listen_path: Option<PathBuf>,
    boot_token: Option<String>,
}

struct SidecarState(Mutex<Option<SidecarHandle>>);

/// The loopback port of the running engine, shared with navigation checks.
static EXITING: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

struct EnginePortState(Arc<Mutex<Option<u16>>>);

struct LastOpenedShare(Mutex<Option<(String, Instant)>>);

struct PendingProjectFile(Mutex<sharecut::project_file::ProjectFileSlot>);

/// State kept only by the native host while a confirmation dialog is visible.
/// The loopback renderer can request a guard, but can never invoke this state.
struct CloseGuardState(Mutex<CloseGuardStatus>);

#[derive(Default)]
struct CloseGuardStatus {
    confirming: bool,
    exiting: bool,
}

const SHARE_OPEN_DEBOUNCE: Duration = Duration::from_millis(1500);

fn close_guard_decision(window: &WebviewWindow) -> sharecut::CloseDecision {
    match window.url() {
        Ok(url) => sharecut::close_decision(&url),
        Err(err) => {
            eprintln!("Sharecut Studio: could not read close-guard URL: {err}");
            // Failing to inspect the renderer state must never silently close
            // a possibly active recording.
            sharecut::close_decision_from_url(None)
        }
    }
}

fn is_confirmed_exit(app: &tauri::AppHandle) -> bool {
    app.try_state::<CloseGuardState>()
        .and_then(|state| state.0.lock().ok().map(|guard| guard.exiting))
        .unwrap_or(false)
}

fn close_guard_message(risk: sharecut::CloseRisk) -> (&'static str, &'static str) {
    match risk {
        sharecut::CloseRisk::Host => (
            "Recording may still be writing",
            "Quitting stops this room for everyone and may lose the host recording. Quit anyway?",
        ),
        sharecut::CloseRisk::Guest => (
            "Recording may still be writing",
            "Your guest recording is active or finishing. Quit ShareCut Studio anyway?",
        ),
        sharecut::CloseRisk::Unknown => (
            "Recording status could not be verified",
            "ShareCut Studio could not verify whether recording has finished. Quit anyway?",
        ),
    }
}

/// Show one native confirmation dialog for a guarded main-window close.
/// The close event has already been prevented when this is called.
fn request_close_confirmation(webview: &WebviewWindow, risk: sharecut::CloseRisk) {
    let app = webview.app_handle();
    let Some(state) = app.try_state::<CloseGuardState>() else {
        eprintln!("Sharecut Studio: main close guard state is unavailable");
        return;
    };
    let Ok(mut status) = state.0.lock() else {
        eprintln!("Sharecut Studio: main close guard state is poisoned");
        return;
    };
    if status.confirming || status.exiting {
        return;
    }
    status.confirming = true;
    drop(status);

    let (title, message) = close_guard_message(risk);
    let app = app.clone();
    let closing_webview = webview.clone();
    webview
        .dialog()
        .message(message)
        .title(title)
        .buttons(MessageDialogButtons::OkCancelCustom(
            "Quit anyway".into(),
            "Keep recording".into(),
        ))
        .parent(webview)
        .show(move |confirmed| {
            let Some(state) = app.try_state::<CloseGuardState>() else {
                eprintln!("Sharecut Studio: main close guard state disappeared");
                return;
            };
            let Ok(mut status) = state.0.lock() else {
                eprintln!("Sharecut Studio: main close guard state is poisoned");
                return;
            };
            status.confirming = false;
            if !confirmed {
                return;
            }
            status.exiting = true;
            drop(status);

            // A failed destroy clears the confirmed flag, so the guard stays armed, and says
            // that the room is still open.
            if let Err(err) = closing_webview.destroy() {
                eprintln!("Sharecut Studio: could not destroy confirmed close: {err}");
                if let Ok(mut status) = state.0.lock() {
                    status.exiting = false;
                }
                closing_webview
                    .dialog()
                    .message("ShareCut Studio could not close the window. The recording room remains open. Try Quit again.")
                    .title("Could not quit")
                    .buttons(MessageDialogButtons::Ok)
                    .parent(&closing_webview)
                    .show(|_| {});
                return;
            }
            app.exit(0);
        });
}

fn handle_main_window_close(window: &Window, risk: sharecut::CloseRisk) {
    if window.label() != "main" || is_confirmed_exit(window.app_handle()) {
        return;
    }
    let Some(webview) = window.app_handle().get_webview_window(window.label()) else {
        eprintln!("Sharecut Studio: main close guard has no webview");
        return;
    };
    request_close_confirmation(&webview, risk);
}

fn handle_exit_requested(app: &tauri::AppHandle) -> Option<sharecut::CloseRisk> {
    if is_confirmed_exit(app) {
        return None;
    }
    // With no WebView to ask about a recording, block the exit (and the close, below).
    let Some(webview) = app.get_webview_window("main") else {
        eprintln!("Sharecut Studio: main close guard has no webview; preventing exit");
        return Some(sharecut::CloseRisk::Unknown);
    };
    match close_guard_decision(&webview) {
        sharecut::CloseDecision::Allow => None,
        sharecut::CloseDecision::Confirm(risk) => Some(risk),
    }
}

#[cfg(windows)]
fn native_menu(app: &tauri::AppHandle<tauri::Wry>) -> tauri::Result<tauri::menu::Menu<tauri::Wry>> {
    use tauri::menu::{Menu, Submenu};

    let Some(check_updates) = updater::menu_item(app)? else {
        return Menu::new(app);
    };
    let help_menu = Submenu::with_items(app, "Help", true, &[&check_updates])?;
    Menu::with_items(app, &[&help_menu])
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn native_menu(app: &tauri::AppHandle<tauri::Wry>) -> tauri::Result<tauri::menu::Menu<tauri::Wry>> {
    #[cfg(target_os = "macos")]
    use tauri::menu::{AboutMetadata, WINDOW_SUBMENU_ID};
    use tauri::menu::{IsMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu, HELP_SUBMENU_ID};

    let package = app.package_info();
    #[cfg(target_os = "macos")]
    let config = app.config();
    #[cfg(target_os = "macos")]
    let about = AboutMetadata {
        name: Some(package.name.clone()),
        version: Some(package.version.to_string()),
        copyright: config.bundle.copyright.clone(),
        authors: config
            .bundle
            .publisher
            .clone()
            .map(|publisher| vec![publisher]),
        ..Default::default()
    };
    // In place of the predefined Quit item, which would skip the close guard: this one calls
    // `AppHandle::exit`, so the app menu and Cmd+Q take the `ExitRequested` confirmation path.
    #[cfg(target_os = "macos")]
    let guarded_quit = MenuItem::with_id(
        app,
        sharecut::GUARDED_QUIT_MENU_ID,
        format!("Quit {}", package.name),
        true,
        Some("CmdOrCtrl+Q"),
    )?;
    let check_updates = updater::menu_item(app)?;
    let settings = MenuItem::with_id(
        app,
        SETTINGS_MENU_ID,
        "Settings…",
        true,
        Some("CmdOrCtrl+,"),
    )?;
    let install_cli = MenuItem::with_id(
        app,
        cli_links::INSTALL_MENU_ID,
        "Install or Update Command Line Tools…",
        true,
        None::<&str>,
    )?;
    let status_cli = MenuItem::with_id(
        app,
        cli_links::STATUS_MENU_ID,
        "Command Line Tools Status…",
        true,
        None::<&str>,
    )?;
    let remove_cli = MenuItem::with_id(
        app,
        cli_links::REMOVE_MENU_ID,
        "Remove Command Line Tools…",
        true,
        None::<&str>,
    )?;
    #[cfg(target_os = "macos")]
    let separator = PredefinedMenuItem::separator(app)?;
    let mut app_items: Vec<&dyn IsMenuItem<tauri::Wry>> = Vec::new();
    #[cfg(target_os = "macos")]
    let about_item = PredefinedMenuItem::about(app, None, Some(about))?;
    #[cfg(target_os = "macos")]
    {
        app_items.push(&about_item);
        app_items.push(&separator);
    }
    if let Some(check_updates) = &check_updates {
        app_items.push(check_updates);
    }
    app_items.push(&settings);
    app_items.push(&install_cli);
    app_items.push(&status_cli);
    app_items.push(&remove_cli);
    #[cfg(target_os = "macos")]
    let (services, hide, hide_others) = (
        PredefinedMenuItem::services(app, None)?,
        PredefinedMenuItem::hide(app, None)?,
        PredefinedMenuItem::hide_others(app, None)?,
    );
    #[cfg(target_os = "macos")]
    app_items.extend([
        &separator as &dyn IsMenuItem<tauri::Wry>,
        &services,
        &separator,
        &hide,
        &hide_others,
        &separator,
        &guarded_quit,
    ]);
    let app_menu = Submenu::with_items(app, package.name.clone(), true, &app_items)?;
    let edit_menu = Submenu::with_items(
        app,
        "Edit",
        true,
        &[
            &PredefinedMenuItem::undo(app, None)?,
            &PredefinedMenuItem::redo(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::cut(app, None)?,
            &PredefinedMenuItem::copy(app, None)?,
            &PredefinedMenuItem::paste(app, None)?,
            &PredefinedMenuItem::select_all(app, None)?,
        ],
    )?;
    let file_menu = Submenu::with_items(
        app,
        "File",
        true,
        &[&PredefinedMenuItem::close_window(app, None)?],
    )?;
    let view_menu = Submenu::with_items(
        app,
        "View",
        true,
        &[&PredefinedMenuItem::fullscreen(app, None)?],
    )?;
    #[cfg(target_os = "macos")]
    let window_menu = Submenu::with_id_and_items(
        app,
        WINDOW_SUBMENU_ID,
        "Window",
        true,
        &[
            &PredefinedMenuItem::minimize(app, None)?,
            &PredefinedMenuItem::maximize(app, None)?,
            &PredefinedMenuItem::separator(app)?,
            &PredefinedMenuItem::close_window(app, None)?,
        ],
    )?;
    let help_menu = Submenu::with_id_and_items(app, HELP_SUBMENU_ID, "Help", true, &[])?;
    #[cfg(target_os = "macos")]
    {
        Menu::with_items(
            app,
            &[
                &app_menu,
                &file_menu,
                &edit_menu,
                &view_menu,
                &window_menu,
                &help_menu,
            ],
        )
    }
    #[cfg(target_os = "linux")]
    {
        Menu::with_items(
            app,
            &[&app_menu, &file_menu, &edit_menu, &view_menu, &help_menu],
        )
    }
}

#[cfg(unix)]
fn cli_bin_and_tools() -> Result<(PathBuf, cli_links::Tools), String> {
    let home = std::env::var_os("HOME").ok_or("HOME is not set")?;
    let bin = PathBuf::from(home).join(".local/bin");
    let tools = if let Some(image) = std::env::var_os("APPIMAGE") {
        cli_links::appimage_tools(std::path::Path::new(&image)).map_err(|err| err.to_string())?
    } else {
        let exe = std::env::current_exe().map_err(|err| err.to_string())?;
        let launchers = cli_links::targets(&exe).map_err(|err| err.to_string())?;
        cli_links::link_tools(&launchers).map_err(|err| err.to_string())?
    };
    Ok((bin, tools))
}

#[cfg(unix)]
fn cli_show(win: &tauri::WebviewWindow, result: Result<String, String>) {
    let (title, message) = match result {
        Ok(message) => ("Command Line Tools", message),
        Err(err) => ("Command Line Tools Error", err),
    };
    win.dialog()
        .message(message)
        .title(title)
        .buttons(MessageDialogButtons::Ok)
        .parent(win)
        .show(|_| {});
}

#[cfg(unix)]
fn cli_summary(bin: &std::path::Path, body: &str) -> String {
    format!(
        "Command line tools in {} (ShareCut Studio {}):\n\n{body}",
        bin.display(),
        env!("CARGO_PKG_VERSION"),
    )
}

#[cfg(unix)]
fn cli_finish(win: &tauri::WebviewWindow, install: bool, replace: Vec<String>) {
    let result = cli_bin_and_tools().and_then(|(bin, tools)| {
        let reports = if install {
            cli_links::install(&bin, &tools, &replace)
        } else {
            cli_links::remove(&bin, &tools)
        }
        .map_err(|err| err.to_string())?;
        let mut text = cli_summary(&bin, &cli_links::describe_reports(&reports));
        if install && !cli_links::bin_on_path(&bin, std::env::var_os("PATH").as_deref()) {
            text.push_str(&format!(
                "\n\nAdd {} to your shell PATH and open a new terminal.",
                bin.display()
            ));
        }
        Ok(text)
    });
    cli_show(win, result);
}

#[cfg(unix)]
fn cli_action(app: &tauri::AppHandle, install: bool) {
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    let foreign = if install {
        cli_bin_and_tools().and_then(|(bin, tools)| {
            cli_links::status(&bin, &tools)
                .map(|all| {
                    all.into_iter()
                        .filter(|(_, state)| *state == cli_links::State::Foreign)
                        .map(|(name, _)| name)
                        .collect::<Vec<_>>()
                })
                .map_err(|err| err.to_string())
        })
    } else {
        Ok(Vec::new())
    };
    match foreign {
        Err(err) => cli_show(&win, Err(err)),
        Ok(names) if names.is_empty() => cli_finish(&win, install, Vec::new()),
        Ok(names) => {
            let ask_win = win.clone();
            win.dialog()
                .message(format!(
                    "{} already exist(s) in ~/.local/bin and were not installed by ShareCut Studio.\n\nReplace them? Each original is kept next to it as <name>.sharecut-backup (numbered if one already exists). Choose Skip to install only the other tools.",
                    names.join(", ")
                ))
                .title("Command Line Tools")
                .buttons(MessageDialogButtons::OkCancelCustom("Replace".into(), "Skip".into()))
                .parent(&win)
                .show(move |replace| {
                    let consented = if replace { names } else { Vec::new() };
                    cli_finish(&ask_win, true, consented)
                });
        }
    }
}

#[cfg(unix)]
fn cli_status(app: &tauri::AppHandle) {
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    let result = cli_bin_and_tools().and_then(|(bin, tools)| {
        cli_links::status(&bin, &tools)
            .map(|all| cli_summary(&bin, &cli_links::describe_status(&all)))
            .map_err(|err| err.to_string())
    });
    cli_show(&win, result);
}

#[cfg(unix)]
fn prompt_cli_once(app: &tauri::AppHandle) {
    if cfg!(debug_assertions) {
        return;
    }
    let Ok(dir) = app.path().app_config_dir() else {
        return;
    };
    let marker = dir.join("cli-tools-prompted-v1");
    if marker.exists() {
        return;
    }
    let Some(win) = app.get_webview_window("main") else {
        return;
    };
    let prompt_win = win.clone();
    win.dialog()
        .message("Install the packaged podcast and podcast-mcp commands in ~/.local/bin? You can change this later from the app menu.")
        .title("Command Line Tools")
        .buttons(MessageDialogButtons::OkCancelCustom("Install".into(), "Later".into()))
        .parent(&win)
        .show(move |accepted| {
            if let Err(err) = std::fs::create_dir_all(&dir) { eprintln!("Sharecut Studio: could not save CLI prompt preference: {err}"); }
            else if let Err(err) = std::fs::OpenOptions::new().write(true).create_new(true).open(&marker) {
                if err.kind() != io::ErrorKind::AlreadyExists { eprintln!("Sharecut Studio: could not save CLI prompt preference: {err}"); }
            }
            if accepted { cli_action(prompt_win.app_handle(), true); }
        });
}

fn configure_sidecar_cmd(cmd: &mut Command) {
    sharecut::apply_distribution_metadata(cmd);
    cmd.env("PODCAST_MAGIC_LINK_PRINT", "0");
    detach_to_sidecar_log(cmd);
}

fn spawn_bundled(path: PathBuf) -> Result<SidecarHandle, String> {
    let mut cmd = Command::new(path);
    configure_sidecar_cmd(&mut cmd);
    // Packaged release: ephemeral bind + boot token. `tauri dev` keeps :8765.
    let (listen_path, boot_token) = if cfg!(debug_assertions) {
        (None, None)
    } else {
        let token = random_boot_token()?;
        let listen = sidecar_listen_path();
        if let Err(err) = std::fs::remove_file(&listen) {
            if err.kind() != io::ErrorKind::NotFound {
                eprintln!(
                    "Sharecut Studio: could not remove listen file {}: {err}",
                    listen.display()
                );
            }
        }
        let cdn_base = if std::env::var_os("PODCAST_BOOTSTRAP_CDN_BASE").is_none() {
            sharecut::distribution::BOOTSTRAP_CDN_BASE
        } else {
            None
        };
        cmd.envs(engine::engine_environment(&token, &listen, cdn_base));
        (Some(listen), Some(token))
    };
    let child = cmd.spawn().map_err(|e| e.to_string())?;
    Ok(SidecarHandle {
        child,
        listen_path,
        boot_token,
    })
}

fn spawn_fallback(mut cmd: Command) -> Result<SidecarHandle, String> {
    configure_sidecar_cmd(&mut cmd);
    let child = cmd.spawn().map_err(|e| e.to_string())?;
    Ok(SidecarHandle {
        child,
        listen_path: None,
        boot_token: None,
    })
}

fn spawn_sidecar() -> Result<SidecarHandle, String> {
    let mut last_err = String::from("no sidecar candidates");
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            if let Some(bundled) = bundled_sidecar_path(dir, cfg!(windows)) {
                match spawn_bundled(bundled) {
                    Ok(handle) => return Ok(handle),
                    Err(e) => last_err = e,
                }
            }
        }
    }
    if cfg!(debug_assertions) {
        let mut c = Command::new("podcast");
        c.args(["gui", "--host", "127.0.0.1", "--port", "8765", "--no-open"]);
        match spawn_fallback(c) {
            Ok(handle) => return Ok(handle),
            Err(e) => last_err = e,
        }
        let mut c2 = Command::new("uv");
        c2.args([
            "run",
            "podcast",
            "gui",
            "--host",
            "127.0.0.1",
            "--port",
            "8765",
            "--no-open",
        ]);
        return spawn_fallback(c2).map_err(|e| {
            if last_err.is_empty() {
                e
            } else {
                format!("{last_err}; {e}")
            }
        });
    }
    Err(last_err)
}

fn child_exited(app: &tauri::AppHandle) -> Result<Option<String>, String> {
    let state = app.state::<SidecarState>();
    let mut guard = state
        .0
        .lock()
        .map_err(|_| "sidecar lock poisoned".to_string())?;
    match guard.as_mut() {
        None => Err("sidecar handle missing".into()),
        Some(handle) => match handle.child.try_wait() {
            Ok(Some(status)) => Ok(Some(format!("sidecar exited ({status})"))),
            Ok(None) => Ok(None),
            Err(err) => Err(format!("sidecar wait failed: {err}")),
        },
    }
}

fn sidecar_probe(app: &tauri::AppHandle) -> Result<(u32, Option<PathBuf>, Option<String>), String> {
    let state = app.state::<SidecarState>();
    let guard = state
        .0
        .lock()
        .map_err(|_| "sidecar lock poisoned".to_string())?;
    let handle = guard
        .as_ref()
        .ok_or_else(|| "sidecar handle missing".to_string())?;
    Ok((
        handle.child.id(),
        handle.listen_path.clone(),
        handle.boot_token.clone(),
    ))
}

fn wait_for_engine(app: &tauri::AppHandle, timeout: Duration) -> Result<u16, String> {
    let start = Instant::now();
    let mut last = String::from("waiting");
    while start.elapsed() < timeout {
        if let Some(detail) = child_exited(app)? {
            return Err(format!("{detail} before health"));
        }
        match try_engine_ready(app) {
            Ok(port) => {
                if let Some(detail) = child_exited(app)? {
                    return Err(format!("{detail} after health"));
                }
                return Ok(port);
            }
            Err(err) => last = err,
        }
        thread::sleep(Duration::from_millis(200));
    }
    Err(format!("timed out waiting for sidecar health ({last})"))
}

fn try_engine_ready(app: &tauri::AppHandle) -> Result<u16, String> {
    let (sidecar_pid, listen_path, boot_token) = sidecar_probe(app)?;
    let (port, token) = match listen_path.as_deref() {
        Some(path) => {
            let text =
                std::fs::read_to_string(path).map_err(|_| "listen file missing".to_string())?;
            let (port, listen_pid) =
                parse_listen_json(&text).ok_or_else(|| "listen json invalid".to_string())?;
            if !sidecar_owns_listen(port, sidecar_pid, listen_pid) {
                return Err("loopback listener not owned by sidecar".into());
            }
            (port, boot_token.as_deref())
        }
        None => (engine::FALLBACK_PORT, None),
    };
    if !engine::probe_health(port, token).unwrap_or(false) {
        return Err(format!("health not ok on 127.0.0.1:{port}"));
    }
    Ok(port)
}

fn eval_js(win: &WebviewWindow, js: &str) {
    for attempt in 0..5 {
        match win.eval(js) {
            Ok(()) => return,
            Err(err) => {
                eprintln!("Sharecut Studio: webview eval failed (attempt {attempt}): {err}");
                thread::sleep(Duration::from_millis(50));
            }
        }
    }
}

/// Menu id of the native Settings… item (macOS and Linux app menu).
const SETTINGS_MENU_ID: &str = "sharecut.settings";

/// Asks the web app to open its Settings sheet, the same one the in-app menu opens.
fn open_settings(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        eval_js(
            &win,
            "window.dispatchEvent(new Event('sharecut:open-settings'))",
        );
    }
}

fn show_sidecar_error(app: &tauri::AppHandle, detail: &str) {
    let log = sidecar_log_path();
    let msg = format!(
        "Could not start the ShareCut engine ({detail}). Log: {}",
        log.display()
    );
    if let Some(win) = app.get_webview_window("main") {
        if let Ok(js) = serde_json::to_string(&msg) {
            eval_js(
                &win,
                &format!("var el=document.getElementById('status'); if(el) el.textContent={js};"),
            );
        }
    }
}

fn take_pending_project_file(app: &tauri::AppHandle) -> Option<PathBuf> {
    let state = app.try_state::<PendingProjectFile>()?;
    let mut slot = state.0.lock().ok()?;
    slot.take_for_navigation()
}

/// The window starts on the splash and moves to the engine only once it answers: WebView2
/// keeps showing its `ERR_CONNECTION_REFUSED` page if pointed at a port not yet listening.
fn open_engine_window(app: &tauri::AppHandle, port: u16) {
    if let Some(win) = app.get_webview_window("main") {
        let project = take_pending_project_file(app);
        let url = sharecut::project_file::engine_url(port, project.as_deref());
        let target = serde_json::to_string(&url).unwrap_or_else(|_| "\"about:blank\"".into());
        eval_js(&win, &format!("window.location.replace({target})"));
    }
}

/// Push a project file to the page, or hold it until the engine page loads.
fn forward_project_file(app: &tauri::AppHandle, path: PathBuf) {
    let Some(state) = app.try_state::<PendingProjectFile>() else {
        return;
    };
    let action = match state.0.lock() {
        Ok(mut slot) => slot.receive(path.clone()),
        Err(_) => return,
    };
    if action != sharecut::project_file::ReceiveAction::DeliverNow {
        return;
    }
    let (Some(win), Some(text)) = (app.get_webview_window("main"), path.to_str()) else {
        return;
    };
    if let Ok(json) = serde_json::to_string(text) {
        eval_js(&win, &sharecut::project_file::open_project_script(&json));
    }
}

fn forward_project_file_from_args(
    app: &tauri::AppHandle,
    args: impl IntoIterator<Item = std::ffi::OsString>,
    cwd: &std::path::Path,
) {
    if let Some(path) = sharecut::project_file::project_file_from_args(args, cwd) {
        forward_project_file(app, path);
    }
}

fn wait_for_main_window(app: &tauri::AppHandle) -> bool {
    for _ in 0..50 {
        if app.get_webview_window("main").is_some() {
            return true;
        }
        thread::sleep(Duration::from_millis(100));
    }
    false
}

fn focus_main_window(app: &tauri::AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

fn should_open_share(app: &tauri::AppHandle, open_url: &str) -> bool {
    let Some(state) = app.try_state::<LastOpenedShare>() else {
        return false;
    };
    let Ok(guard) = state.0.lock() else {
        return false;
    };
    let now = Instant::now();
    if let Some((prev, at)) = guard.as_ref() {
        if prev == open_url && now.saturating_duration_since(*at) < SHARE_OPEN_DEBOUNCE {
            return false;
        }
    }
    true
}

fn record_share_open(app: &tauri::AppHandle, open_url: &str) {
    let Some(state) = app.try_state::<LastOpenedShare>() else {
        return;
    };
    let Ok(mut guard) = state.0.lock() else {
        return;
    };
    *guard = Some((open_url.to_string(), Instant::now()));
}

fn open_allowed_share(app: &tauri::AppHandle, raw: &str) -> Result<&'static str, String> {
    let link =
        sharecut::parse_share_deep_link(raw).map_err(|_| "unsupported URL scheme".to_string())?;
    if !should_open_share(app, &link.open_url) {
        return Ok("skipped");
    }
    focus_main_window(app);
    #[allow(deprecated)]
    app.shell()
        .open(&link.open_url, None)
        .map_err(|e| e.to_string())?;
    record_share_open(app, &link.open_url);
    Ok("opened")
}

fn setup_deep_links(app: &tauri::App) -> Result<(), Box<dyn std::error::Error>> {
    // Packaged Windows uses the installer's protocol keys: `register_all` can rewrite HKCU
    // to a stale exe path. macOS has no runtime registration: the bundled Info.plist does it.
    #[cfg(any(target_os = "linux", all(debug_assertions, windows)))]
    app.deep_link().register_all()?;

    // A `file:` URL is a project file and never goes to the share opener (`shell().open`).
    // On Windows and Linux a link that launches the app arrives in argv, which `get_current`
    // reads; a second launch's link comes through single-instance to `on_open_url`.
    let start_handle = app.handle().clone();
    match app.deep_link().get_current() {
        Ok(Some(urls)) => {
            for url in urls.into_iter().filter(|url| url.scheme() != "file") {
                if let Err(err) = open_allowed_share(&start_handle, url.as_str()) {
                    eprintln!("Sharecut Studio: deep link open failed: {err}");
                }
            }
        }
        Ok(None) => {}
        Err(err) => {
            eprintln!("Sharecut Studio: could not read startup deep link: {err}");
        }
    }

    let warm_handle = app.handle().clone();
    app.deep_link().on_open_url(move |event| {
        for url in event
            .urls()
            .into_iter()
            .filter(|url| url.scheme() != "file")
        {
            if let Err(err) = open_allowed_share(&warm_handle, url.as_str()) {
                eprintln!("Sharecut Studio: deep link open failed: {err}");
            }
        }
    });
    Ok(())
}

#[tauri::command]
fn open_share_url(app: tauri::AppHandle, url: String) -> Result<&'static str, String> {
    open_allowed_share(&app, &url)
}

fn on_main_page_load(webview: &tauri::Webview, payload: &tauri::webview::PageLoadPayload<'_>) {
    if webview.label() != "main" {
        return;
    }
    let app = webview.app_handle();
    let Some(state) = app.try_state::<PendingProjectFile>() else {
        return;
    };
    match payload.event() {
        tauri::webview::PageLoadEvent::Started => {
            if let Ok(mut slot) = state.0.lock() {
                slot.mark_navigating();
            }
        }
        tauri::webview::PageLoadEvent::Finished => {
            let port = app
                .try_state::<EnginePortState>()
                .and_then(|port_state| port_state.0.lock().ok().and_then(|guard| *guard));
            let pending = match state.0.lock() {
                Ok(mut slot) => slot.on_page_finished(payload.url().as_str(), port),
                Err(_) => None,
            };
            // Drop the slot lock before evaluating JavaScript in the WebView.
            if let Some(text) = pending.as_deref().and_then(std::path::Path::to_str) {
                if let Ok(json) = serde_json::to_string(text) {
                    if let Err(err) =
                        webview.eval(sharecut::project_file::open_project_script(&json))
                    {
                        eprintln!("Sharecut Studio: could not deliver pending project file: {err}");
                    }
                }
            }
        }
    }
}

fn start_sidecar(app: &tauri::AppHandle) -> Result<(), String> {
    let state = app.state::<SidecarState>();
    let mut slot = state
        .0
        .lock()
        .map_err(|_| "sidecar lock poisoned".to_string())?;
    // `RunEvent::Exit` sets this before it takes the lock, so a spawn that
    // loses the race to a quit never leaves an orphan engine behind.
    if !sharecut::spawn_allowed(&EXITING) {
        return Err("ShareCut Studio is quitting".to_string());
    }
    *slot = Some(spawn_sidecar()?);
    Ok(())
}

/// Bring the engine back after an update install failed, on the old version.
fn respawn_engine(app: &tauri::AppHandle) -> Result<(), String> {
    let port_slot = app.state::<EnginePortState>();
    sharecut::clear_engine_port(&port_slot.0);
    if let Some(state) = app.try_state::<PendingProjectFile>() {
        if let Ok(mut slot) = state.0.lock() {
            slot.mark_navigating();
        }
    }
    start_sidecar(app)?;
    let port = wait_for_engine(app, Duration::from_secs(45))?;
    if let Ok(mut slot) = port_slot.0.lock() {
        *slot = Some(port);
    }
    open_engine_window(app, port);
    Ok(())
}

fn shutdown_sidecar(app: &tauri::AppHandle) {
    let taken = app
        .try_state::<SidecarState>()
        .and_then(|state| state.0.lock().ok().and_then(|mut guard| guard.take()));
    let Some(mut handle) = taken else {
        return;
    };
    if let Some(path) = &handle.listen_path {
        if let Err(err) = std::fs::remove_file(path) {
            if err.kind() != io::ErrorKind::NotFound {
                eprintln!(
                    "Sharecut Studio: could not remove listen file {}: {err}",
                    path.display()
                );
            }
        }
    }
    #[cfg(windows)]
    {
        let pid = handle.child.id();
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status();
    }
    let _ = handle.child.kill();
    let _ = handle.child.wait();
}

fn main() {
    #[cfg(target_os = "linux")]
    if std::env::var_os("APPIMAGE").is_some() {
        if let Some((launcher, args)) = cli_links::appimage_command(std::env::args_os().skip(1)) {
            let err = std::env::current_exe()
                .and_then(|exe| cli_links::run_appimage_command(&exe, launcher, &args))
                .expect_err("exec only returns when the bundled launcher could not start");
            eprintln!("Sharecut Studio: could not run bundled {launcher}: {err}");
            std::process::exit(1);
        }
    }
    let engine_port = Arc::new(Mutex::new(None::<u16>));
    let nav_port = engine_port.clone();
    let updater_config = sharecut::updater_config();
    let mut context = tauri::generate_context!();
    if let Some(updater_config) = updater_config {
        updater::inject_config(context.config_mut(), updater_config);
    }
    // Keep single-instance registered first, as the plugin requires.
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, argv, cwd| {
            focus_main_window(app);
            forward_project_file_from_args(
                app,
                argv.into_iter().skip(1).map(std::ffi::OsString::from),
                std::path::Path::new(&cwd),
            );
        }))
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(
            tauri::plugin::Builder::<tauri::Wry, ()>::new("engine-nav")
                .on_navigation(move |_webview, url| {
                    engine::engine_navigation_allowed(
                        url.as_str(),
                        nav_port.lock().ok().and_then(|g| *g),
                    )
                })
                .build(),
        );
    let builder = if updater_config.is_some() {
        builder.plugin(tauri_plugin_updater::Builder::new().build())
    } else {
        builder
    };
    // Windows has no native menu unless the updater needs one.
    let builder = if cfg!(windows) && updater_config.is_none() {
        builder
    } else {
        builder.menu(native_menu).on_menu_event(|app, event| {
            let id = event.id().as_ref();
            if sharecut::is_guarded_quit_menu_item(id) {
                app.exit(0);
            } else if id == updater::MENU_ID {
                updater::on_menu_click(app);
            } else if id == SETTINGS_MENU_ID {
                open_settings(app);
            } else {
                #[cfg(unix)]
                if id == cli_links::INSTALL_MENU_ID {
                    cli_action(app, true);
                } else if id == cli_links::REMOVE_MENU_ID {
                    cli_action(app, false);
                } else if id == cli_links::STATUS_MENU_ID {
                    cli_status(app);
                }
            }
        })
    };
    builder
        .manage(SidecarState(Mutex::new(None)))
        .manage(EnginePortState(engine_port.clone()))
        .manage(LastOpenedShare(Mutex::new(None)))
        .manage(PendingProjectFile(Mutex::new(
            sharecut::project_file::ProjectFileSlot::default(),
        )))
        .manage(CloseGuardState(Mutex::new(CloseGuardStatus::default())))
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.label() != "main" || is_confirmed_exit(window.app_handle()) {
                    return;
                }
                let Some(webview) = window.app_handle().get_webview_window(window.label()) else {
                    api.prevent_close();
                    eprintln!("Sharecut Studio: main close guard has no webview; preventing close");
                    return;
                };
                api.prevent_close();
                match close_guard_decision(&webview) {
                    sharecut::CloseDecision::Allow => {
                        // Exit while the WebView still exists so ExitRequested can
                        // inspect its current guard instead of seeing a missing
                        // window after Tauri's default close destroys it.
                        window.app_handle().exit(0);
                    }
                    sharecut::CloseDecision::Confirm(risk) => {
                        handle_main_window_close(window, risk);
                    }
                }
            }
        })
        .on_page_load(on_main_page_load)
        .invoke_handler(tauri::generate_handler![open_share_url])
        .setup(move |app| {
            setup_deep_links(app)?;
            if let Ok(cwd) = std::env::current_dir() {
                forward_project_file_from_args(app.handle(), std::env::args_os().skip(1), &cwd);
            }
            if let Some(win) = app.get_webview_window("main") {
                media_capture::install_engine_media_handler(&win, engine_port.clone());
            }
            let handle = app.handle().clone();
            let engine_port = engine_port.clone();
            match start_sidecar(app.handle()) {
                Ok(()) => {
                    thread::spawn(move || {
                        let health = wait_for_engine(&handle, Duration::from_secs(45));
                        if !wait_for_main_window(&handle) {
                            eprintln!(
                                "Sharecut Studio: main window missing after sidecar wait ({health:?})"
                            );
                            return;
                        }
                        match health {
                            Ok(port) => match engine_port.lock() {
                                Ok(mut guard) => {
                                    *guard = Some(port);
                                    drop(guard);
                                    open_engine_window(&handle, port);
                                    #[cfg(unix)]
                                    prompt_cli_once(&handle);
                                    updater::start_launch_check(&handle);
                                }
                                Err(_) => {
                                    show_sidecar_error(&handle, "engine port lock poisoned");
                                }
                            },
                            Err(detail) => show_sidecar_error(&handle, &detail),
                        }
                    });
                }
                Err(err) => {
                    eprintln!("Sharecut Studio: failed to start Python sidecar: {err}");
                    eprintln!("Ensure `podcast` is on PATH or bundle sharecut-sidecar.");
                    let handle = app.handle().clone();
                    thread::spawn(move || {
                        if wait_for_main_window(&handle) {
                            show_sidecar_error(&handle, &err);
                        } else {
                            eprintln!(
                                "Sharecut Studio: main window missing; spawn error was: {err}"
                            );
                        }
                    });
                }
            }
            Ok(())
        })
        .build(context)
        .expect("error while building Sharecut Studio")
        .run(|app_handle, event| {
            match event {
                RunEvent::ExitRequested { api, .. } => match updater::gate_exit(app_handle) {
                    sharecut::RestartGate::Proceed => {}
                    sharecut::RestartGate::Refuse | sharecut::RestartGate::Installing => {
                        api.prevent_exit()
                    }
                    sharecut::RestartGate::NotPending => {
                    if let Some(risk) = handle_exit_requested(app_handle) {
                        api.prevent_exit();
                        if let Some(webview) = app_handle.get_webview_window("main") {
                            request_close_confirmation(&webview, risk);
                        } else {
                            eprintln!("Sharecut Studio: could not show close confirmation");
                        }
                    }
                    }
                },
                RunEvent::Exit => {
                    sharecut::mark_exiting(&EXITING);
                    shutdown_sidecar(app_handle);
                    if updater::take_restart_on_exit() {
                        tauri::process::restart(&app_handle.env());
                    }
                }
                #[cfg(target_os = "macos")]
                RunEvent::Opened { urls } => {
                    for path in urls
                        .iter()
                        .filter_map(sharecut::project_file::project_file_from_file_url)
                    {
                        focus_main_window(app_handle);
                        forward_project_file(app_handle, path);
                    }
                }
                _ => {}
            }
        });
}
