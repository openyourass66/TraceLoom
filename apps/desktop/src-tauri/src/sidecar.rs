use reqwest::Method;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fmt::Write as _;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::windows::io::AsRawHandle;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const POLL_INTERVAL: Duration = Duration::from_millis(100);
const STARTUP_TIMEOUT: Duration = Duration::from_secs(12);
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(4);
const HEALTH_TIMEOUT: Duration = Duration::from_secs(2);
const REQUEST_TIMEOUT: Duration = Duration::from_secs(120);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);
const BACKEND_UNAVAILABLE: &str = "BACKEND_UNAVAILABLE";
const REQUEST_FAILED: &str = "REQUEST_FAILED";
const VALIDATION_FAILED: &str = "VALIDATION_FAILED";
const FILE_PATH_INVALID: &str = "FILE_PATH_INVALID";

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum BackendStatus {
    Starting,
    Ready,
    Failed,
    Stopped,
}

pub struct Sidecar {
    status: Arc<Mutex<BackendStatus>>,
    session: Arc<Mutex<Option<Session>>>,
    worker: Mutex<Option<Worker>>,
}

pub struct MaterialResponse {
    pub status: u16,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

struct Worker {
    shutdown: mpsc::Sender<()>,
    handle: JoinHandle<()>,
}

#[derive(Clone)]
struct Session {
    port: u16,
    token: String,
    client: reqwest::blocking::Client,
}

impl Sidecar {
    /// `usage_dir` is the application's single summary-drill ledger. It is not
    /// the active library, so switching libraries keeps the same budget.
    pub fn start(executable: PathBuf, data_dir: PathBuf, usage_dir: PathBuf) -> Self {
        let status = Arc::new(Mutex::new(BackendStatus::Starting));
        let session = Arc::new(Mutex::new(None));
        let worker_status = Arc::clone(&status);
        let worker_session = Arc::clone(&session);
        let (shutdown, receiver) = mpsc::channel();

        let handle = thread::spawn(move || {
            let final_status = match supervise(
                executable,
                data_dir,
                usage_dir,
                &worker_status,
                &worker_session,
                &receiver,
            ) {
                Ok(()) => BackendStatus::Stopped,
                Err(()) => BackendStatus::Failed,
            };
            *worker_session.lock().expect("sidecar session") = None;
            *worker_status.lock().expect("sidecar status") = final_status;
        });

        Self {
            status,
            session,
            worker: Mutex::new(Some(Worker { shutdown, handle })),
        }
    }

    pub fn status(&self) -> BackendStatus {
        *self.status.lock().expect("sidecar status")
    }

    pub fn stop(&self) {
        *self.session.lock().expect("sidecar session") = None;
        let worker = self.worker.lock().expect("sidecar worker").take();
        if let Some(worker) = worker {
            let _ = worker.shutdown.send(());
            let _ = worker.handle.join();
        }
    }

    pub fn list_entries(&self, deleted: bool) -> Result<Vec<Value>, String> {
        let session = self.session()?;
        let value = session.request(
            Method::GET,
            &format!("/entries?deleted={deleted}&summary=true"),
            None,
        )?;
        match value {
            Value::Array(entries) => Ok(entries),
            _ => Err(REQUEST_FAILED.to_string()),
        }
    }

    pub fn entry(&self, id: &str) -> Result<Value, String> {
        let path = entry_path(id, "")?;
        let session = self.session()?;
        session.request(Method::GET, &path, None)
    }

    pub fn create_entry(&self, data: &Value) -> Result<Value, String> {
        let session = self.session()?;
        session.request(Method::POST, "/entries", Some(data))
    }

    pub fn update_entry(&self, id: &str, data: &Value) -> Result<Value, String> {
        let path = entry_path(id, "")?;
        let session = self.session()?;
        session.request(Method::PUT, &path, Some(data))
    }

    pub fn entry_history(
        &self,
        id: &str,
        version: Option<i64>,
        expected_version: Option<i64>,
    ) -> Result<Value, String> {
        let (method, suffix, body) = match (version, expected_version) {
            (None, None) => (Method::GET, "/history".to_string(), None),
            (Some(version), None) if version > 0 => {
                (Method::GET, format!("/history/{version}"), None)
            }
            (Some(version), Some(expected_version)) if version > 0 && expected_version > 0 => (
                Method::POST,
                "/history/restore".to_string(),
                Some(json!({ "version": version, "expected_version": expected_version })),
            ),
            _ => return Err(VALIDATION_FAILED.to_string()),
        };
        let path = entry_path(id, &suffix)?;
        self.session()?.request(method, &path, body.as_ref())
    }

    pub fn list_attachments(&self, id: &str) -> Result<Value, String> {
        self.session()?
            .request(Method::GET, &entry_path(id, "/attachments")?, None)
    }

    pub fn add_attachments(&self, id: &str, paths: Vec<PathBuf>) -> Result<Value, String> {
        let paths = paths
            .into_iter()
            .map(validated_path)
            .collect::<Result<Vec<_>, _>>()?;
        let path = entry_path(id, "/attachments")?;
        self.session()?
            .request_long(Method::POST, &path, Some(&json!({ "paths": paths })))
    }

    pub fn remove_attachment(&self, id: &str, attachment_id: &str) -> Result<Value, String> {
        let path = attachment_path(id, attachment_id, "")?;
        self.session()?.request(Method::DELETE, &path, None)
    }

    pub fn save_attachment(
        &self,
        id: &str,
        attachment_id: &str,
        path: PathBuf,
    ) -> Result<Value, String> {
        let path_text = validated_path(path)?;
        let route = attachment_path(id, attachment_id, "/save")?;
        self.session()?
            .request_long(Method::POST, &route, Some(&json!({ "path": path_text })))
    }

    pub fn trash_entry(&self, id: &str, expected_version: i64) -> Result<Value, String> {
        self.change_entry_state(id, expected_version, "trash")
    }

    pub fn restore_entry(&self, id: &str, expected_version: i64) -> Result<Value, String> {
        self.change_entry_state(id, expected_version, "restore")
    }

    pub fn bulk_entries(&self, action: &str, ids: &[String]) -> Result<Value, String> {
        if !matches!(action, "trash" | "restore" | "purge")
            || ids.is_empty()
            || ids.len() > 100
            || !ids.iter().all(|id| is_entry_id(id))
        {
            return Err(VALIDATION_FAILED.to_string());
        }
        let body = json!({ "action": action, "ids": ids });
        self.session()?
            .request_long(Method::POST, "/entries/bulk", Some(&body))
    }

    fn change_entry_state(
        &self,
        id: &str,
        expected_version: i64,
        action: &str,
    ) -> Result<Value, String> {
        let path = entry_path(id, &format!("/{action}"))?;
        let body = json!({ "expected_version": expected_version });
        let session = self.session()?;
        session.request(Method::POST, &path, Some(&body))
    }

    pub fn import(&self, paths: Vec<PathBuf>) -> Result<Vec<Value>, String> {
        let mut selected = Vec::with_capacity(paths.len());
        for path in paths {
            selected.push(validated_path(path)?);
        }
        let body = json!({ "paths": selected });
        let session = self.session()?;
        let value = session.request_long(Method::POST, "/imports", Some(&body))?;
        match value {
            Value::Array(imported) => Ok(imported),
            _ => Err(REQUEST_FAILED.to_string()),
        }
    }

    pub fn import_web(&self, url: String) -> Result<Value, String> {
        let body = json!({ "url": url });
        self.session()?
            .request(Method::POST, "/imports/web", Some(&body))
    }

    pub fn extension(&self, action: &str, data: &Value) -> Result<Value, String> {
        let session = self.session()?;
        let path = match action {
            "chat_import" => "/imports/chat",
            "offsite" => "/backups/offsite",
            "media" => "/media/extract",
            "web" => "/questions/web",
            "grant" => "/access/grant",
            "revoke" => "/access/revoke",
            "access_status" => return session.request(Method::GET, "/access/status", None),
            "media_status" => return session.request(Method::GET, "/media/status", None),
            _ => return Err(VALIDATION_FAILED.to_string()),
        };
        session.request_long(Method::POST, path, Some(data))
    }

    pub fn folder_watch(&self, action: &str, path: Option<PathBuf>) -> Result<Value, String> {
        let session = self.session()?;
        match action {
            "status" => session.request(Method::GET, "/imports/watch", None),
            "start" => {
                let path = validated_path(path.ok_or("FILE_PATH_INVALID")?)?;
                session.request_long(
                    Method::POST,
                    "/imports/watch/start",
                    Some(&json!({ "path": path })),
                )
            }
            "scan" => session.request_long(Method::POST, "/imports/watch/scan", None),
            "stop" => session.request_long(Method::POST, "/imports/watch/stop", None),
            _ => Err(VALIDATION_FAILED.to_string()),
        }
    }

    pub fn knowledge(
        &self,
        action: &str,
        source_id: Option<&str>,
        data: Option<&Value>,
    ) -> Result<Value, String> {
        let session = self.session()?;
        match action {
            "sources" => session.request(Method::GET, "/knowledge/sources", None),
            "folders" => session.request(Method::GET, "/knowledge/folders", None),
            "create_folder" => {
                let data = data
                    .filter(|value| value.is_object())
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request(Method::POST, "/knowledge/folders", Some(data))
            }
            "update_folder" => {
                let id = source_id
                    .filter(|value| is_entry_id(value))
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                let data = data
                    .filter(|value| value.is_object())
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request(Method::PATCH, &format!("/knowledge/folders/{id}"), Some(data))
            }
            "delete_folder" => {
                let id = source_id
                    .filter(|value| is_entry_id(value))
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request(Method::DELETE, &format!("/knowledge/folders/{id}"), None)
            }
            "assign_folder" => {
                let id = source_id
                    .filter(|value| is_entry_id(value))
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                let data = data
                    .filter(|value| value.is_object())
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request(
                    Method::POST,
                    &format!("/knowledge/folders/{id}/assign"),
                    Some(data),
                )
            }
            "copy_journal" => {
                let data = data
                    .filter(|value| value.is_object())
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request(Method::POST, "/knowledge/copies", Some(data))
            }
            "refresh_copy" => {
                let id = source_id
                    .filter(|value| is_entry_id(value))
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                let data = data
                    .filter(|value| value.is_object())
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request(
                    Method::POST,
                    &format!("/knowledge/copies/{id}/refresh"),
                    Some(data),
                )
            }
            "start" => {
                let data = data
                    .filter(|value| value.is_object())
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request_long(Method::POST, "/knowledge/sources", Some(data))
            }
            "scan" | "toggle" => {
                let id = source_id
                    .filter(|value| is_entry_id(value))
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                let suffix = if action == "scan" { "scan" } else { "toggle" };
                let body = if action == "toggle" {
                    Some(
                        data.filter(|value| value.is_object())
                            .ok_or_else(|| VALIDATION_FAILED.to_string())?,
                    )
                } else {
                    None
                };
                session.request_long(
                    Method::POST,
                    &format!("/knowledge/sources/{id}/{suffix}"),
                    body,
                )
            }
            "import_material" => {
                let id = source_id
                    .filter(|value| is_entry_id(value))
                    .ok_or_else(|| VALIDATION_FAILED.to_string())?;
                session.request_long(
                    Method::POST,
                    &format!("/knowledge/materials/{id}/import"),
                    None,
                )
            }
            _ => Err(VALIDATION_FAILED.to_string()),
        }
    }

    pub fn material_content(
        &self,
        entry_id: &str,
        range: Option<&str>,
        head: bool,
    ) -> Result<MaterialResponse, String> {
        if !is_entry_id(entry_id) {
            return Err(VALIDATION_FAILED.to_string());
        }
        if range.is_some_and(|value| {
            value.len() > 100
                || !value.starts_with("bytes=")
                || !value
                    .bytes()
                    .all(|byte| byte.is_ascii_digit() || matches!(byte, b'b' | b'y' | b't' | b'e' | b's' | b'=' | b'-' | b','))
        }) {
            return Err(VALIDATION_FAILED.to_string());
        }
        let session = self.session()?;
        let mut request = session
            .client
            .request(
                if head { Method::HEAD } else { Method::GET },
                format!(
                    "http://127.0.0.1:{}/knowledge/materials/{entry_id}/content",
                    session.port
                ),
            )
            .bearer_auth(&session.token);
        if let Some(range) = range {
            request = request.header(reqwest::header::RANGE, range);
        }
        let response = request
            .send()
            .map_err(|_| REQUEST_FAILED.to_string())?;
        let status = response.status().as_u16();
        let mut headers = Vec::new();
        for name in [
            reqwest::header::CONTENT_TYPE,
            reqwest::header::CONTENT_LENGTH,
            reqwest::header::CONTENT_RANGE,
            reqwest::header::ACCEPT_RANGES,
            reqwest::header::CONTENT_DISPOSITION,
            reqwest::header::CACHE_CONTROL,
            reqwest::header::ACCESS_CONTROL_ALLOW_ORIGIN,
        ] {
            if let Some(value) = response.headers().get(&name) {
                if let Ok(value) = value.to_str() {
                    headers.push((name.as_str().to_string(), value.to_string()));
                }
            }
        }
        let body = if head {
            Vec::new()
        } else {
            response
                .bytes()
                .map_err(|_| REQUEST_FAILED.to_string())?
                .to_vec()
        };
        Ok(MaterialResponse {
            status,
            headers,
            body,
        })
    }

    pub fn import_folder(&self, path: PathBuf) -> Result<Vec<PathBuf>, String> {
        let path = validated_path(path)?;
        let value = self.session()?.request_long(
            Method::POST,
            "/imports/folder",
            Some(&json!({ "path": path })),
        )?;
        serde_json::from_value(value).map_err(|_| REQUEST_FAILED.to_string())
    }

    pub fn export(&self, path: PathBuf, include_private: bool) -> Result<Value, String> {
        let path = validated_path(path)?;
        let body = json!({ "path": path, "include_private": include_private });
        let session = self.session()?;
        session.request_long(Method::POST, "/exports", Some(&body))
    }

    pub fn create_backup(
        &self,
        path: PathBuf,
        include_private: bool,
        password: Option<String>,
    ) -> Result<Value, String> {
        let path = validated_path(path)?;
        let mut body = json!({ "path": path, "include_private": include_private });
        if let Some(password) = password {
            body["password"] = Value::String(password);
        }
        let session = self.session()?;
        session.request_long(Method::POST, "/backups/create", Some(&body))
    }

    pub fn restore_backup(
        &self,
        path: PathBuf,
        parent: PathBuf,
        password: Option<String>,
    ) -> Result<Value, String> {
        let path = validated_path(path)?;
        let parent = validated_path(parent)?;
        let mut body = json!({ "path": path, "parent": parent });
        if let Some(password) = password {
            body["password"] = Value::String(password);
        }
        let session = self.session()?;
        session.request_long(Method::POST, "/backups/restore", Some(&body))
    }

    /// Ask the local service to publish an encrypted copy of the active
    /// library under the chosen parent directory.
    pub fn encrypt_library(&self, parent: PathBuf) -> Result<Value, String> {
        let parent = validated_path(parent)?;
        let body = json!({ "parent": parent });
        let session = self.session()?;
        session.request_long(Method::POST, "/backups/encrypt-library", Some(&body))
    }

    pub fn search(&self, data: &Value) -> Result<Value, String> {
        let session = self.session()?;
        session.request(Method::POST, "/search", Some(data))
    }

    pub fn organization(&self, data: Option<&Value>) -> Result<Value, String> {
        let method = if data.is_some() {
            Method::POST
        } else {
            Method::GET
        };
        self.session()?.request(method, "/organization", data)
    }

    pub fn cloud_audit(
        &self,
        request_id: Option<&str>,
        offset: Option<u32>,
    ) -> Result<Value, String> {
        let path = match (request_id, offset) {
            (None, offset) => format!("/cloud-audit?offset={}", offset.unwrap_or(0)),
            (Some(id), None)
                if !id.is_empty()
                    && id.len() <= 80
                    && id.bytes().all(|byte| {
                        byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_')
                    }) =>
            {
                format!("/cloud-audit/{id}")
            }
            _ => return Err(VALIDATION_FAILED.to_string()),
        };
        self.session()?.request(Method::GET, &path, None)
    }

    pub fn rebuild_search(&self) -> Result<Value, String> {
        let session = self.session()?;
        session.request(Method::POST, "/search/rebuild", None)
    }

    pub fn relationship(&self, action: &str, data: &Value) -> Result<Value, String> {
        let (method, path, body) = relationship_target(action, Some(data))?;
        let session = self.session()?;
        session.request(method, &path, Some(body))
    }

    pub fn timeline(&self, data: &Value) -> Result<Value, String> {
        let (method, path) = timeline_target();
        let session = self.session()?;
        session.request(method, path, Some(data))
    }

    pub fn summary(&self, action: &str, data: &Value) -> Result<Value, String> {
        let path = summary_path(action)?;
        let session = self.session()?;
        session.request(Method::POST, path, Some(data))
    }

    pub fn model_settings(&self, action: &str, data: Option<&Value>) -> Result<Value, String> {
        let (method, route) = match (action, data.is_some()) {
            ("list", false) => (Method::GET, "/model-settings"),
            ("save", true) => (Method::POST, "/model-settings/save"),
            ("delete", true) => (Method::POST, "/model-settings/delete"),
            ("assign", true) => (Method::POST, "/model-settings/assign"),
            ("test", true) => (Method::POST, "/model-settings/test"),
            _ => return Err(VALIDATION_FAILED.to_string()),
        };
        self.session()?.request_long(method, route, data)
    }

    pub fn backup_schedule(&self, action: &str, data: Option<&Value>) -> Result<Value, String> {
        let (method, route) = match (action, data.is_some()) {
            ("status", false) => (Method::GET, "/backup-schedule"),
            ("enable", true) => (Method::POST, "/backup-schedule/enable"),
            ("disable", false) => (Method::POST, "/backup-schedule/disable"),
            _ => return Err(VALIDATION_FAILED.to_string()),
        };
        self.session()?.request_long(method, route, data)
    }

    pub fn automatic_organization(
        &self,
        action: &str,
        data: Option<&Value>,
    ) -> Result<Value, String> {
        let (method, path, body) = match action {
            "list" => {
                let offset = data
                    .and_then(|value| value.get("offset"))
                    .and_then(Value::as_u64)
                    .unwrap_or(0);
                let module = data
                    .and_then(|value| value.get("module"))
                    .and_then(Value::as_str)
                    .unwrap_or("knowledge");
                if !matches!(module, "knowledge" | "journal") {
                    return Err(VALIDATION_FAILED.to_string());
                }
                (
                    Method::GET,
                    format!("/automatic-organization?offset={offset}&module={module}"),
                    None,
                )
            }
            "enable" if data.is_some() => (
                Method::POST,
                "/automatic-organization/enable".to_string(),
                data,
            ),
            "disable" => {
                let module = data
                    .and_then(|value| value.get("module"))
                    .and_then(Value::as_str)
                    .unwrap_or("knowledge");
                if !matches!(module, "knowledge" | "journal") {
                    return Err(VALIDATION_FAILED.to_string());
                }
                (
                    Method::POST,
                    format!("/automatic-organization/disable?module={module}"),
                    None,
                )
            }
            "result" if data.is_some() => (
                Method::POST,
                "/automatic-organization/result".to_string(),
                data,
            ),
            "reports" if data.is_some() => (
                Method::POST,
                "/automatic-organization/reports".to_string(),
                data,
            ),
            "report-insights-preview" if data.is_some() => (
                Method::POST,
                "/automatic-organization/report-insights/preview".to_string(),
                data,
            ),
            "report-insights-generate" if data.is_some() => (
                Method::POST,
                "/automatic-organization/report-insights/generate".to_string(),
                data,
            ),
            "extraction-preview" if data.is_some() => (
                Method::POST,
                "/automatic-organization/extraction/preview".to_string(),
                data,
            ),
            "extraction-generate" if data.is_some() => (
                Method::POST,
                "/automatic-organization/extraction/generate".to_string(),
                data,
            ),
            "duplicates-preview" if data.is_some() => (
                Method::POST,
                "/automatic-organization/duplicates/preview".to_string(),
                data,
            ),
            "duplicates-generate" if data.is_some() => (
                Method::POST,
                "/automatic-organization/duplicates/generate".to_string(),
                data,
            ),
            "report-schedule" if data.is_none() => {
                (Method::GET, "/report-schedule".to_string(), None)
            }
            "memory" => {
                let module = data
                    .and_then(|value| value.get("module"))
                    .and_then(Value::as_str)
                    .unwrap_or("knowledge");
                if !matches!(module, "knowledge" | "journal") {
                    return Err(VALIDATION_FAILED.to_string());
                }
                (
                    Method::GET,
                    format!("/automatic-organization/memory?module={module}"),
                    None,
                )
            }
            "memory-enable" if data.is_some() => (
                Method::POST,
                "/automatic-organization/memory/enable".to_string(),
                data,
            ),
            "memory-disable" => {
                let module = data
                    .and_then(|value| value.get("module"))
                    .and_then(Value::as_str)
                    .unwrap_or("knowledge");
                if !matches!(module, "knowledge" | "journal") {
                    return Err(VALIDATION_FAILED.to_string());
                }
                (
                    Method::POST,
                    format!("/automatic-organization/memory/disable?module={module}"),
                    None,
                )
            }
            _ => return Err(VALIDATION_FAILED.to_string()),
        };
        self.session()?.request(method, &path, body)
    }

    pub fn questions(&self, action: &str, data: &Value) -> Result<Value, String> {
        let path = questions_path(action)?;
        let session = self.session()?;
        session.request(Method::POST, path, Some(data))
    }

    pub fn memory_candidate(&self, action: &str, data: &Value) -> Result<Value, String> {
        let path = memory_candidate_path(action)?;
        let session = self.session()?;
        session.request(Method::POST, path, Some(data))
    }

    pub fn memory(
        &self,
        action: &str,
        id: Option<&str>,
        data: Option<&Value>,
    ) -> Result<Value, String> {
        let (method, path, body) = memory_target(action, id, data)?;
        let session = self.session()?;
        session.request(method, &path, body)
    }

    fn session(&self) -> Result<Session, String> {
        self.session
            .lock()
            .expect("sidecar session")
            .clone()
            .ok_or_else(|| BACKEND_UNAVAILABLE.to_string())
    }
}

impl Session {
    fn request(&self, method: Method, path: &str, body: Option<&Value>) -> Result<Value, String> {
        self.send(method, path, body, Some(REQUEST_TIMEOUT))
    }

    /// Backups and restores may legitimately run for a long time. Only the
    /// connection phase is bounded; ordinary requests keep their total timeout.
    fn request_long(
        &self,
        method: Method,
        path: &str,
        body: Option<&Value>,
    ) -> Result<Value, String> {
        self.send(method, path, body, None)
    }

    fn send(
        &self,
        method: Method,
        path: &str,
        body: Option<&Value>,
        timeout: Option<Duration>,
    ) -> Result<Value, String> {
        let mut request = self
            .client
            .request(method, format!("http://127.0.0.1:{}{}", self.port, path))
            .bearer_auth(&self.token);
        if let Some(timeout) = timeout {
            request = request.timeout(timeout);
        }
        if let Some(body) = body {
            let bytes = serde_json::to_vec(body).map_err(|_| REQUEST_FAILED.to_string())?;
            request = request
                .header(reqwest::header::CONTENT_TYPE, "application/json")
                .body(bytes);
        }

        let response = request.send().map_err(|_| REQUEST_FAILED.to_string())?;
        let status = response.status();
        let body: Value =
            serde_json::from_reader(response).map_err(|_| REQUEST_FAILED.to_string())?;
        if status.is_success() {
            Ok(body)
        } else {
            let code = stable_error_code(&body);
            if status == reqwest::StatusCode::UNPROCESSABLE_ENTITY && code == REQUEST_FAILED {
                return Err(VALIDATION_FAILED.to_string());
            }
            Err(code)
        }
    }
}

fn stable_error_code(body: &Value) -> String {
    body.get("detail")
        .and_then(Value::as_str)
        .filter(|detail| is_stable_error_code(detail))
        .map(str::to_owned)
        .unwrap_or_else(|| REQUEST_FAILED.to_string())
}

fn is_stable_error_code(detail: &str) -> bool {
    !detail.is_empty()
        && detail.len() <= 64
        && detail
            .chars()
            .all(|ch| ch.is_ascii_uppercase() || ch.is_ascii_digit() || ch == '_')
        && detail.starts_with(|ch: char| ch.is_ascii_uppercase())
}

fn entry_path(id: &str, suffix: &str) -> Result<String, String> {
    if !is_entry_id(id) {
        return Err(VALIDATION_FAILED.to_string());
    }
    Ok(format!("/entries/{id}{suffix}"))
}

fn attachment_path(id: &str, attachment_id: &str, suffix: &str) -> Result<String, String> {
    let is_original = attachment_id
        .strip_prefix("original-")
        .is_some_and(|value| {
            value.len() == 64 && value.bytes().all(|byte| byte.is_ascii_hexdigit())
        });
    if !is_entry_id(attachment_id) && !is_original {
        return Err(VALIDATION_FAILED.to_string());
    }
    entry_path(id, &format!("/attachments/{attachment_id}{suffix}"))
}

fn is_entry_id(id: &str) -> bool {
    let bytes = id.as_bytes();
    bytes.len() == 36
        && bytes.iter().enumerate().all(|(index, byte)| {
            if matches!(index, 8 | 13 | 18 | 23) {
                *byte == b'-'
            } else {
                byte.is_ascii_hexdigit()
            }
        })
}

fn memory_target<'a>(
    action: &str,
    id: Option<&str>,
    data: Option<&'a Value>,
) -> Result<(Method, String, Option<&'a Value>), String> {
    match action {
        "create" => {
            if id.is_some() {
                return Err(VALIDATION_FAILED.to_string());
            }
            Ok((
                Method::POST,
                "/memories".to_string(),
                Some(memory_body(data)?),
            ))
        }
        "update" => Ok((Method::PUT, memory_path(id, "")?, Some(memory_body(data)?))),
        "merge" => Ok((
            Method::POST,
            memory_path(id, "/merge")?,
            Some(memory_body(data)?),
        )),
        "history" => {
            if data.is_some() {
                return Err(VALIDATION_FAILED.to_string());
            }
            Ok((Method::GET, memory_path(id, "/history")?, None))
        }
        "evolution" => Ok((
            Method::POST,
            memory_path(id, "/evolution")?,
            Some(memory_body(data)?),
        )),
        "revision" => Ok((
            Method::POST,
            memory_path(id, "/revision")?,
            Some(memory_body(data)?),
        )),
        "restore_revision" => Ok((
            Method::POST,
            memory_path(id, "/restore-revision")?,
            Some(memory_body(data)?),
        )),
        "lock" => Ok((
            Method::POST,
            memory_path(id, "/lock")?,
            Some(memory_body(data)?),
        )),
        "forget" => Ok((
            Method::POST,
            memory_path(id, "/forget")?,
            Some(memory_body(data)?),
        )),
        _ => Err(VALIDATION_FAILED.to_string()),
    }
}

fn memory_path(id: Option<&str>, suffix: &str) -> Result<String, String> {
    let id = id.ok_or_else(|| VALIDATION_FAILED.to_string())?;
    if !is_entry_id(id) {
        return Err(VALIDATION_FAILED.to_string());
    }
    Ok(format!("/memories/{id}{suffix}"))
}

fn memory_body(data: Option<&Value>) -> Result<&Value, String> {
    data.filter(|value| value.is_object())
        .ok_or_else(|| VALIDATION_FAILED.to_string())
}

fn relationship_target<'a>(
    action: &str,
    data: Option<&'a Value>,
) -> Result<(Method, String, &'a Value), String> {
    let data = data
        .filter(|value| value.is_object())
        .ok_or_else(|| VALIDATION_FAILED.to_string())?;
    let path = match action {
        "entity-list" | "entity-create" | "entity-update" | "entity-archive" | "entity-restore"
        | "list" | "create" | "update" | "remove" | "suggest" | "decide" => {
            format!("/relationships/{action}")
        }
        _ => return Err(VALIDATION_FAILED.to_string()),
    };
    Ok((Method::POST, path, data))
}

/// The timeline has exactly one fixed route and never accepts a path fragment.
fn timeline_target() -> (Method, &'static str) {
    (Method::POST, "/timeline")
}

/// Summary actions map onto fixed routes so IPC can never reach another path.
fn summary_path(action: &str) -> Result<&'static str, String> {
    match action {
        "status" => Ok("/summary/status"),
        "budget" => Ok("/summary/budget"),
        "preview" => Ok("/summary/preview"),
        "generate" => Ok("/summary/generate"),
        "cancel" => Ok("/summary/cancel"),
        _ => Err(VALIDATION_FAILED.to_string()),
    }
}

/// Question actions also map onto fixed routes; no action can reach another path.
fn questions_path(action: &str) -> Result<&'static str, String> {
    match action {
        "preview" => Ok("/questions/preview"),
        "generate" => Ok("/questions/generate"),
        "cancel" => Ok("/questions/cancel"),
        "chat" => Ok("/questions/chat"),
        "save-note" => Ok("/questions/save-note"),
        _ => Err(VALIDATION_FAILED.to_string()),
    }
}

/// Memory-candidate actions never accept a caller-supplied path fragment.
fn memory_candidate_path(action: &str) -> Result<&'static str, String> {
    match action {
        "preview" => Ok("/memory-candidates/preview"),
        "generate" => Ok("/memory-candidates/generate"),
        "cancel" => Ok("/memory-candidates/cancel"),
        "queue" => Ok("/memory-candidates/queue"),
        "reviews" => Ok("/memory-candidates/reviews"),
        "compare" => Ok("/memory-candidates/compare"),
        "dismiss" => Ok("/memory-candidates/dismiss"),
        _ => Err(VALIDATION_FAILED.to_string()),
    }
}

fn validated_path(path: PathBuf) -> Result<String, String> {
    let path = path
        .into_os_string()
        .into_string()
        .map_err(|_| FILE_PATH_INVALID.to_string())?;
    if !Path::new(&path).is_absolute() {
        return Err(FILE_PATH_INVALID.to_string());
    }
    Ok(path)
}

struct JobHandle(windows_sys::Win32::Foundation::HANDLE);

unsafe impl Send for JobHandle {}

impl Drop for JobHandle {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe {
                windows_sys::Win32::Foundation::CloseHandle(self.0);
            }
        }
    }
}

fn assign_kill_on_close_job(child: &Child) -> Option<JobHandle> {
    use std::mem::size_of;
    use std::ptr::null;
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    unsafe {
        let job = CreateJobObjectW(null(), null());
        if job.is_null() {
            return None;
        }
        let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const _,
            size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        if ok == 0 || AssignProcessToJobObject(job, child.as_raw_handle() as _) == 0 {
            CloseHandle(job);
            return None;
        }
        Some(JobHandle(job))
    }
}

struct ChildProcess(Child, #[allow(dead_code)] Option<JobHandle>);

impl Drop for ChildProcess {
    fn drop(&mut self) {
        if let Some(mut input) = self.0.stdin.take() {
            let _ = input.write_all(b"stop\n");
        }

        let deadline = Instant::now() + SHUTDOWN_TIMEOUT;
        while Instant::now() < deadline {
            match self.0.try_wait() {
                Ok(Some(_)) => return,
                Ok(None) => thread::sleep(POLL_INTERVAL),
                Err(_) => break,
            }
        }
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[derive(Deserialize)]
struct ReadyMessage {
    event: String,
    protocol: u16,
    port: u16,
}

fn supervise(
    executable: PathBuf,
    data_dir: PathBuf,
    usage_dir: PathBuf,
    status: &Mutex<BackendStatus>,
    session: &Mutex<Option<Session>>,
    shutdown: &mpsc::Receiver<()>,
) -> Result<(), ()> {
    let mut secret = [0u8; 32];
    getrandom::fill(&mut secret).map_err(|_| ())?;
    let mut token = String::with_capacity(64);
    for byte in secret {
        write!(token, "{byte:02x}").map_err(|_| ())?;
    }

    let process = Command::new(executable)
        .arg("--data-dir")
        .arg(data_dir)
        .arg("--summary-usage-dir")
        .arg(usage_dir)
        .creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| ())?;
    let job = assign_kill_on_close_job(&process);
    let mut process = ChildProcess(process, job);
    let stdout = process.0.stdout.take().ok_or(())?;
    let (ready_tx, ready_rx) = mpsc::channel();
    thread::spawn(move || {
        let _ = ready_tx.send(read_ready(stdout));
    });
    let stdin = process.0.stdin.as_mut().ok_or(())?;
    writeln!(stdin, "{token}").map_err(|_| ())?;

    let deadline = Instant::now() + STARTUP_TIMEOUT;
    let port = loop {
        match ready_rx.recv_timeout(POLL_INTERVAL) {
            Ok(Ok(port)) => break port,
            Err(mpsc::RecvTimeoutError::Timeout) if Instant::now() < deadline => {}
            _ => return Err(()),
        }
        if !matches!(shutdown.try_recv(), Err(mpsc::TryRecvError::Empty)) {
            return Ok(());
        }
    };

    let client = reqwest::blocking::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(None::<Duration>)
        .connect_timeout(CONNECT_TIMEOUT)
        .build()
        .map_err(|_| ())?;
    verify_health(&client, port, &token)?;
    *session.lock().expect("sidecar session") = Some(Session {
        port,
        token,
        client,
    });
    *status.lock().expect("sidecar status") = BackendStatus::Ready;

    while matches!(
        shutdown.recv_timeout(POLL_INTERVAL),
        Err(mpsc::RecvTimeoutError::Timeout)
    ) {
        if process.0.try_wait().map_err(|_| ())?.is_some() {
            break;
        }
    }
    Ok(())
}

fn read_ready(stdout: impl Read) -> Result<u16, ()> {
    let mut line = String::new();
    BufReader::new(stdout.take(512))
        .read_line(&mut line)
        .map_err(|_| ())?;
    if !line.ends_with('\n') {
        return Err(());
    }
    let message: ReadyMessage = serde_json::from_str(&line).map_err(|_| ())?;
    if message.event == "ready" && message.protocol == 1 && message.port != 0 {
        Ok(message.port)
    } else {
        Err(())
    }
}

#[derive(Deserialize)]
struct HealthMessage {
    status: String,
}

fn verify_health(client: &reqwest::blocking::Client, port: u16, token: &str) -> Result<(), ()> {
    let response = client
        .get(format!("http://127.0.0.1:{port}/health"))
        .bearer_auth(token)
        .timeout(HEALTH_TIMEOUT)
        .send()
        .map_err(|_| ())?;
    if !response.status().is_success() {
        return Err(());
    }
    let health: HealthMessage = serde_json::from_reader(response.take(512)).map_err(|_| ())?;
    if health.status == "ready" {
        Ok(())
    } else {
        Err(())
    }
}

#[cfg(test)]
mod tests {
    use super::{
        is_entry_id, is_stable_error_code, memory_candidate_path, memory_target, questions_path,
        read_ready, relationship_target, summary_path, timeline_target, VALIDATION_FAILED,
    };

    const MEMORY_ID: &str = "123e4567-e89b-12d3-a456-426614174000";

    #[test]
    fn validates_the_sidecar_ready_record() {
        let ready = b"{\"event\":\"ready\",\"protocol\":1,\"port\":49152}\n";
        assert_eq!(read_ready(ready.as_slice()), Ok(49152));

        for invalid in [
            "{\"event\":\"ready\",\"protocol\":1,\"port\":49152}",
            "{\"event\":\"ready\",\"protocol\":2,\"port\":49152}\n",
            "{\"event\":\"ready\",\"protocol\":1,\"port\":0}\n",
            "{\"event\":\"stopped\",\"protocol\":1,\"port\":49152}\n",
        ] {
            assert_eq!(read_ready(invalid.as_bytes()), Err(()));
        }
    }

    #[test]
    fn accepts_only_uuid_shaped_entry_ids() {
        assert!(is_entry_id("123e4567-e89b-12d3-a456-426614174000"));
        assert!(is_entry_id("123E4567-E89B-12D3-A456-426614174000"));
        assert!(!is_entry_id("123e4567-e89b-12d3-a456-42661417400"));
        assert!(!is_entry_id("../123e4567-e89b-12d3-a456-426614174000"));
        assert!(!is_entry_id("123e4567-e89b-12d3-a456-42661417400g"));
        assert!(!is_entry_id("123e4567-e89b-12d3-a456/426614174000"));
    }

    #[test]
    fn exposes_only_uppercase_error_codes() {
        assert!(is_stable_error_code("VERSION_CONFLICT"));
        assert!(is_stable_error_code("PRIVATE_CONFIRMATION_REQUIRED"));
        assert!(!is_stable_error_code("version_conflict"));
        assert!(!is_stable_error_code("C:\\secret\\path"));
        assert!(!is_stable_error_code("token leaked"));
    }

    #[test]
    fn maps_memory_actions_to_fixed_paths_and_methods() {
        let data = serde_json::json!({});

        let (method, path, body) = memory_target("create", None, Some(&data)).unwrap();
        assert_eq!(method.as_str(), "POST");
        assert_eq!(path, "/memories");
        assert_eq!(body, Some(&data));

        for (action, suffix) in [
            ("update", ""),
            ("merge", "/merge"),
            ("revision", "/revision"),
            ("evolution", "/evolution"),
            ("restore_revision", "/restore-revision"),
            ("lock", "/lock"),
            ("forget", "/forget"),
        ] {
            let (method, path, body) = memory_target(action, Some(MEMORY_ID), Some(&data)).unwrap();
            assert_eq!(
                method.as_str(),
                if action == "update" { "PUT" } else { "POST" }
            );
            assert_eq!(path, format!("/memories/{MEMORY_ID}{suffix}"));
            assert_eq!(body, Some(&data));
        }

        let (method, path, body) = memory_target("history", Some(MEMORY_ID), None).unwrap();
        assert_eq!(method.as_str(), "GET");
        assert_eq!(path, format!("/memories/{MEMORY_ID}/history"));
        assert!(body.is_none());
    }

    #[test]
    fn rejects_unexpected_memory_arguments() {
        let data = serde_json::json!({});
        let validation_error = Some(VALIDATION_FAILED.to_string());

        for (action, id, body) in [
            ("create", Some(MEMORY_ID), Some(&data)),
            ("update", None, Some(&data)),
            ("update", Some(MEMORY_ID), None),
            ("merge", Some(MEMORY_ID), None),
            ("history", Some(MEMORY_ID), Some(&data)),
            ("revision", Some(MEMORY_ID), None),
            ("restore_revision", Some(MEMORY_ID), None),
            ("lock", Some(MEMORY_ID), None),
            ("forget", Some(MEMORY_ID), None),
            ("unknown", None, None),
            ("../memories", None, None),
        ] {
            assert_eq!(memory_target(action, id, body).err(), validation_error);
        }

        assert_eq!(
            memory_target("update", Some("../memory"), Some(&data)).err(),
            validation_error
        );
        assert_eq!(
            memory_target("create", None, Some(&serde_json::json!([]))).err(),
            validation_error
        );
    }

    #[test]
    fn maps_relationship_actions_to_fixed_paths_and_methods() {
        let data = serde_json::json!({ "id": MEMORY_ID });

        for action in [
            "entity-list",
            "entity-create",
            "entity-update",
            "entity-archive",
            "entity-restore",
            "suggest",
            "decide",
            "list",
            "create",
            "update",
            "remove",
        ] {
            let (method, path, body) = relationship_target(action, Some(&data)).unwrap();
            assert_eq!(method.as_str(), "POST");
            assert_eq!(path, format!("/relationships/{action}"));
            assert_eq!(body, &data);
        }
    }

    #[test]
    fn rejects_unexpected_relationship_arguments() {
        let data = serde_json::json!({});
        let validation_error = Some(VALIDATION_FAILED.to_string());

        for action in [
            "unknown",
            "../entities",
            "entity-list/../remove",
            "entity-list/",
            "entity-list?x=1",
            "ENTITY-LIST",
            "",
        ] {
            assert_eq!(
                relationship_target(action, Some(&data)).err(),
                validation_error
            );
        }

        for value in [
            serde_json::json!([]),
            serde_json::json!("id"),
            serde_json::json!(null),
        ] {
            assert_eq!(
                relationship_target("create", Some(&value)).err(),
                validation_error
            );
        }
        assert_eq!(relationship_target("create", None).err(), validation_error);
    }

    #[test]
    fn maps_timeline_to_the_fixed_post_route() {
        let (method, path) = timeline_target();
        assert_eq!(method.as_str(), "POST");
        assert_eq!(path, "/timeline");
    }

    #[test]
    fn maps_memory_candidate_actions_to_fixed_routes() {
        for (action, path) in [
            ("preview", "/memory-candidates/preview"),
            ("generate", "/memory-candidates/generate"),
            ("queue", "/memory-candidates/queue"),
            ("reviews", "/memory-candidates/reviews"),
            ("compare", "/memory-candidates/compare"),
            ("dismiss", "/memory-candidates/dismiss"),
        ] {
            assert_eq!(memory_candidate_path(action).unwrap(), path);
        }
        for action in [
            "unknown",
            "../entries",
            "preview?x=1",
            "",
            "PREVIEW",
            "preview/../generate",
        ] {
            assert_eq!(
                memory_candidate_path(action).unwrap_err(),
                VALIDATION_FAILED
            );
        }
    }

    #[test]
    fn maps_summary_actions_to_fixed_routes() {
        for (action, path) in [
            ("status", "/summary/status"),
            ("budget", "/summary/budget"),
            ("preview", "/summary/preview"),
            ("generate", "/summary/generate"),
        ] {
            assert_eq!(summary_path(action).unwrap(), path);
        }
        for action in ["unknown", "../entries", "status?x=1", "", "STATUS"] {
            assert_eq!(summary_path(action).unwrap_err(), VALIDATION_FAILED);
        }
    }

    #[test]
    fn maps_question_actions_to_fixed_routes() {
        for (action, path) in [
            ("preview", "/questions/preview"),
            ("generate", "/questions/generate"),
            ("cancel", "/questions/cancel"),
            ("chat", "/questions/chat"),
            ("save-note", "/questions/save-note"),
        ] {
            assert_eq!(questions_path(action).unwrap(), path);
        }
        for action in [
            "unknown",
            "../entries",
            "preview?x=1",
            "",
            "PREVIEW",
            "chat/../preview",
            "save_note",
        ] {
            assert_eq!(questions_path(action).unwrap_err(), VALIDATION_FAILED);
        }
    }
}
