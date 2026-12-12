#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
//! Shell desktop di Lumen Studio: finestra dell'interfaccia, tray e browser integrato con viste WebView2 native.
//!
//! All'avvio la finestra mostra subito la schermata di avvio (desktop/setup, inclusa nell'exe); in un thread
//! si avvia o si riconosce il backend e poi la finestra passa all'interfaccia servita dal backend. Ogni fase
//! finisce con l'orario in logs/shell.log: se un avvio si ferma, lì si vede dove.

mod backend;
mod browser_view;
#[cfg(windows)]
mod downloads;
mod link;
mod proxy;

use serde::Serialize;
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::Duration;
use tauri::ipc::CapabilityBuilder;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{TrayIcon, TrayIconBuilder};
use tauri::{AppHandle, Manager, RunEvent, Runtime, WebviewUrl, WebviewWindowBuilder, WindowEvent};

const PERMISSIONS: &[&str] = &[
    "allow-browser-view-show", "allow-browser-view-park", "allow-browser-view-navigate", "allow-browser-view-close",
    "allow-browser-view-focus", "allow-browser-view-eval", "allow-browser-view-state", "allow-browser-view-go",
    "allow-browser-view-capture", "allow-browser-proxy-stats", "allow-shell-info", "allow-browser-view-privacy", "allow-browser-view-stash", "allow-browser-view-download",
];
/// Comandi della sola schermata di preparazione (pagina locale, non l'interfaccia servita dal backend).
const SETUP_PERMISSIONS: &[&str] = &["allow-setup-state", "allow-setup-retry", "allow-setup-open-log"];
const NO_MODEL: &str = "Nessun modello caricato";

struct Shell {
    backend: Mutex<Option<backend::Backend>>,
}

static SHELL_LOG: OnceLock<PathBuf> = OnceLock::new();

/// Riga con data e ora in logs/shell.log (oltre 1 MB il file riparte da zero).
fn slog(msg: &str) {
    let Some(path) = SHELL_LOG.get() else { return };
    if std::fs::metadata(path).map(|m| m.len() > 1 << 20).unwrap_or(false) {
        let _ = std::fs::remove_file(path);
    }
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "[{}] pid {} · {msg}", local_time(), std::process::id());
    }
}

#[cfg(windows)]
fn local_time() -> String {
    let mut t: windows_sys::Win32::Foundation::SYSTEMTIME = unsafe { std::mem::zeroed() };
    unsafe { windows_sys::Win32::System::SystemInformation::GetLocalTime(&mut t) };
    format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02}.{:03}", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond, t.wMilliseconds)
}
#[cfg(not(windows))]
fn local_time() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    format!("{secs} (UTC, secondi)")
}

fn open_shell_log(dir: &std::path::Path) {
    let _ = std::fs::create_dir_all(dir);
    let _ = SHELL_LOG.set(dir.join("shell.log"));
}

/// Stato della preparazione, letto dalla schermata di avvio.
#[derive(Default, Clone, Serialize)]
struct BootView {
    /// checking | backend | ready | error
    phase: String,
    message: String,
    lines: Vec<String>,
    error: Option<String>,
    log: Option<String>,
}

#[derive(Default)]
struct Boot {
    view: Mutex<BootView>,
    running: AtomicBool,
    /// Errore nel trovare i file dell'app: la schermata lo mostra, non c'è nulla da riprovare.
    fatal: Mutex<Option<String>>,
}

impl Boot {
    fn phase(&self, phase: &str, message: &str) {
        slog(&format!("fase {phase}"));
        let mut v = self.view.lock().unwrap();
        v.phase = phase.into();
        v.message = message.into();
        v.error = None;
    }
    fn fail(&self, error: String) {
        slog(&format!("errore: {error}"));
        let mut v = self.view.lock().unwrap();
        v.phase = "error".into();
        v.error = Some(error);
    }
}

fn main_only<R: Runtime>(webview: &tauri::Webview<R>) -> Result<(), String> {
    if webview.label() != "main" {
        return Err("comando riservato all'interfaccia di Lumen".into());
    }
    Ok(())
}

#[tauri::command]
fn shell_info<R: Runtime>(webview: tauri::Webview<R>, shell: tauri::State<'_, Shell>) -> Result<serde_json::Value, String> {
    main_only(&webview)?;
    let guard = shell.backend.lock().unwrap();
    let b = guard.as_ref().ok_or("backend assente")?;
    Ok(serde_json::json!({
        "shell": "tauri", "version": env!("CARGO_PKG_VERSION"), "port": b.port, "backendSpawned": b.spawned,
        "webview2": webview2_version(),
    }))
}

#[tauri::command]
fn setup_state<R: Runtime>(webview: tauri::Webview<R>, boot: tauri::State<'_, Boot>) -> Result<BootView, String> {
    main_only(&webview)?;
    Ok(boot.view.lock().unwrap().clone())
}

#[tauri::command]
fn setup_retry<R: Runtime>(webview: tauri::Webview<R>, app: AppHandle<R>) -> Result<(), String> {
    main_only(&webview)?;
    start_boot(&app);
    Ok(())
}

#[tauri::command]
fn setup_open_log<R: Runtime>(webview: tauri::Webview<R>, boot: tauri::State<'_, Boot>) -> Result<(), String> {
    main_only(&webview)?;
    let log = boot.view.lock().unwrap().log.clone().ok_or("nessun log")?;
    std::process::Command::new("explorer.exe").arg(log).spawn().map(|_| ()).map_err(|e| e.to_string())
}

#[cfg(windows)]
fn webview2_version() -> Option<String> {
    let mut version = windows::core::PWSTR::null();
    unsafe {
        webview2_com::Microsoft::Web::WebView2::Win32::GetAvailableCoreWebView2BrowserVersionString(windows::core::PCWSTR::null(), &mut version).ok()?;
    }
    let v = webview2_com::take_pwstr(version);
    (!v.is_empty()).then_some(v)
}
#[cfg(not(windows))]
fn webview2_version() -> Option<String> {
    None
}

/// Avvia la preparazione in un thread (una sola alla volta): ambiente Python, backend, poi interfaccia.
fn start_boot<R: Runtime>(app: &AppHandle<R>) {
    let boot = app.state::<Boot>();
    if let Some(e) = boot.fatal.lock().unwrap().clone() {
        boot.fail(e);
        return;
    }
    if boot.running.swap(true, Ordering::SeqCst) {
        return;
    }
    boot.view.lock().unwrap().lines.clear();
    boot.phase("checking", "Avvio di Lumen Studio…");
    let app = app.clone();
    std::thread::spawn(move || {
        let result = run_boot(&app);
        let boot = app.state::<Boot>();
        if let Err(e) = result {
            boot.fail(e);
        }
        boot.running.store(false, Ordering::SeqCst);
    });
}

fn run_boot<R: Runtime>(app: &AppHandle<R>) -> Result<(), String> {
    let boot = app.state::<Boot>();
    let paths = app.state::<backend::Paths>().inner().clone();
    boot.view.lock().unwrap().log = Some(paths.server_log().display().to_string());
    boot.phase("backend", "Avvio il motore di Lumen…");
    let preferred = std::env::var("LUMEN_PORT").ok().and_then(|p| p.parse().ok()).unwrap_or(8890);
    let be = backend::ensure(&paths, preferred)?;
    let port = be.port;
    slog(&format!("backend pronto sulla porta {port} (avviato da questa shell: {})", be.spawned));
    let (link_port, token) = be.link_credentials();
    *app.state::<Shell>().backend.lock().unwrap() = Some(be);
    link::start(app.clone(), link_port, token);
    // Solo l'interfaccia, servita dal backend su questa porta esatta, può usare i comandi della shell.
    let mut cap = CapabilityBuilder::new("lumen-ui")
        .remote(format!("http://127.0.0.1:{port}/*"))
        .webview("main") // solo la webview dell'interfaccia: le viste delle pagine stanno nella stessa finestra
        .permission("core:event:default");
    for p in PERMISSIONS {
        cap = cap.permission(*p);
    }
    app.add_capability(cap).map_err(|e| e.to_string())?;
    let win = app.get_webview_window("main").ok_or("finestra principale assente")?;
    let url = format!("http://127.0.0.1:{port}/").parse().map_err(|e| format!("{e}"))?;
    win.navigate(url).map_err(|e| e.to_string())?;
    boot.phase("ready", "");
    // Le righe della schermata non servono più.
    boot.view.lock().unwrap().lines.clear();
    Ok(())
}

fn show_main<R: Runtime>(app: &AppHandle<R>) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

fn quit<R: Runtime>(app: &AppHandle<R>) {
    let app = app.clone();
    slog("uscita richiesta");
    std::thread::spawn(move || {
        // Con "salva le ricerche" disattivato la cronologia interna di WebView2 si cancella anche all'uscita.
        #[cfg(windows)]
        if browser_view::forgets_history() {
            if let Some((_, v)) = app.webviews().into_iter().find(|(l, _)| l.starts_with("page-")) {
                browser_view::forget_history(&v);
                std::thread::sleep(Duration::from_millis(600));
            }
        }
        let backend = app.state::<Shell>().backend.lock().unwrap().take();
        if let Some(b) = backend {
            b.shutdown(); // non fa nulla se il backend non l'ha avviato questa shell
        }
        slog("uscita completata");
        app.exit(0);
    });
}

fn fail(msg: &str) -> ! {
    #[cfg(windows)]
    unsafe {
        use windows::core::HSTRING;
        let _ = windows_message(&HSTRING::from(msg));
    }
    eprintln!("{msg}");
    std::process::exit(1)
}

#[cfg(windows)]
unsafe fn windows_message(msg: &windows::core::HSTRING) -> i32 {
    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(hwnd: isize, text: *const u16, caption: *const u16, kind: u32) -> i32;
    }
    let caption: Vec<u16> = "Lumen Studio\0".encode_utf16().collect();
    MessageBoxW(0, msg.as_ptr(), caption.as_ptr(), 0x10)
}

/// Nome del modello caricato, letto dall'API come fa l'interfaccia.
fn loaded_model(port: u16) -> Option<String> {
    let (status, body) = backend::http(port, "GET", "/api/engine/status", None, Duration::from_secs(2)).ok()?;
    if status != 200 {
        return None;
    }
    let v: serde_json::Value = serde_json::from_str(&body).ok()?;
    let state = v["status"].as_str()?;
    let name = v["model_name"].as_str().filter(|n| !n.is_empty())?;
    match state {
        "ready" => Some(name.to_string()),
        "starting" => Some(format!("{name} (caricamento…)")),
        _ => None,
    }
}

fn backend_port<R: Runtime>(app: &AppHandle<R>) -> Option<u16> {
    app.state::<Shell>().backend.lock().unwrap().as_ref().map(|b| b.port)
}

/// Tooltip e menu della tray seguono il modello caricato (ogni 3 secondi).
fn watch_model<R: Runtime>(app: AppHandle<R>, tray: TrayIcon<R>, model: MenuItem<R>, unload: MenuItem<R>) {
    std::thread::spawn(move || {
        let mut shown: Option<Option<String>> = None;
        loop {
            let name = backend_port(&app).and_then(loaded_model);
            if shown.as_ref() != Some(&name) {
                let tip = match &name {
                    Some(n) => format!("Lumen Studio · {n}"),
                    None => "Lumen Studio · nessun modello".into(),
                };
                let _ = tray.set_tooltip(Some(tip));
                let _ = model.set_text(name.as_ref().map(|n| format!("Modello: {n}")).unwrap_or_else(|| NO_MODEL.into()));
                let _ = unload.set_enabled(name.is_some());
                shown = Some(name);
            }
            std::thread::sleep(Duration::from_secs(3));
        }
    });
}

fn build_tray<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", "Apri Lumen Studio", true, None::<&str>)?;
    let model = MenuItem::with_id(app, "model", NO_MODEL, false, None::<&str>)?;
    let unload = MenuItem::with_id(app, "unload", "Scarica il modello (libera la VRAM)", false, None::<&str>)?;
    let exit = MenuItem::with_id(app, "quit", "Esci da Lumen Studio", true, None::<&str>)?;
    let sep1 = PredefinedMenuItem::separator(app)?;
    let sep2 = PredefinedMenuItem::separator(app)?;
    let menu = Menu::with_items(app, &[&open, &sep1, &model, &unload, &sep2, &exit])?;
    let tray = TrayIconBuilder::with_id("lumen")
        .icon(app.default_window_icon().cloned().ok_or(tauri::Error::InvalidIcon(std::io::Error::other("icona mancante")))?)
        .tooltip("Lumen Studio")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|tray, ev| {
            if let tauri::tray::TrayIconEvent::Click { button: tauri::tray::MouseButton::Left, button_state: tauri::tray::MouseButtonState::Up, .. } = ev {
                show_main(tray.app_handle());
            }
        })
        .on_menu_event(|app, ev| match ev.id().as_ref() {
            "open" => show_main(app),
            "unload" => {
                if let Some(port) = backend_port(app) {
                    std::thread::spawn(move || {
                        let _ = backend::http(port, "POST", "/api/engine/unload", Some("{}"), Duration::from_secs(90));
                    });
                }
            }
            "quit" => quit(app),
            _ => {}
        })
        .build(app)?;
    watch_model(app.clone(), tray, model, unload);
    Ok(())
}

fn main() {
    // `--quit`: inoltra la richiesta all'istanza in esecuzione (il plugin chiude subito questo processo);
    // se nessuna istanza è attiva non c'è nulla da chiudere. Nessun backend viene toccato da qui.
    if std::env::args().any(|a| a == "--quit") {
        tauri::Builder::default()
            .plugin(tauri_plugin_single_instance::init(|_, _, _| {}))
            .setup(|app| {
                app.handle().exit(0);
                Ok(())
            })
            .run(tauri::generate_context!())
            .ok();
        return;
    }
    if webview2_version().is_none() {
        fail("Manca Microsoft Edge WebView2 Runtime, necessario per l'interfaccia e il browser di Lumen.\n\
              Installalo da https://go.microsoft.com/fwlink/p/?LinkId=2124703 (componente di Windows, separato dal browser Edge) e riavvia Lumen.");
    }

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, _| {
            if args.iter().any(|a| a == "--quit") {
                quit(app); // `lumen-desktop.exe --quit` (stop.ps1): stessa uscita del menu della tray
            } else {
                show_main(app)
            }
        }))
        .manage(browser_view::Views::default())
        .manage(Shell { backend: Mutex::new(None) })
        .manage(Boot::default())
        .invoke_handler(tauri::generate_handler![
            shell_info,
            setup_state,
            setup_retry,
            setup_open_log,
            browser_view::browser_view_show,
            browser_view::browser_view_privacy,
            browser_view::browser_view_stash,
            downloads::browser_view_download,
            browser_view::browser_view_park,
            browser_view::browser_view_navigate,
            browser_view::browser_view_close,
            browser_view::browser_view_focus,
            browser_view::browser_view_eval,
            browser_view::browser_view_state,
            browser_view::browser_view_go,
            browser_view::browser_view_capture,
            browser_view::browser_proxy_stats,
        ])
        .setup(move |app| {
            tauri::async_runtime::block_on(proxy::start())?;
            let resources = app.path().resource_dir().ok();
            let local_data = app.path().app_local_data_dir().ok();
            match backend::Paths::discover(resources, local_data.clone()) {
                Ok(paths) => {
                    open_shell_log(&paths.logs);
                    slog(&format!("avvio {} · {}", env!("CARGO_PKG_VERSION"), if paths.installed { "app installata" } else { "repo" }));
                    app.manage(paths);
                }
                Err(e) => {
                    if let Some(local) = local_data {
                        open_shell_log(&local.join("logs"));
                    }
                    *app.state::<Boot>().fatal.lock().unwrap() = Some(e);
                }
            }
            let mut setup_cap = CapabilityBuilder::new("lumen-setup").webview("main");
            for p in SETUP_PERMISSIONS {
                setup_cap = setup_cap.permission(*p);
            }
            app.add_capability(setup_cap)?;
            let win = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Lumen Studio")
                .inner_size(1440.0, 920.0)
                .min_inner_size(900.0, 600.0)
                // Interfaccia ricaricata (Ctrl+R, aggiornamento): l'elenco delle schede nel frontend riparte da zero,
                // quindi le viste delle pagine si chiudono invece di restare orfane sopra la chat.
                .on_page_load(|w, p| {
                    if p.event() == tauri::webview::PageLoadEvent::Started {
                        browser_view::close_all(w.app_handle());
                    }
                })
                .build()?;
            slog("finestra creata");
            let w = win.clone();
            win.on_window_event(move |e| {
                if let WindowEvent::CloseRequested { api, .. } = e {
                    // Chiudere la finestra lascia Lumen nella tray (dall'icona si riapre o si esce).
                    api.prevent_close();
                    let _ = w.hide();
                }
            });
            build_tray(app.handle())?;
            slog("tray creata");
            start_boot(app.handle());
            Ok(())
        })
        .build(tauri::generate_context!())
        .unwrap_or_else(|e| fail(&format!("Avvio della finestra non riuscito: {e}")));
    app.run(|_app, event| {
        if let RunEvent::ExitRequested { api, code, .. } = event {
            if code.is_none() {
                api.prevent_exit();
            }
        }
    });
}
