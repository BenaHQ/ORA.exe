#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
//! Shell desktop di Lumen Studio: finestra dell'interfaccia, tray e browser integrato con viste WebView2 native.

mod backend;
mod browser_view;
#[cfg(windows)]
mod downloads;
mod link;
mod proxy;

use std::sync::Mutex;
use tauri::ipc::CapabilityBuilder;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Manager, RunEvent, Runtime, WebviewUrl, WebviewWindowBuilder, WindowEvent};

const PERMISSIONS: &[&str] = &[
    "allow-browser-view-show", "allow-browser-view-park", "allow-browser-view-navigate", "allow-browser-view-close",
    "allow-browser-view-focus", "allow-browser-view-eval", "allow-browser-view-state", "allow-browser-view-go",
    "allow-browser-view-capture", "allow-browser-proxy-stats", "allow-shell-info", "allow-browser-view-privacy", "allow-browser-view-stash", "allow-browser-view-download",
];

struct Shell {
    backend: Mutex<Option<backend::Backend>>,
}

#[tauri::command]
fn shell_info<R: Runtime>(webview: tauri::Webview<R>, shell: tauri::State<'_, Shell>) -> Result<serde_json::Value, String> {
    if webview.label() != "main" {
        return Err("comando riservato all'interfaccia di Lumen".into());
    }
    let guard = shell.backend.lock().unwrap();
    let b = guard.as_ref().ok_or("backend assente")?;
    Ok(serde_json::json!({
        "shell": "tauri", "version": env!("CARGO_PKG_VERSION"), "port": b.port, "backendSpawned": b.spawned,
        "webview2": webview2_version(),
    }))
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

fn show_main<R: Runtime>(app: &AppHandle<R>) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

fn quit<R: Runtime>(app: &AppHandle<R>) {
    let app = app.clone();
    std::thread::spawn(move || {
        // Con "salva le ricerche" disattivato la cronologia interna di WebView2 si cancella anche all'uscita.
        #[cfg(windows)]
        if browser_view::forgets_history() {
            if let Some((_, v)) = app.webviews().into_iter().find(|(l, _)| l.starts_with("page-")) {
                browser_view::forget_history(&v);
                std::thread::sleep(std::time::Duration::from_millis(600));
            }
        }
        let backend = app.state::<Shell>().backend.lock().unwrap().take();
        if let Some(b) = backend {
            b.shutdown(); // non fa nulla se il backend non l'ha avviato questa shell
        }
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
    let paths = backend::Paths::discover().unwrap_or_else(|e| fail(&e));
    let preferred = std::env::var("LUMEN_PORT").ok().and_then(|p| p.parse().ok()).unwrap_or(8890);
    let be = backend::ensure(&paths, preferred).unwrap_or_else(|e| fail(&e));
    let port = be.port;

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, _| {
            if args.iter().any(|a| a == "--quit") {
                quit(app); // `lumen-desktop.exe --quit` (stop.ps1): stessa uscita del menu della tray
            } else {
                show_main(app)
            }
        }))
        .manage(browser_view::Views::default())
        .manage(paths)
        .manage(Shell { backend: Mutex::new(Some(be)) })
        .invoke_handler(tauri::generate_handler![
            shell_info,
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
            if let Some(b) = app.state::<Shell>().backend.lock().unwrap().as_ref() {
                let (p, t) = b.link_credentials();
                link::start(app.handle().clone(), p, t);
            }
            // Solo l'interfaccia, servita dal backend su questa porta esatta, può usare i comandi della shell.
            let mut cap = CapabilityBuilder::new("lumen-ui")
                .remote(format!("http://127.0.0.1:{port}/*"))
                .webview("main") // solo la webview dell'interfaccia: le viste delle pagine stanno nella stessa finestra
                .permission("core:event:default");
            for p in PERMISSIONS {
                cap = cap.permission(*p);
            }
            app.add_capability(cap)?;
            let url = format!("http://127.0.0.1:{port}/").parse().unwrap();
            let win = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url))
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
            let w = win.clone();
            win.on_window_event(move |e| {
                if let WindowEvent::CloseRequested { api, .. } = e {
                    // Come prima: chiudere la finestra lascia Lumen nella tray.
                    api.prevent_close();
                    let _ = w.hide();
                }
            });
            let open = MenuItem::with_id(app, "open", "Apri Lumen Studio", true, None::<&str>)?;
            let exit = MenuItem::with_id(app, "quit", "Esci da Lumen Studio", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &exit])?;
            TrayIconBuilder::with_id("lumen")
                .icon(app.default_window_icon().cloned().ok_or("icona mancante")?)
                .tooltip("Lumen Studio")
                .menu(&menu)
                .on_menu_event(|app, ev| match ev.id().as_ref() {
                    "open" => show_main(app),
                    "quit" => quit(app),
                    _ => {}
                })
                .build(app)?;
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
