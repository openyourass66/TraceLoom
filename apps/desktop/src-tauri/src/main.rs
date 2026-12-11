#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod sidecar;

use sidecar::{BackendStatus, Sidecar};
use tauri::{Manager, RunEvent, State};

#[tauri::command]
fn backend_status(sidecar: State<'_, Sidecar>) -> BackendStatus {
    sidecar.status()
}

fn main() {
    let app = tauri::Builder::default()
        .setup(|app| {
            let sidecar = app
                .path()
                .resource_dir()?
                .join("sidecar")
                .join("zhiji-local-api.exe");
            let data_dir = app.path().app_local_data_dir()?;
            app.manage(Sidecar::start(sidecar, data_dir));
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![backend_status])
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
