use crate::Library;
use serde_json::{json, Value};
use std::{
    sync::Mutex,
    time::{Duration, Instant},
};
use tauri::{ipc::Channel, AppHandle, Manager, State};
use tauri_plugin_updater::{Update, UpdaterExt};
use tokio::sync::oneshot;

#[derive(Default)]
pub struct Pending {
    candidate: Mutex<Option<Update>>,
    cancel: Mutex<Option<oneshot::Sender<()>>>,
    verified: Mutex<Option<(Update, Vec<u8>)>>,
}

#[tauri::command]
pub async fn check_update(app: AppHandle, state: State<'_, Pending>) -> Result<Value, String> {
    let handle = app.clone();
    let updater = app
        .updater_builder()
        .on_before_exit(move || {
            handle.state::<Library>().stop();
            handle.cleanup_before_exit();
        })
        .timeout(Duration::from_secs(3600))
        .build()
        .map_err(|e| e.to_string())?;
    let current = app.package_info().version.to_string();
    let found = tokio::time::timeout(Duration::from_secs(25), updater.check())
        .await
        .map_err(|_| "检查更新超时")?
        .map_err(|e| e.to_string())?;
    let result = match &found {
        Some(u) => {
            if !u
                .download_url
                .as_str()
                .starts_with("https://github.com/openyourass66/TraceLoom/releases/download/")
            {
                return Err("更新地址无效".into());
            }
            json!({"current_version":current, "has_update":true, "latest_version":u.version, "notes":u.body})
        }
        None => json!({"current_version":current, "has_update":false}),
    };
    *state.candidate.lock().unwrap() = found;
    Ok(result)
}

#[tauri::command]
pub async fn download_update(
    version: String,
    progress: Channel<Value>,
    state: State<'_, Pending>,
) -> Result<(), String> {
    let update = state
        .candidate
        .lock()
        .unwrap()
        .clone()
        .filter(|u| u.version == version)
        .ok_or("请重新检查更新")?;
    let (tx, rx) = oneshot::channel();
    {
        let mut cancel = state.cancel.lock().unwrap();
        if cancel.is_some() {
            return Err("正在下载".into());
        }
        *cancel = Some(tx);
    }
    let mut received = 0;
    let mut last = Instant::now();
    let result = tokio::select! {
        _ = rx => Err("已取消".to_string()),
        res = update.download(|size,total| {
            received += size;
            if last.elapsed().as_millis() >= 150 || Some(received as u64) == total {
                let _ = progress.send(json!({"received":received, "total":total}));
                last = Instant::now();
            }
        }, || { let _ = progress.send(json!({"verifying":true})); }) => res.map_err(|e|e.to_string()),
    };
    state.cancel.lock().unwrap().take();
    let bytes = result?;
    *state.verified.lock().unwrap() = Some((update, bytes));
    Ok(())
}

#[tauri::command]
pub fn cancel_update(state: State<'_, Pending>) {
    if let Some(tx) = state.cancel.lock().unwrap().take() {
        let _ = tx.send(());
    }
}

#[tauri::command]
pub async fn install_update(state: State<'_, Pending>) -> Result<(), String> {
    let (update, bytes) = state.verified.lock().unwrap().take().ok_or("请重新下载")?;
    update.install(bytes).map_err(|e| e.to_string())
}
