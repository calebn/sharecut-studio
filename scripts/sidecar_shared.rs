//! Shared by `sidecar_launcher.rs` (rustc) and the Tauri `sharecut` lib (`include!`).

use std::env;
use std::fs::{create_dir_all, metadata, rename, File, OpenOptions};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

/// Sidecar stdout/stderr log (GUI-subsystem Windows has no console).
pub fn sidecar_log_path() -> PathBuf {
    if let Ok(dir) = env::var("LOCALAPPDATA") {
        if !dir.is_empty() {
            return PathBuf::from(dir)
                .join("SharecutStudio")
                .join("sidecar.log");
        }
    }
    if let Ok(dir) = env::var("XDG_STATE_HOME") {
        if !dir.is_empty() {
            return PathBuf::from(dir)
                .join("SharecutStudio")
                .join("sidecar.log");
        }
    }
    if let Ok(home) = env::var("HOME") {
        if cfg!(target_os = "macos") {
            return PathBuf::from(home)
                .join("Library")
                .join("Logs")
                .join("ShareCut Studio")
                .join("sidecar.log");
        }
        return PathBuf::from(home)
            .join(".local")
            .join("state")
            .join("SharecutStudio")
            .join("sidecar.log");
    }
    env::temp_dir().join("sharecut-sidecar.log")
}

const SIDECAR_LOG_LIMIT_BYTES: u64 = 10 * 1024 * 1024;

/// Over `limit`, the log becomes `*.old.log`, replacing the one before it. The help report
/// packs every `*.log` of the folder.
fn rotate_log(path: &Path, limit: u64) {
    if metadata(path).is_ok_and(|log| log.len() > limit) {
        let _ = rename(path, path.with_extension("old.log"));
    }
}

/// Open the log to append at a launch, after setting aside one that grew too long.
pub fn open_sidecar_log() -> Option<File> {
    let path = sidecar_log_path();
    if let Some(parent) = path.parent() {
        let _ = create_dir_all(parent);
    }
    rotate_log(&path, SIDECAR_LOG_LIMIT_BYTES);
    OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .ok()
}

/// Windows `CREATE_NO_WINDOW` — hide the console for GUI-subsystem hosts.
#[cfg(windows)]
pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[cfg(windows)]
pub fn apply_create_no_window(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    cmd.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
pub fn apply_create_no_window(_cmd: &mut Command) {}

/// Detached GUI child stdio: no console window; stdout/stderr to the sidecar log,
/// else `Stdio::null()` (GUI-subsystem hosts have nowhere else to write).
pub fn detach_to_sidecar_log(cmd: &mut Command) {
    apply_create_no_window(cmd);
    if let Some(log) = open_sidecar_log() {
        if let Ok(err_log) = log.try_clone() {
            cmd.stdout(Stdio::from(log)).stderr(Stdio::from(err_log));
            return;
        }
    }
    cmd.stdout(Stdio::null()).stderr(Stdio::null());
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::{read_to_string, remove_dir_all, write};

    #[test]
    fn a_log_over_the_limit_replaces_the_older_one() {
        let dir = env::temp_dir().join(format!("sharecut-log-{}", std::process::id()));
        create_dir_all(&dir).expect("scratch dir");
        let (log, old) = (dir.join("sidecar.log"), dir.join("sidecar.old.log"));
        write(&old, "older").expect("old log");
        write(&log, "12345").expect("log");

        rotate_log(&log, 5);
        assert_eq!(read_to_string(&old).expect("old log"), "older");
        rotate_log(&log, 4);
        assert_eq!(read_to_string(&old).expect("old log"), "12345");
        assert!(!log.exists());
        rotate_log(&log, 4);
        assert!(old.exists());

        let _ = remove_dir_all(&dir);
    }
}
