#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod sidecar;

use serde_json::Value;
use sidecar::{BackendStatus, Sidecar};
use tauri::{AppHandle, Manager, RunEvent, State};
use tauri_plugin_dialog::DialogExt;

#[tauri::command]
fn backend_status(sidecar: State<'_, Sidecar>) -> BackendStatus {
    sidecar.status()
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
    run_blocking(move || app.state::<Sidecar>().list_entries(deleted)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_entry(app: AppHandle, id: String) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().entry(&id)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_create(app: AppHandle, data: Value) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().create_entry(&data)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_update(app: AppHandle, id: String, data: Value) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().update_entry(&id, &data)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_trash(
    app: AppHandle,
    id: String,
    expected_version: i64,
) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().trash_entry(&id, expected_version)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_restore(
    app: AppHandle,
    id: String,
    expected_version: i64,
) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().restore_entry(&id, expected_version)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_memory(
    app: AppHandle,
    action: String,
    id: Option<String>,
    data: Option<Value>,
) -> Result<Value, String> {
    run_blocking(move || {
        app.state::<Sidecar>()
            .memory(&action, id.as_deref(), data.as_ref())
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_import(app: AppHandle) -> Result<Option<Vec<Value>>, String> {
    run_blocking(move || {
        let window = app.get_webview_window("main").ok_or("REQUEST_FAILED")?;
        let files = app
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("导入 Markdown 资料")
            .add_filter("Markdown 资料", &["md", "markdown", "txt"])
            .blocking_pick_files();
        let Some(files) = files else {
            return Ok(None);
        };
        if files.is_empty() {
            return Ok(None);
        }

        let paths = files
            .into_iter()
            .map(|file| file.into_path().map_err(|_| "FILE_PATH_INVALID"))
            .collect::<Result<Vec<_>, _>>()?;
        app.state::<Sidecar>().import(paths).map(Some)
    })
    .await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_search(app: AppHandle, data: Value) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().search(&data)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_relationship(
    app: AppHandle,
    action: String,
    data: Value,
) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().relationship(&action, &data)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_timeline(app: AppHandle, data: Value) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().timeline(&data)).await
}

#[tauri::command(rename_all = "snake_case")]
async fn workspace_rebuild_search(app: AppHandle) -> Result<Value, String> {
    run_blocking(move || app.state::<Sidecar>().rebuild_search()).await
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
        app.state::<Sidecar>()
            .export(path, include_private)
            .map(Some)
    })
    .await
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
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
                        _ => app.path().app_local_data_dir()?,
                    }
                }
                #[cfg(not(debug_assertions))]
                {
                    app.path().app_local_data_dir()?
                }
            };
            app.manage(Sidecar::start(sidecar, data_dir));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            backend_status,
            workspace_entries,
            workspace_entry,
            workspace_create,
            workspace_update,
            workspace_trash,
            workspace_restore,
            workspace_memory,
            workspace_import,
            workspace_export,
            workspace_search,
            workspace_relationship,
            workspace_timeline,
            workspace_rebuild_search
        ])
        .build(tauri::generate_context!())
        .expect("unable to build the Zhiji desktop application");

    app.run(|app, event| {
        if let RunEvent::Exit = event {
            if let Some(sidecar) = app.try_state::<Sidecar>() {
                sidecar.stop();
            }
        }
    });
}
