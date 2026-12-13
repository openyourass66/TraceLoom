use crate::sidecar::{BackendStatus, Sidecar};
use serde_json::{json, Value};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, RwLock};
use std::thread;
use std::time::{Duration, Instant};

pub const LIBRARY_OPEN_FAILED: &str = "LIBRARY_OPEN_FAILED";
const BACKEND_UNAVAILABLE: &str = "BACKEND_UNAVAILABLE";
const REQUEST_FAILED: &str = "REQUEST_FAILED";
const ACTIVE_LIBRARY_FILE: &str = "active-library.json";
const DATABASE_FILE: &str = "zhiji.sqlite3";
const VAULT_FILE: &str = "zhiji.vault";
const SWITCH_TIMEOUT: Duration = Duration::from_secs(15);
const STATUS_POLL_INTERVAL: Duration = Duration::from_millis(100);
const TEMP_FILE_ATTEMPTS: u8 = 16;

static TEMP_FILE_COUNTER: AtomicU64 = AtomicU64::new(0);

/// Resolve the directory that owns the startup library selection.
///
/// A fresh installation uses `<executable directory>/data`. Existing data in
/// the legacy application-data directory is kept to avoid opening an empty
/// library after an upgrade. If the installation directory is not writable,
/// the legacy directory remains the safe fallback.
pub fn resolve_library_root(executable: &Path, legacy_root: &Path) -> std::io::Result<PathBuf> {
    let install_root = executable
        .parent()
        .ok_or_else(|| {
            std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "cannot determine the application installation directory",
            )
        })?
        .join("data");

    if has_library_state(&install_root) {
        prepare_library_root(&install_root)?;
        return Ok(install_root);
    }
    if has_library_state(legacy_root) {
        prepare_library_root(legacy_root)?;
        return Ok(legacy_root.to_path_buf());
    }

    match prepare_library_root(&install_root) {
        Ok(()) => Ok(install_root),
        Err(install_error) => prepare_library_root(legacy_root)
            .map(|_| legacy_root.to_path_buf())
            .map_err(|legacy_error| {
                std::io::Error::new(
                    std::io::ErrorKind::Other,
                    format!(
                        "unable to create a writable library directory; install data: \
                         {install_error}; legacy data: {legacy_error}"
                    ),
                )
            }),
    }
}

fn has_library_state(root: &Path) -> bool {
    [ACTIVE_LIBRARY_FILE, DATABASE_FILE, VAULT_FILE]
        .iter()
        .any(|name| root.join(name).exists())
}

fn prepare_library_root(root: &Path) -> std::io::Result<()> {
    fs::create_dir_all(root)?;
    for _ in 0..TEMP_FILE_ATTEMPTS {
        let probe = root.join(format!(
            ".zhiji-write-probe-{}-{}.tmp",
            std::process::id(),
            TEMP_FILE_COUNTER.fetch_add(1, Ordering::Relaxed)
        ));
        let mut file = match OpenOptions::new().write(true).create_new(true).open(&probe) {
            Ok(file) => file,
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(error),
        };
        let result = file.write_all(b"zhiji").and_then(|_| file.sync_all());
        drop(file);
        let _ = fs::remove_file(&probe);
        return result;
    }
    Err(std::io::Error::new(
        std::io::ErrorKind::AlreadyExists,
        "unable to reserve a write probe",
    ))
}

/// Owns the sidecar together with the directory it serves so that an ordinary
/// request and a library switch can never observe different workspaces.
pub struct Library {
    root: PathBuf,
    executable: PathBuf,
    state: RwLock<OpenLibrary>,
    last_restored: Mutex<Option<PathBuf>>,
}

struct OpenLibrary {
    workspace: PathBuf,
    sidecar: Option<Sidecar>,
}

enum LibrarySelection {
    Default,
    Configured(PathBuf),
    Invalid,
}

impl Library {
    /// Start the initial sidecar, preferring the persisted library selection.
    ///
    /// A persisted path without a database is reported as failed instead of
    /// creating an empty database there. The summary-drill ledger always lives
    /// under `root`, independent of the selected library.
    pub fn start(executable: PathBuf, root: PathBuf) -> Self {
        let (workspace, sidecar) = match read_library_selection(&root) {
            LibrarySelection::Default => (
                root.clone(),
                Some(Sidecar::start(
                    executable.clone(),
                    root.clone(),
                    root.clone(),
                )),
            ),
            LibrarySelection::Configured(path) => {
                if is_library_dir(&path) {
                    (
                        path.clone(),
                        Some(Sidecar::start(executable.clone(), path, root.clone())),
                    )
                } else {
                    (path, None)
                }
            }
            LibrarySelection::Invalid => (root.clone(), None),
        };

        Self {
            root,
            executable,
            state: RwLock::new(OpenLibrary { workspace, sidecar }),
            last_restored: Mutex::new(None),
        }
    }

    /// Never blocks: a library switch is reported as still starting.
    pub fn status(&self) -> BackendStatus {
        match self.state.try_read() {
            Ok(state) => state
                .sidecar
                .as_ref()
                .map(Sidecar::status)
                .unwrap_or(BackendStatus::Failed),
            Err(_) => BackendStatus::Starting,
        }
    }

    /// Returns `None` while a switch owns the state, so the UI can show that
    /// the path is in transition instead of an older library.
    pub fn current_path(&self) -> Option<String> {
        self.state
            .try_read()
            .ok()
            .map(|state| state.workspace.to_string_lossy().into_owned())
    }

    /// Run one fixed backend request while holding the read guard.
    pub fn with_sidecar<T>(
        &self,
        task: impl FnOnce(&Sidecar) -> Result<T, String>,
    ) -> Result<T, String> {
        self.with_sidecar_at(None, task)
    }

    pub fn with_sidecar_at<T>(
        &self,
        expected_path: Option<&str>,
        task: impl FnOnce(&Sidecar) -> Result<T, String>,
    ) -> Result<T, String> {
        let state = self.state.read().map_err(|_| REQUEST_FAILED.to_string())?;
        if expected_path.is_some_and(|expected| state.workspace.to_string_lossy() != expected) {
            return Err(REQUEST_FAILED.to_string());
        }
        state
            .sidecar
            .as_ref()
            .ok_or_else(|| BACKEND_UNAVAILABLE.to_string())
            .and_then(task)
    }

    pub fn backup(
        &self,
        path: PathBuf,
        include_private: bool,
        password: Option<String>,
    ) -> Result<Value, String> {
        self.with_sidecar(|sidecar| sidecar.create_backup(path, include_private, password))
    }

    pub fn restore_backup(
        &self,
        path: PathBuf,
        parent: PathBuf,
        password: Option<String>,
    ) -> Result<Value, String> {
        let result = self.with_sidecar(|sidecar| sidecar.restore_backup(path, parent, password))?;
        self.remember_restored(&result);
        Ok(result)
    }

    /// Create an encrypted copy of the current library in a chosen parent
    /// directory. The source library is never replaced; the returned path can
    /// be opened through the same restored-library flow.
    pub fn encrypt_library(&self, parent: PathBuf) -> Result<Value, String> {
        if self.is_encrypted() == Some(true) {
            return Err("LIBRARY_ALREADY_ENCRYPTED".to_string());
        }
        let result = self.with_sidecar(|sidecar| sidecar.encrypt_library(parent))?;
        self.remember_restored(&result);
        Ok(result)
    }

    fn remember_restored(&self, result: &Value) {
        if let Some(restored) = result.get("path").and_then(Value::as_str) {
            let restored = PathBuf::from(restored);
            if restored.is_absolute() {
                if let Ok(mut last_restored) = self.last_restored.lock() {
                    *last_restored = Some(restored);
                }
            }
        }
    }

    /// The current library is encrypted when its directory holds `zhiji.vault`.
    /// Returns `None` while a switch owns the state.
    pub fn is_encrypted(&self) -> Option<bool> {
        self.state
            .try_read()
            .ok()
            .map(|state| is_encrypted_dir(&state.workspace))
    }

    /// Only directories produced by a restore in this session are accepted.
    pub fn restored_library(&self) -> Option<PathBuf> {
        self.last_restored.lock().ok().and_then(|path| path.clone())
    }

    /// Switch the active library under the write guard.
    ///
    /// New requests wait until the candidate is ready and the old service has
    /// stopped. Any failure leaves the old service and persisted selection in
    /// place.
    pub fn open_library(&self, selected: PathBuf) -> Result<Value, String> {
        let candidate = selected
            .canonicalize()
            .map_err(|_| LIBRARY_OPEN_FAILED.to_string())?;
        if !is_library_dir(&candidate) {
            return Err(LIBRARY_OPEN_FAILED.to_string());
        }
        let display = if selected.is_absolute() {
            selected
        } else {
            candidate.clone()
        };
        let display_text = display
            .to_str()
            .ok_or_else(|| LIBRARY_OPEN_FAILED.to_string())?
            .to_owned();

        let mut state = self
            .state
            .write()
            .map_err(|_| LIBRARY_OPEN_FAILED.to_string())?;

        if same_library(&state.workspace, &candidate) {
            match state.sidecar.as_ref().map(Sidecar::status) {
                Some(BackendStatus::Ready) => {
                    return Ok(json!({ "path": state.workspace.to_string_lossy() }));
                }
                Some(BackendStatus::Starting) => return Err(LIBRARY_OPEN_FAILED.to_string()),
                _ => {}
            }
        }

        let candidate_sidecar =
            Sidecar::start(self.executable.clone(), display.clone(), self.root.clone());
        if !await_ready(&candidate_sidecar) {
            candidate_sidecar.stop();
            return Err(LIBRARY_OPEN_FAILED.to_string());
        }
        if write_active_library(&self.root, &display).is_err() {
            candidate_sidecar.stop();
            return Err(LIBRARY_OPEN_FAILED.to_string());
        }

        let previous = std::mem::replace(&mut state.sidecar, Some(candidate_sidecar));
        state.workspace = display;
        if let Some(previous) = previous {
            previous.stop();
        }
        drop(state);

        Ok(json!({ "path": display_text }))
    }

    pub fn stop(&self) {
        let mut state = match self.state.write() {
            Ok(state) => state,
            Err(poisoned) => poisoned.into_inner(),
        };
        if let Some(sidecar) = state.sidecar.take() {
            sidecar.stop();
        }
    }
}

fn await_ready(sidecar: &Sidecar) -> bool {
    let deadline = Instant::now() + SWITCH_TIMEOUT;
    loop {
        match sidecar.status() {
            BackendStatus::Ready => return true,
            BackendStatus::Failed | BackendStatus::Stopped => return false,
            BackendStatus::Starting => {
                if Instant::now() >= deadline {
                    return false;
                }
                thread::sleep(STATUS_POLL_INTERVAL);
            }
        }
    }
}

fn is_library_dir(path: &Path) -> bool {
    path.join(DATABASE_FILE)
        .metadata()
        .is_ok_and(|file| file.is_file() && file.len() > 0)
}

fn is_encrypted_dir(path: &Path) -> bool {
    path.join(VAULT_FILE)
        .metadata()
        .is_ok_and(|file| file.is_file())
}

fn same_library(current: &Path, candidate: &Path) -> bool {
    current
        .canonicalize()
        .map(|path| path == candidate)
        .unwrap_or(false)
}

fn read_library_selection(root: &Path) -> LibrarySelection {
    let bytes = match fs::read(root.join(ACTIVE_LIBRARY_FILE)) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            return LibrarySelection::Default;
        }
        Err(_) => return LibrarySelection::Invalid,
    };
    let value: Value = match serde_json::from_slice(&bytes) {
        Ok(value) => value,
        Err(_) => return LibrarySelection::Invalid,
    };
    let Some(path) = value.get("path").and_then(Value::as_str) else {
        return LibrarySelection::Invalid;
    };
    let path = PathBuf::from(path);
    if path.as_os_str().is_empty() || !path.is_absolute() {
        return LibrarySelection::Invalid;
    }
    LibrarySelection::Configured(path)
}

/// Publish the selection atomically with a synced temporary file and rename.
fn write_active_library(root: &Path, workspace: &Path) -> Result<(), ()> {
    let workspace = workspace.to_str().ok_or(())?;
    let payload = serde_json::to_vec(&json!({ "path": workspace })).map_err(|_| ())?;
    fs::create_dir_all(root).map_err(|_| ())?;
    let target = root.join(ACTIVE_LIBRARY_FILE);

    for _ in 0..TEMP_FILE_ATTEMPTS {
        let temp = root.join(format!(
            ".active-library-{}-{}.tmp",
            std::process::id(),
            TEMP_FILE_COUNTER.fetch_add(1, Ordering::Relaxed)
        ));
        let mut file = match OpenOptions::new().write(true).create_new(true).open(&temp) {
            Ok(file) => file,
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(_) => return Err(()),
        };

        let written = file.write_all(&payload);
        let written = written.and_then(|_| file.sync_all());
        drop(file);
        if written.is_err() {
            let _ = fs::remove_file(&temp);
            return Err(());
        }
        if fs::rename(&temp, &target).is_err() {
            let _ = fs::remove_file(&temp);
            return Err(());
        }
        return Ok(());
    }
    Err(())
}

#[cfg(test)]
mod tests {
    use super::{
        is_library_dir, read_library_selection, resolve_library_root, write_active_library,
        LibrarySelection, DATABASE_FILE, VAULT_FILE,
    };
    use std::fs;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_root(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let root = std::env::temp_dir().join(format!(
            "zhiji-library-{}-{tag}-{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&root).expect("temp root");
        root
    }

    #[test]
    fn defaults_without_a_selection_file() {
        let root = unique_root("default");
        assert!(matches!(
            read_library_selection(&root),
            LibrarySelection::Default
        ));
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn persists_and_replaces_the_active_library() {
        let root = unique_root("persist");
        let first = root.join("first");
        let second = root.join("second");
        for library in [&first, &second] {
            fs::create_dir_all(library).expect("library");
            fs::write(library.join(DATABASE_FILE), b"db").expect("database");
        }

        write_active_library(&root, &first).expect("first selection");
        match read_library_selection(&root) {
            LibrarySelection::Configured(path) => assert_eq!(path, first),
            _ => panic!("expected configured library"),
        }

        write_active_library(&root, &second).expect("replacement selection");
        match read_library_selection(&root) {
            LibrarySelection::Configured(path) => assert_eq!(path, second),
            _ => panic!("expected configured library"),
        }
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn recognizes_plaintext_and_encrypted_libraries() {
        let root = unique_root("detect");
        let plain = root.join("plain");
        let encrypted = root.join("encrypted");
        let empty = root.join("empty");
        for library in [&plain, &encrypted, &empty] {
            fs::create_dir_all(library).expect("library");
        }
        fs::write(plain.join(DATABASE_FILE), b"db").expect("database");
        fs::write(encrypted.join(VAULT_FILE), b"vault").expect("vault");
        assert!(!is_library_dir(&encrypted));
        fs::write(encrypted.join(DATABASE_FILE), b"encrypted db").expect("database");
        assert!(!super::is_encrypted_dir(&plain));
        assert!(super::is_encrypted_dir(&encrypted));
        assert!(is_library_dir(&plain));
        assert!(is_library_dir(&encrypted));
        assert!(!is_library_dir(&empty));
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn rejects_a_malformed_selection_file() {
        let root = unique_root("invalid");
        fs::write(root.join("active-library.json"), b"not json").expect("selection");
        assert!(matches!(
            read_library_selection(&root),
            LibrarySelection::Invalid
        ));
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn fresh_install_uses_the_install_data_directory() {
        let root = unique_root("fresh-install");
        let install = root.join("install");
        let legacy = root.join("legacy");
        fs::create_dir_all(&install).expect("install directory");

        let resolved = resolve_library_root(&install.join("zhiji.exe"), &legacy)
            .expect("resolved library root");

        assert_eq!(resolved, install.join("data"));
        assert!(resolved.is_dir());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn existing_legacy_library_is_preserved() {
        let root = unique_root("legacy");
        let install = root.join("install");
        let legacy = root.join("legacy");
        fs::create_dir_all(&install).expect("install directory");
        fs::create_dir_all(&legacy).expect("legacy directory");
        fs::write(legacy.join(DATABASE_FILE), b"db").expect("legacy database");

        let resolved = resolve_library_root(&install.join("zhiji.exe"), &legacy)
            .expect("resolved library root");

        assert_eq!(resolved, legacy);
        assert!(!install.join("data").exists());
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn install_selection_takes_precedence_over_legacy_state() {
        let root = unique_root("selection");
        let install = root.join("install");
        let data = install.join("data");
        let legacy = root.join("legacy");
        let selected = root.join("selected");
        fs::create_dir_all(&install).expect("install directory");
        fs::create_dir_all(&legacy).expect("legacy directory");
        fs::create_dir_all(&selected).expect("selected directory");
        fs::write(legacy.join(DATABASE_FILE), b"legacy db").expect("legacy database");
        write_active_library(&data, &selected).expect("install selection");

        let resolved = resolve_library_root(&install.join("zhiji.exe"), &legacy)
            .expect("resolved library root");

        assert_eq!(resolved, data);
        match read_library_selection(&resolved) {
            LibrarySelection::Configured(path) => assert_eq!(path, selected),
            _ => panic!("expected configured library"),
        }
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn unwritable_install_data_falls_back_to_legacy_root() {
        let root = unique_root("fallback");
        let install = root.join("install");
        let legacy = root.join("legacy");
        fs::create_dir_all(&install).expect("install directory");
        fs::write(install.join("data"), b"not a directory").expect("blocking file");

        let resolved = resolve_library_root(&install.join("zhiji.exe"), &legacy)
            .expect("resolved library root");

        assert_eq!(resolved, legacy);
        assert!(legacy.is_dir());
        let _ = fs::remove_dir_all(root);
    }
}
