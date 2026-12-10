//! Download delle viste native sotto la politica di Lumen (impostazione browser.downloads: allow | ask | block).
//!
//! WebView2 farebbe partire il download da solo, nella cartella Download di Windows e con la sua barra. Qui
//! l'evento DownloadStarting viene preso in carico: la barra di Edge non compare, il download resta in sospeso
//! (deferral) e l'interfaccia decide applicando la politica, chiedendo all'utente se serve. Senza decisione entro
//! 120 secondi il download viene annullato. I file consentiti vanno in DATA_DIR/downloads, come con Playwright.

use serde_json::json;
use std::cell::RefCell;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use tauri::{AppHandle, Emitter, Manager, Runtime, Webview};
use webview2_com::Microsoft::Web::WebView2::Win32::{
    ICoreWebView2Deferral, ICoreWebView2DownloadStartingEventArgs, ICoreWebView2_4, COREWEBVIEW2_DOWNLOAD_STATE_COMPLETED,
    COREWEBVIEW2_DOWNLOAD_STATE_INTERRUPTED,
};
use webview2_com::{DownloadStartingEventHandler, StateChangedEventHandler};
use windows::core::{Interface, HSTRING, PWSTR};

const TIMEOUT_SECS: u64 = 120;
static NEXT: AtomicU64 = AtomicU64::new(1);

thread_local! {
    // Oggetti COM: vivono sul thread dell'interfaccia, dove arrivano gli eventi di WebView2.
    static PENDING: RefCell<HashMap<String, (ICoreWebView2DownloadStartingEventArgs, ICoreWebView2Deferral, String)>> =
        RefCell::new(HashMap::new());
}

fn emit<R: Runtime>(app: &AppHandle<R>, payload: serde_json::Value) {
    let _ = app.emit_to("main", "lumen-browser", payload);
}

fn safe_name(raw: &str) -> String {
    let name: String = raw
        .chars()
        .map(|c| if "\\/:*?\"<>|".contains(c) || c.is_control() { '_' } else { c })
        .take(150)
        .collect();
    let name = name.trim().trim_matches('.').to_string();
    if name.is_empty() { "download".into() } else { name }
}

fn unique(dir: &Path, name: &str) -> PathBuf {
    let target = dir.join(name);
    if !target.exists() {
        return target;
    }
    let p = Path::new(name);
    let stem = p.file_stem().and_then(|s| s.to_str()).unwrap_or("download");
    let ext = p.extension().and_then(|s| s.to_str()).map(|e| format!(".{e}")).unwrap_or_default();
    (1..).map(|i| dir.join(format!("{stem} ({i}){ext}"))).find(|t| !t.exists()).unwrap()
}

/// Collega il gestore dei download a una vista appena creata (chiamato sul thread dell'interfaccia).
pub fn watch<R: Runtime>(app: &AppHandle<R>, view: &Webview<R>, tab: &str) {
    let app = app.clone();
    let tab = tab.to_string();
    let _ = view.with_webview(move |pw| unsafe {
        let Ok(core) = pw.controller().CoreWebView2() else { return };
        let Ok(c4) = core.cast::<ICoreWebView2_4>() else { return };
        let handler = DownloadStartingEventHandler::create(Box::new(move |_, args| {
            let Some(args) = args else { return Ok(()) };
            let op = args.DownloadOperation()?;
            let mut p = PWSTR::null();
            op.Uri(&mut p)?;
            let url = webview2_com::take_pwstr(p);
            let mut p = PWSTR::null();
            args.ResultFilePath(&mut p)?;
            let suggested = webview2_com::take_pwstr(p);
            let name = safe_name(Path::new(&suggested).file_name().and_then(|n| n.to_str()).unwrap_or("download"));
            let mut size = 0i64;
            let _ = op.TotalBytesToReceive(&mut size);
            args.SetHandled(true)?; // niente barra dei download di Edge
            let deferral = args.GetDeferral()?;
            let id = format!("ndl{}", NEXT.fetch_add(1, Ordering::Relaxed));
            PENDING.with(|m| m.borrow_mut().insert(id.clone(), (args.clone(), deferral, name.clone())));
            emit(&app, json!({"tab": tab, "kind": "download", "id": id, "state": "pending", "name": name,
                              "url": url, "size": if size > 0 { Some(size) } else { None }}));
            // Senza una decisione il download non resta appeso per sempre
            let (app2, id2) = (app.clone(), id.clone());
            tauri::async_runtime::spawn(async move {
                tokio::time::sleep(std::time::Duration::from_secs(TIMEOUT_SECS)).await;
                let app3 = app2.clone();
                let _ = app2.run_on_main_thread(move || {
                    let _ = decide_here(&app3, &id2, false, "timeout");
                });
            });
            Ok(())
        }));
        let mut token = 0i64;
        let _ = c4.add_DownloadStarting(&handler, &mut token);
    });
}

/// Applica la decisione (sul thread dell'interfaccia). Restituisce il nome del file o un errore.
fn decide_here<R: Runtime>(app: &AppHandle<R>, id: &str, allow: bool, reason: &str) -> Result<String, String> {
    let Some((args, deferral, name)) = PENDING.with(|m| m.borrow_mut().remove(id)) else {
        return Err("Download già gestito.".into());
    };
    let result = unsafe {
        if allow {
            let dir = app.state::<crate::backend::Paths>().data.join("downloads");
            let _ = std::fs::create_dir_all(&dir);
            // Percorso con sole barre rovesciate: WebView2 rifiuta percorsi misti (es. LUMEN_DATA con "/")
            let dir = PathBuf::from(dir.to_string_lossy().replace('/', "\\"));
            let target = unique(&dir, &name);
            let shown = target.file_name().and_then(|n| n.to_str()).unwrap_or(&name).to_string();
            let r = args
                .SetResultFilePath(&HSTRING::from(target.as_os_str()))
                .and_then(|_| args.SetCancel(false))
                .map_err(|e| e.message().to_string());
            if r.is_ok() {
                if let Ok(op) = args.DownloadOperation() {
                    let (app2, id2, file) = (app.clone(), id.to_string(), shown.clone());
                    let path = target.to_string_lossy().to_string();
                    let done = StateChangedEventHandler::create(Box::new(move |op, _| {
                        let Some(op) = op else { return Ok(()) };
                        let mut st = Default::default();
                        op.State(&mut st)?;
                        if st == COREWEBVIEW2_DOWNLOAD_STATE_COMPLETED {
                            emit(&app2, json!({"kind": "download", "id": id2, "state": "saved", "name": file, "path": path}));
                        } else if st == COREWEBVIEW2_DOWNLOAD_STATE_INTERRUPTED {
                            let mut why = Default::default();
                            let _ = op.InterruptReason(&mut why);
                            crate::browser_view::diag(&format!("download interrotto: motivo {}", why.0));
                            emit(&app2, json!({"kind": "download", "id": id2, "state": "error", "name": file, "reason": why.0}));
                        }
                        Ok(())
                    }));
                    let mut token = 0i64;
                    let _ = op.add_StateChanged(&done, &mut token);
                }
            }
            r.map(|_| shown)
        } else {
            let r = args.SetCancel(true).map_err(|e| e.message().to_string());
            emit(app, json!({"kind": "download", "id": id, "state": "denied", "name": name, "reason": reason}));
            r.map(|_| name.clone())
        }
    };
    unsafe {
        let _ = deferral.Complete();
    }
    result
}

/// Decisione dall'interfaccia: consenti (salva in DATA_DIR/downloads) o nega.
#[tauri::command]
pub async fn browser_view_download<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, id: String, allow: bool) -> Result<String, String> {
    crate::browser_view::require_main_pub(&webview)?;
    let (tx, rx) = tokio::sync::oneshot::channel();
    let app2 = app.clone();
    app.run_on_main_thread(move || {
        let _ = tx.send(decide_here(&app2, &id, allow, if allow { "" } else { "negato" }));
    })
    .map_err(|e| e.to_string())?;
    rx.await.map_err(|_| "annullato".to_string())?
}
