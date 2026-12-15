#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod draft_crypto;
mod library;
mod sidecar;

use library::{resolve_library_root, Library};
use serde::Serialize;
use serde_json::{json, Value};
use sidecar::BackendStatus;
use std::{
    path::PathBuf,
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
};
use tauri::ipc::Channel;
use tauri::menu::{MenuBuilder, MenuItemBuilder};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, State, WindowEvent};
use tauri_plugin_dialog::DialogExt;

struct AppLifecycle {
    quitting: AtomicBool,
}

impl Default for AppLifecycle {
    fn default() -> Self {
        Self {
            quitting: AtomicBool::new(false),
        }
    }
}

impl AppLifecycle {
    fn is_quitting(&self) -> bool {
        self.quitting.load(Ordering::SeqCst)
    }

    fn begin_quit(&self) {
        self.quitting.store(true, Ordering::SeqCst);
    }
}

fn show_main_window(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

fn quit_application(app: &AppHandle) {
    if let Some(lifecycle) = app.try_state::<AppLifecycle>() {
        lifecycle.begin_quit();
    }
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.hide();
    }
    if let Some(library) = app.try_state::<Library>() {
        library.stop();
    }
    app.exit(0);
}

#[tauri::command]
fn backend_status(library: State<'_, Library>) -> BackendStatus {
    library.status()
}

#[tauri::command(rename_all = "snake_case")]
fn window_control(app: AppHandle, action: String) -> Result<bool, String> {
    let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
    match action.as_str() {
        "minimize" => window.minimize().map_err(|_| "REQUEST_FAILED")?,
        "toggle_maximize" => {
            if window.is_maximized().map_err(|_| "REQUEST_FAILED")? {
                window.unmaximize().map_err(|_| "REQUEST_FAILED")?;
            } else {
                window.maximize().map_err(|_| "REQUEST_FAILED")?;
            }
        }
        "close" => window.hide().map_err(|_| "REQUEST_FAILED")?,
        "remove_decorations" => window.set_decorations(false).map_err(|_| "REQUEST_FAILED")?,
        "state" => {}
        _ => return Err("VALIDATION_FAILED".to_string()),
    }
    window.is_maximized().map_err(|_| "REQUEST_FAILED".to_string())
}

#[tauri::command(rename_all = "snake_case")]
fn workspace_library_path(library: State<'_, Library>) -> Option<String> {
    library.current_path()
}

#[tauri::command(rename_all = "snake_case")]
fn workspace_is_encrypted(library: State<'_, Library>) -> Option<bool> {
    library.is_encrypted()
}

async fn run_blocking<T, F>(task: F) -> Result<T, String>
where
    T: Send + 'static,
    F: FnOnce() -> Result<T, String> + Send + 'static,
{
    match tauri::async_runtime::spawn_blocking(task).await {
        Ok(result) => result,
        Err(_) => Err("REQUEST_FAILED".to_string()),
    }
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_entries(app: AppHandle, deleted: bool) -> Result<Vec<Value>, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.list_entries(deleted))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_entry(app: AppHandle, id: String) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.entry(&id))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_create(app: AppHandle, data: Value) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.create_entry(&data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_update(app: AppHandle, id: String, data: Value) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.update_entry(&id, &data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_entry_history(
    app: AppHandle,
    id: String,
    version: Option<i64>,
    expected_version: Option<i64>,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.entry_history(&id, version, expected_version))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_attachments(
    app: AppHandle,
    id: String,
    action: String,
    attachment_id: Option<String>,
    name: Option<String>,
) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let library = app.state::<Library>();
        match (action.as_str(), attachment_id, name) {
            ("list", None, None) => library
                .with_sidecar(|sidecar| sidecar.list_attachments(&id))
                .map(Some),
            ("remove", Some(attachment_id), None) => library
                .with_sidecar(|sidecar| sidecar.remove_attachment(&id, &attachment_id))
                .map(Some),
            ("add", None, None) => {
                let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
                let Some(files) = app
                    .dialog()
                    .file()
                    .set_parent(&window)
                    .set_title("添加附件")
                    .blocking_pick_files()
                else {
                    return Ok(None);
                };
                let files = files
                    .into_iter()
                    .map(|file| file.into_path().map_err(|_| "FILE_PATH_INVALID"))
                    .collect::<Result<Vec<_>, _>>()?;
                if files.is_empty() {
                    return Ok(None);
                }
                library
                    .with_sidecar(|sidecar| sidecar.add_attachments(&id, files))
                    .map(Some)
            }
            ("save", Some(attachment_id), Some(name)) => {
                let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
                let name = std::path::Path::new(&name)
                    .file_name()
                    .and_then(|value| value.to_str())
                    .unwrap_or("附件");
                let Some(target) = app
                    .dialog()
                    .file()
                    .set_parent(&window)
                    .set_title("另存附件")
                    .set_file_name(name)
                    .blocking_save_file()
                else {
                    return Ok(None);
                };
                let path = target.into_path().map_err(|_| "FILE_PATH_INVALID")?;
                library
                    .with_sidecar(|sidecar| sidecar.save_attachment(&id, &attachment_id, path))
                    .map(Some)
            }
            _ => Err("VALIDATION_FAILED".to_string()),
        }
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_trash(
    app: AppHandle,
    id: String,
    expected_version: i64,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.trash_entry(&id, expected_version))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_restore(
    app: AppHandle,
    id: String,
    expected_version: i64,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.restore_entry(&id, expected_version))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_bulk_entries(
    app: AppHandle,
    action: String,
    ids: Vec<String>,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.bulk_entries(&action, &ids))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_memory(
    app: AppHandle,
    action: String,
    id: Option<String>,
    data: Option<Value>,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.memory(&action, id.as_deref(), data.as_ref()))
    })
    .await
}

#[derive(Default)]
struct ImportRetry(Mutex<Option<(String, Vec<PathBuf>)>>);

#[derive(Clone, Serialize)]
struct ImportProgress {
    completed: usize,
    total: usize,
    result: Option<Value>,
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_import(
    app: AppHandle,
    mode: Option<String>,
    progress: Channel<ImportProgress>,
) -> Result<Option<Vec<Value>>, String> {
    run_blocking(move || {
        let library = app.state::<Library>();
        let location = library.current_path().ok_or("REQUEST_FAILED")?;
        let retry = app.state::<ImportRetry>();
        let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
        let paths = match mode.as_deref().unwrap_or("files") {
            "files" => {
                let Some(files) = app.dialog().file().set_parent(&window).set_title("导入资料")
                    .add_filter("常见资料", &[
                        "md", "markdown", "txt", "pdf", "docx", "xlsx", "png", "jpg", "jpeg", "gif", "webp",
                        "bmp", "heic", "tiff", "tif", "wav", "mp3", "m4a", "flac", "ogg", "aac", "opus",
                        "mp4", "mov", "mkv", "webm", "avi", "m4v",
                    ])
                    .blocking_pick_files() else { return Ok(None) };
                files.into_iter().map(|file| file.into_path().map_err(|_| "FILE_PATH_INVALID"))
                    .collect::<Result<Vec<_>, _>>()?
            }
            "folder" => {
                let Some(folder) = app.dialog().file().set_parent(&window).set_title("导入文件夹").blocking_pick_folder()
                    else { return Ok(None) };
                let path = folder.into_path().map_err(|_| "FILE_PATH_INVALID")?;
                library.with_sidecar(|sidecar| sidecar.import_folder(path))?
            }
            "retry" => {
                let state = retry.0.lock().map_err(|_| "REQUEST_FAILED")?;
                state.as_ref().filter(|(path, _)| *path == location)
                    .map(|(_, paths)| paths.clone()).unwrap_or_default()
            }
            _ => return Err("VALIDATION_FAILED".to_string()),
        };
        if library.current_path().as_ref() != Some(&location) {
            return Err("REQUEST_FAILED".to_string());
        }
        let total = paths.len();
        let _ = progress.send(ImportProgress { completed: 0, total, result: None });
        let mut failed = Vec::new();
        let results = library.with_sidecar(|sidecar| {
            let mut results = Vec::with_capacity(total);
            for (index, file) in paths.into_iter().enumerate() {
                let result = sidecar.import(vec![file.clone()]).ok().and_then(|mut values| values.pop())
                    .unwrap_or_else(|| json!({
                        "name": file.file_name().and_then(|name| name.to_str()).unwrap_or("资料"),
                        "status": "failed", "id": null, "version": null, "detail": "request_failed",
                    }));
                if result.get("status").and_then(Value::as_str) == Some("failed") {
                    failed.push(file);
                }
                let _ = progress.send(ImportProgress { completed: index + 1, total, result: Some(result.clone()) });
                results.push(result);
            }
            Ok(results)
        })?;

        *retry.0.lock().map_err(|_| "REQUEST_FAILED")? = Some((location, failed));
        Ok(Some(results))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_extension(
    app: AppHandle,
    action: String,
    data: Option<Value>,
) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let library = app.state::<Library>();
        let location = library.current_path().ok_or("REQUEST_FAILED")?;
        let mut body = data.unwrap_or_else(|| json!({}));
        if !body.is_object() {
            return Err("VALIDATION_FAILED".into());
        }
        if action == "chat_import" || action == "offsite" {
            let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
            let dialog = app.dialog().file().set_parent(&window);
            let (field, selection) = if action == "chat_import" {
                let ext = match body["format"].as_str() {
                    Some("chatgpt") => "json",
                    Some("wechat") => "csv",
                    Some("qq") => "txt",
                    _ => return Err("VALIDATION_FAILED".into()),
                };
                (
                    "path",
                    dialog
                        .set_title("导入聊天记录")
                        .add_filter("导出文件", &[ext])
                        .blocking_pick_file(),
                )
            } else {
                (
                    "parent",
                    dialog
                        .set_title("选择移动硬盘、NAS 或云盘同步目录")
                        .blocking_pick_folder(),
                )
            };
            let Some(file) = selection else {
                return Ok(None);
            };
            let path = file.into_path().map_err(|_| "FILE_PATH_INVALID")?;
            if !path.is_absolute() {
                return Err("FILE_PATH_INVALID".into());
            }
            body[field] = json!(path);
        }
        library
            .with_sidecar_at(Some(&location), |sidecar| sidecar.extension(&action, &body))
            .map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_folder_watch(app: AppHandle, action: String) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let library = app.state::<Library>();
        let location = library.current_path().ok_or("REQUEST_FAILED")?;
        let path = if action == "start" {
            let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
            let Some(folder) = app
                .dialog()
                .file()
                .set_parent(&window)
                .set_title("选择本次监控的文件夹")
                .blocking_pick_folder()
            else {
                return Ok(None);
            };
            Some(folder.into_path().map_err(|_| "FILE_PATH_INVALID")?)
        } else {
            None
        };
        library
            .with_sidecar_at(Some(&location), |sidecar| {
                sidecar.folder_watch(&action, path)
            })
            .map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_knowledge_source(
    app: AppHandle,
    action: String,
    source_id: Option<String>,
    data: Option<Value>,
) -> Result<Value, String> {
    run_blocking(move || {
        let library = app.state::<Library>();
        let location = library.current_path().ok_or("REQUEST_FAILED")?;
        let mut data = data.unwrap_or_else(|| json!({}));
        if action == "start" {
            if !data.is_object() {
                return Err("VALIDATION_FAILED".to_string());
            }
            let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
            let Some(folder) = app
                .dialog()
                .file()
                .set_parent(&window)
                .set_title("选择要关联的资料目录")
                .blocking_pick_folder()
            else {
                return Err("CANCELLED".to_string());
            };
            let path = folder.into_path().map_err(|_| "FILE_PATH_INVALID")?;
            if !path.is_absolute() {
                return Err("FILE_PATH_INVALID".to_string());
            }
            data["path"] = json!(path);
        }
        library
            .with_sidecar_at(Some(&location), |sidecar| {
                sidecar.knowledge(&action, source_id.as_deref(), Some(&data))
            })
    })
    .await
}

#[tauri::command]
async fn workspace_import_web(app: AppHandle, url: String) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.import_web(url))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_search(app: AppHandle, data: Value) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.search(&data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_organization(app: AppHandle, data: Option<Value>) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.organization(data.as_ref()))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_cloud_audit(
    app: AppHandle,
    request_id: Option<String>,
    offset: Option<u32>,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.cloud_audit(request_id.as_deref(), offset))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_relationship(
    app: AppHandle,
    action: String,
    data: Value,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.relationship(&action, &data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_timeline(app: AppHandle, data: Value) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.timeline(&data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_summary(app: AppHandle, action: String, data: Value) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.summary(&action, &data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_model_settings(
    app: AppHandle,
    action: String,
    data: Option<Value>,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.model_settings(&action, data.as_ref()))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_backup_schedule(
    app: AppHandle,
    action: String,
    include_private: Option<bool>,
) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let library = app.state::<Library>();
        if action != "enable" {
            return library
                .with_sidecar(|sidecar| sidecar.backup_schedule(&action, None))
                .map(Some);
        }
        let location = library.current_path().ok_or("REQUEST_FAILED")?;
        let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
        let Some(folder) = app
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("选择自动备份文件夹")
            .blocking_pick_folder()
        else {
            return Ok(None);
        };
        let parent = folder.into_path().map_err(|_| "BACKUP_PATH_INVALID")?;
        let data = json!({"parent": parent, "include_private": include_private.unwrap_or(false)});
        library
            .with_sidecar_at(Some(&location), |sidecar| {
                sidecar.backup_schedule("enable", Some(&data))
            })
            .map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_auto_organization(
    app: AppHandle,
    action: String,
    data: Option<Value>,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.automatic_organization(&action, data.as_ref()))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_questions(app: AppHandle, action: String, data: Value) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.questions(&action, &data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_memory_candidate(
    app: AppHandle,
    action: String,
    data: Value,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.memory_candidate(&action, &data))
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_rebuild_search(app: AppHandle) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.rebuild_search())
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_export(app: AppHandle, include_private: bool) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
        let file = app
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("导出知迹数据")
            .set_file_name("知迹导出.zip")
            .add_filter("ZIP 压缩包", &["zip"])
            .blocking_save_file();
        let Some(file) = file else {
            return Ok(None);
        };
        let path = file.into_path().map_err(|_| "FILE_PATH_INVALID")?;
        app.state::<Library>()
            .with_sidecar(|sidecar| sidecar.export(path, include_private))
            .map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_backup(
    app: AppHandle,
    include_private: bool,
    password: Option<String>,
) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
        let dialog = if password.is_some() {
            app.dialog()
                .file()
                .set_parent(&window)
                .set_title("创建加密备份")
                .set_file_name("知迹备份.zjb")
                .add_filter("知迹加密备份", &["zjb"])
        } else {
            app.dialog()
                .file()
                .set_parent(&window)
                .set_title("备份知迹数据")
                .set_file_name("知迹备份.zip")
                .add_filter("ZIP 压缩包", &["zip"])
        };
        let Some(file) = dialog.blocking_save_file() else {
            return Ok(None);
        };
        let path = file.into_path().map_err(|_| "FILE_PATH_INVALID")?;
        app.state::<Library>()
            .backup(path, include_private, password)
            .map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_restore_backup(
    app: AppHandle,
    password: Option<String>,
) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
        let dialog = if password.is_some() {
            app.dialog()
                .file()
                .set_parent(&window)
                .set_title("选择知迹加密备份")
                .add_filter("知迹加密备份", &["zjb"])
        } else {
            app.dialog()
                .file()
                .set_parent(&window)
                .set_title("选择知迹备份")
                .add_filter("ZIP 压缩包", &["zip"])
        };
        let Some(file) = dialog.blocking_pick_file() else {
            return Ok(None);
        };
        let path = file.into_path().map_err(|_| "FILE_PATH_INVALID")?;

        let parent = app
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("选择恢复位置")
            .blocking_pick_folder();
        let Some(parent) = parent else {
            return Ok(None);
        };
        let parent = parent.into_path().map_err(|_| "FILE_PATH_INVALID")?;

        app.state::<Library>()
            .restore_backup(path, parent, password)
            .map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_encrypt_library(app: AppHandle) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
        let parent = app
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("选择加密资料库副本位置")
            .blocking_pick_folder();
        let Some(parent) = parent else {
            return Ok(None);
        };
        let parent = parent.into_path().map_err(|_| "FILE_PATH_INVALID")?;

        app.state::<Library>().encrypt_library(parent).map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_open_library(app: AppHandle, restored: bool) -> Result<Option<Value>, String> {
    run_blocking(move || {
        let library = app.state::<Library>();
        let path = if restored {
            let Some(path) = library.restored_library() else {
                return Ok(None);
            };
            path
        } else {
            let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
            let folder = app
                .dialog()
                .file()
                .set_parent(&window)
                .set_title("打开其他资料库")
                .blocking_pick_folder();
            let Some(folder) = folder else {
                return Ok(None);
            };
            folder.into_path().map_err(|_| "FILE_PATH_INVALID")?
        };

        library.open_library(path).map(Some)
    })
    .await
}

fn material_protocol_response(
    app: AppHandle,
    entry_id: &str,
    range: Option<&str>,
    head: bool,
) -> tauri::http::Response<Vec<u8>> {
    let content = app
        .state::<Library>()
        .with_sidecar(|sidecar| sidecar.material_content(entry_id, range, head));
    match content {
        Ok(content) => {
            let mut response = tauri::http::Response::builder().status(
                tauri::http::StatusCode::from_u16(content.status)
                    .unwrap_or(tauri::http::StatusCode::INTERNAL_SERVER_ERROR),
            );
            for (name, value) in content.headers {
                if let (Ok(name), Ok(value)) = (
                    tauri::http::HeaderName::from_bytes(name.as_bytes()),
                    tauri::http::HeaderValue::from_str(&value),
                ) {
                    response = response.header(name, value);
                }
            }
            response
                .body(content.body)
                .unwrap_or_else(|_| tauri::http::Response::new(Vec::new()))
        }
        Err(_) => tauri::http::Response::builder()
            .status(tauri::http::StatusCode::NOT_FOUND)
            .header(tauri::http::header::CONTENT_TYPE, "text/plain; charset=utf-8")
            .body(b"MATERIAL_UNAVAILABLE".to_vec())
            .unwrap_or_else(|_| tauri::http::Response::new(Vec::new())),
    }
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .register_asynchronous_uri_scheme_protocol("material", |context, request, responder| {
            let app = context.app_handle().clone();
            let path = request.uri().path().to_string();
            let range = request
                .headers()
                .get(tauri::http::header::RANGE)
                .and_then(|value| value.to_str().ok())
                .map(str::to_owned);
            let head = request.method() == tauri::http::Method::HEAD;
            std::thread::spawn(move || {
                let entry_id = path.strip_prefix("/content/").unwrap_or("");
                let response = if entry_id.is_empty() {
                    tauri::http::Response::builder()
                        .status(tauri::http::StatusCode::NOT_FOUND)
                        .body(Vec::new())
                        .unwrap_or_else(|_| tauri::http::Response::new(Vec::new()))
                } else {
                    material_protocol_response(app, entry_id, range.as_deref(), head)
                };
                responder.respond(response);
            });
        })
        .setup(|app| {
            let sidecar = app
                .path()
                .resource_dir()?
                .join("sidecar")
                .join("zhiji-local-api.exe");
            let data_dir = {
                #[cfg(debug_assertions)]
                {
                    match std::env::var_os("ZHIJI_TEST_DATA_DIR") {
                        Some(value) if !value.is_empty() => std::path::PathBuf::from(value),
                        _ => resolve_library_root(
                            &std::env::current_exe()?,
                            &app.path().app_local_data_dir()?,
                        )?,
                    }
                }
                #[cfg(not(debug_assertions))]
                {
                    resolve_library_root(
                        &std::env::current_exe()?,
                        &app.path().app_local_data_dir()?,
                    )?
                }
            };
            app.manage(AppLifecycle::default());
            app.manage(Library::start(sidecar, data_dir));
            app.manage(ImportRetry::default());

            let open_item = MenuItemBuilder::with_id("open", "打开知迹").build(app)?;
            let quit_item = MenuItemBuilder::with_id("quit", "彻底退出").build(app)?;
            let tray_menu = MenuBuilder::new(app)
                .items(&[&open_item, &quit_item])
                .build()?;

            let mut tray_builder = TrayIconBuilder::with_id("main-tray")
                .tooltip("知迹")
                .menu(&tray_menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "open" => show_main_window(app),
                    "quit" => quit_application(app),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    }
                    | TrayIconEvent::DoubleClick {
                        button: MouseButton::Left,
                        ..
                    } = event
                    {
                        show_main_window(tray.app_handle());
                    }
                });
            if let Some(icon) = app.default_window_icon().cloned() {
                tray_builder = tray_builder.icon(icon);
            }
            tray_builder.build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main" {
                    let quitting = window
                        .app_handle()
                        .try_state::<AppLifecycle>()
                        .map(|state| state.is_quitting())
                        .unwrap_or(false);
                    if !quitting {
                        api.prevent_close();
                        let _ = window.hide();
                    }
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            backend_status,
            window_control,
            draft_crypto::protect_draft,
            draft_crypto::unprotect_draft,
            workspace_library_path,
            workspace_is_encrypted,
            workspace_entries,
            workspace_entry,
            workspace_entry_history,
            workspace_attachments,
            workspace_create,
            workspace_update,
            workspace_trash,
            workspace_restore,
            workspace_bulk_entries,
            workspace_memory,
            workspace_import,
            workspace_extension,
            workspace_folder_watch,
            workspace_knowledge_source,
            workspace_import_web,
            workspace_export,
            workspace_backup,
            workspace_restore_backup,
            workspace_encrypt_library,
            workspace_open_library,
            workspace_search,
            workspace_organization,
            workspace_cloud_audit,
            workspace_relationship,
            workspace_timeline,
            workspace_summary,
            workspace_model_settings,
            workspace_backup_schedule,
            workspace_auto_organization,
            workspace_questions,
            workspace_memory_candidate,
            workspace_rebuild_search
        ])
        .build(tauri::generate_context!())
        .expect("unable to build the Zhiji desktop application");

    app.run(|app, event| match event {
        RunEvent::ExitRequested { api, .. } => {
            let quitting = app
                .try_state::<AppLifecycle>()
                .map(|state| state.is_quitting())
                .unwrap_or(false);
            if !quitting {
                api.prevent_exit();
            }
        }
        RunEvent::Exit => {
            if let Some(library) = app.try_state::<Library>() {
                library.stop();
            }
        }
        _ => {}
    });
}
