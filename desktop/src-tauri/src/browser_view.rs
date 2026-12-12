//! Viste web native del browser: una WebView2 figlia della finestra principale per ogni scheda.
//! È l'unico modulo che usa le API `unstable` di Tauri (add_child, set_bounds): ad ogni aggiornamento di
//! Tauri va rieseguito lo smoke test (`--self-test`).
//!
//! Le pagine hanno un profilo separato (DATA_DIR/browser-native), nessuna capability e passano tutte dal
//! proxy locale che blocca la rete locale e privata. I comandi rispondono solo alla webview "main".

use serde::{Deserialize, Serialize};
use serde_json::json;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use tauri::webview::{NewWindowResponse, PageLoadEvent};
use tauri::{AppHandle, Emitter, LogicalPosition, LogicalSize, Manager, Runtime, Url, Webview, WebviewBuilder, WebviewUrl};

const PREFIX: &str = "page-";

/// Schede con una navigazione in corso (da NavigationStarting a NavigationCompleted): il documento vecchio resta
/// "complete" finché la risposta non arriva, quindi l'agente guarda questo stato per capire se ha finito.
pub static LOADING: std::sync::LazyLock<Mutex<std::collections::HashSet<String>>> = std::sync::LazyLock::new(Default::default);
const PARK_GAP: f64 = 64.0;

/// "Salva le ricerche" disattivato (default): cronologia interna e cache HTTP del profilo WebView2 delle pagine
/// vengono cancellate alla prima vista di ogni avvio e all'uscita (la cache conserva gli URL delle ricerche).
/// I cookie e lo storage dei siti restano: accessi e verifiche già superate non vanno persi.
static FORGET: AtomicBool = AtomicBool::new(true);
static FORGOTTEN_AT_START: AtomicBool = AtomicBool::new(false);

pub fn forgets_history() -> bool {
    FORGET.load(Ordering::SeqCst)
}

#[cfg(windows)]
pub fn forget_history<R: Runtime>(view: &Webview<R>) {
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        ICoreWebView2Profile2, ICoreWebView2_13, COREWEBVIEW2_BROWSING_DATA_KINDS, COREWEBVIEW2_BROWSING_DATA_KINDS_BROWSING_HISTORY,
        COREWEBVIEW2_BROWSING_DATA_KINDS_DISK_CACHE,
    };
    use windows::core::Interface;
    let _ = view.with_webview(|pw| unsafe {
        let Ok(core) = pw.controller().CoreWebView2() else { return };
        let Ok(c13) = core.cast::<ICoreWebView2_13>() else { return };
        let Ok(profile) = c13.Profile() else { return };
        let Ok(p2) = profile.cast::<ICoreWebView2Profile2>() else { return };
        let handler = webview2_com::ClearBrowsingDataCompletedHandler::create(Box::new(|_| Ok(())));
        let kinds = COREWEBVIEW2_BROWSING_DATA_KINDS(COREWEBVIEW2_BROWSING_DATA_KINDS_BROWSING_HISTORY.0 | COREWEBVIEW2_BROWSING_DATA_KINDS_DISK_CACHE.0);
        let _ = p2.ClearBrowsingData(kinds, &handler);
    });
}

#[tauri::command]
pub async fn browser_view_privacy<R: Runtime>(webview: Webview<R>, save_searches: bool) -> Result<(), String> {
    require_main(&webview)?;
    FORGET.store(!save_searches, Ordering::SeqCst);
    Ok(())
}

#[derive(Default)]
pub struct Views {
    pub tabs: Mutex<HashMap<String, Url>>,
    pub shown: Mutex<Option<String>>,
    /// Serializza "cerca o crea": due show ravvicinati per una scheda nuova non devono crearla due volte.
    pub creating: tokio::sync::Mutex<()>,
}

#[derive(Deserialize, Clone, Copy)]
#[serde(rename_all = "camelCase")]
pub struct Bounds {
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    viewport_width: f64,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TabState {
    url: String,
    title: String,
    can_go_back: bool,
    can_go_forward: bool,
}

pub fn require_main_pub<R: Runtime>(caller: &Webview<R>) -> Result<(), String> {
    require_main(caller)
}

fn require_main<R: Runtime>(caller: &Webview<R>) -> Result<(), String> {
    if caller.label() == "main" {
        Ok(())
    } else {
        Err("comando riservato all'interfaccia di Lumen".into())
    }
}

fn label(tab: &str) -> Result<String, String> {
    if tab.is_empty() || tab.len() > 32 || !tab.chars().all(|c| c.is_ascii_alphanumeric()) {
        return Err("scheda non valida".into());
    }
    Ok(format!("{PREFIX}{tab}"))
}

fn page<R: Runtime>(app: &AppHandle<R>, tab: &str) -> Result<Webview<R>, String> {
    app.get_webview(&label(tab)?).ok_or_else(|| "scheda chiusa".to_string())
}

/// Solo http(s); l'unica eccezione locale è l'origine di prova, e comunque decide il proxy.
pub fn navigable(u: &Url) -> bool {
    matches!(u.scheme(), "http" | "https") || u.as_str() == "about:blank"
}

fn emit<R: Runtime>(app: &AppHandle<R>, payload: serde_json::Value) {
    let _ = app.emit_to("main", "lumen-browser", payload);
}

fn rect<R: Runtime>(caller: &Webview<R>, b: &Bounds) -> (LogicalPosition<f64>, LogicalSize<f64>) {
    // Il pannello misura in px CSS della pagina principale: si converte con il rapporto fra la larghezza
    // logica della webview principale e quella vista dalla pagina (tiene conto dello zoom dell'interfaccia).
    let main = caller.bounds().ok().zip(caller.window().scale_factor().ok());
    let (origin, width) = main
        .map(|(r, f)| (r.position.to_logical::<f64>(f), r.size.to_logical::<f64>(f).width))
        .unwrap_or((LogicalPosition::new(0.0, 0.0), b.viewport_width));
    let scale = if b.viewport_width > 0.0 && width > 0.0 { width / b.viewport_width } else { 1.0 };
    (
        LogicalPosition::new(origin.x + b.x * scale, origin.y + b.y * scale),
        LogicalSize::new((b.width * scale).max(1.0), (b.height * scale).max(1.0)),
    )
}

fn page_args(proxy: u16) -> String {
    // Sostituiscono gli argomenti predefiniti di wry: si ripetono quelli utili. QUIC spento e WebRTC solo via
    // proxy, così ogni connessione passa dal filtro delle destinazioni.
    format!(
        "--disable-features=msWebOOUI,msPdfOOUI --proxy-server=http://127.0.0.1:{proxy} --proxy-bypass-list=<-loopback> \
         --disable-quic --force-webrtc-ip-handling-policy=disable_non_proxied_udp"
    )
}

async fn create<R: Runtime>(app: &AppHandle<R>, caller: &Webview<R>, tab: &str, pos: LogicalPosition<f64>, size: LogicalSize<f64>) -> Result<Webview<R>, String> {
    let lbl = label(tab)?;
    let data = app.state::<crate::backend::Paths>().data.join("browser-native");
    let proxy = crate::proxy::port().ok_or("proxy non avviato")?;
    let (app_nav, app_win, app_load) = (app.clone(), app.clone(), app.clone());
    let (tab_nav, tab_win, tab_load) = (tab.to_string(), tab.to_string(), tab.to_string());
    let builder = WebviewBuilder::new(&lbl, WebviewUrl::External("about:blank".parse().unwrap()))
        .data_directory(data)
        .additional_browser_args(&page_args(proxy))
        .on_navigation(move |u| {
            let ok = navigable(u);
            if ok {
                LOADING.lock().unwrap().insert(tab_nav.clone());
            } else {
                emit(&app_nav, json!({"tab": tab_nav, "kind": "blocked", "reason": "Il browser apre solo siti http/https."}));
            }
            ok
        })
        .on_new_window(move |u, _features| {
            // Mai finestre nuove: l'interfaccia apre una scheda (o la stessa, nel prototipo).
            if navigable(&u) {
                emit(&app_win, json!({"tab": tab_win, "kind": "new-tab", "url": u.as_str()}));
            }
            NewWindowResponse::Deny
        })
        .on_page_load(move |wv, payload| {
            let loading = matches!(payload.event(), PageLoadEvent::Started);
            let _ = wv;
            if loading {
                LOADING.lock().unwrap().insert(tab_load.clone());
            } else {
                LOADING.lock().unwrap().remove(&tab_load);
            }
            emit(&app_load, json!({"tab": tab_load, "kind": "load", "loading": loading, "url": payload.url().as_str()}));
        })
        .focused(false);
    let window = caller.window();
    let view = window.add_child(builder, pos, size).map_err(|e| e.to_string())?;
    #[cfg(windows)]
    {
        harden(&view);
        crate::downloads::watch(app, &view, tab);
        if forgets_history() && !FORGOTTEN_AT_START.swap(true, Ordering::SeqCst) {
            forget_history(&view);
        }
    }
    Ok(view)
}

/// Niente salvataggio di password e compilazione automatica nel profilo delle pagine.
#[cfg(windows)]
fn harden<R: Runtime>(view: &Webview<R>) {
    use webview2_com::Microsoft::Web::WebView2::Win32::ICoreWebView2Settings4;
    use windows::core::Interface;
    let _ = view.with_webview(|pw| unsafe {
        if let Ok(core) = pw.controller().CoreWebView2() {
            if let Ok(settings) = core.Settings() {
                if let Ok(s4) = settings.cast::<ICoreWebView2Settings4>() {
                    let _ = s4.SetIsPasswordAutosaveEnabled(false);
                    let _ = s4.SetIsGeneralAutofillEnabled(false);
                }
                let _ = settings.SetAreDevToolsEnabled(false);
                let _ = settings.SetIsStatusBarEnabled(true);
            }
        }
    });
}

/// Tempi delle operazioni sulle viste, solo nelle prove avviate con LUMEN_DIAG=1 (mai URL o contenuti).
pub fn diag(msg: &str) {
    if std::env::var_os("LUMEN_DIAG").is_some() {
        use std::time::{SystemTime, UNIX_EPOCH};
        let ms = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() % 100_000).unwrap_or(0);
        eprintln!("[diag {ms:>5}] {msg}");
    }
}

pub fn close_all<R: Runtime>(app: &AppHandle<R>) {
    diag("interfaccia ricaricata: chiudo le viste");
    for (lbl, v) in app.webviews() {
        if lbl.starts_with(PREFIX) {
            let _ = v.close();
        }
    }
    if let Some(views) = app.try_state::<Views>() {
        views.tabs.lock().unwrap().clear();
        *views.shown.lock().unwrap() = None;
    }
}

fn park<R: Runtime>(view: &Webview<R>) {
    // Fuori dalla finestra e invisibile per WebView2 (IsVisible = false): come una scheda in background di
    // Chrome la pagina resta caricata ma smette di disegnare e rallenta i timer, così non ruba CPU/GPU alla
    // generazione. Le misure hanno mostrato una scheda solo spostata che continuava a disegnare a 165 fps.
    let w = view.size().ok().map(|s| s.width as f64).unwrap_or(1280.0);
    let _ = view.hide();
    let _ = view.set_position(LogicalPosition::new(-w - PARK_GAP, 0.0));
}

#[tauri::command]
pub async fn browser_view_show<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, views: tauri::State<'_, Views>, tab: String, url: Option<String>, bounds: Bounds) -> Result<(), String> {
    require_main(&webview)?;
    let (pos, size) = rect(&webview, &bounds);
    let view = {
        let _guard = views.creating.lock().await;
        match app.get_webview(&label(&tab)?) {
            Some(v) => v,
            None => {
                diag("nuova vista");
                create(&app, &webview, &tab, pos, size).await?
            }
        }
    };
    if let Some(u) = url {
        let u: Url = u.parse().map_err(|_| "indirizzo non valido")?;
        if !navigable(&u) {
            return Err("Il browser apre solo siti http/https.".into());
        }
        view.navigate(u.clone()).map_err(|e| e.to_string())?;
        views.tabs.lock().unwrap().insert(tab.clone(), u);
    }
    let _ = view.set_position(pos);
    let _ = view.set_size(size);
    let _ = view.show();
    for (lbl, other) in app.webviews() {
        if lbl.starts_with(PREFIX) && lbl != view.label() {
            park(&other);
        }
    }
    *views.shown.lock().unwrap() = Some(tab);
    Ok(())
}

/// Toglie la scheda dalla finestra ma la lascia visibile per WebView2 (continua a disegnare): sotto un menu
/// si mostra subito l'ultima immagine pronta e intanto si può catturare quella aggiornata. Poi si parcheggia.
#[tauri::command]
pub async fn browser_view_stash<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, tab: String) -> Result<(), String> {
    require_main(&webview)?;
    let view = page(&app, &tab)?;
    let w = view.size().ok().map(|s| s.width as f64).unwrap_or(1280.0);
    let _ = view.set_position(LogicalPosition::new(-w - PARK_GAP, 0.0));
    diag("fuori finestra");
    Ok(())
}

#[tauri::command]
pub async fn browser_view_park<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, views: tauri::State<'_, Views>, keep: Option<bool>) -> Result<(), String> {
    require_main(&webview)?;
    diag(if keep == Some(true) { "parcheggio (resta attiva)" } else { "parcheggio" });
    for (lbl, v) in app.webviews() {
        if lbl.starts_with(PREFIX) {
            park(&v);
        }
    }
    // keep: la scheda è solo coperta da un menu o da un dialogo e resta quella attiva per l'agente;
    // altrimenti (pannello chiuso, scheda vuota, documento in primo piano) non c'è una scheda attiva.
    if keep != Some(true) {
        *views.shown.lock().unwrap() = None;
    }
    Ok(())
}

#[tauri::command]
pub async fn browser_view_navigate<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, tab: String, url: String) -> Result<(), String> {
    require_main(&webview)?;
    navigate_tab(&app, &tab, &url)
}

pub fn navigate_tab<R: Runtime>(app: &AppHandle<R>, tab: &str, url: &str) -> Result<(), String> {
    let u: Url = url.parse().map_err(|_| "indirizzo non valido")?;
    if !navigable(&u) {
        return Err("Il browser apre solo siti http/https.".into());
    }
    page(app, tab)?.navigate(u).map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn browser_view_close<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, views: tauri::State<'_, Views>, tab: String) -> Result<(), String> {
    require_main(&webview)?;
    if let Ok(v) = page(&app, &tab) {
        let _ = v.close();
    }
    views.tabs.lock().unwrap().remove(&tab);
    Ok(())
}

#[tauri::command]
pub async fn browser_view_focus<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, tab: String, page_focus: bool) -> Result<(), String> {
    require_main(&webview)?;
    if page_focus { page(&app, &tab)?.set_focus() } else { webview.set_focus() }.map_err(|e| e.to_string())
}

/// Esegue uno script dell'interfaccia (rilevatore delle verifiche, bench) e restituisce il risultato JSON.
#[tauri::command]
pub async fn browser_view_eval<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, tab: String, script: String) -> Result<serde_json::Value, String> {
    require_main(&webview)?;
    let view = page(&app, &tab)?;
    let (tx, rx) = tokio::sync::oneshot::channel::<String>();
    let tx = Mutex::new(Some(tx));
    view.eval_with_callback(format!("JSON.stringify(({script}))"), move |res| {
        if let Some(tx) = tx.lock().unwrap().take() {
            let _ = tx.send(res);
        }
    })
    .map_err(|e| e.to_string())?;
    let raw = tokio::time::timeout(std::time::Duration::from_secs(5), rx).await.map_err(|_| "timeout")?.map_err(|_| "annullato")?;
    // WebView2 restituisce il risultato di JSON.stringify come stringa JSON: va decodificato due volte.
    let inner: serde_json::Value = serde_json::from_str(&raw).unwrap_or(serde_json::Value::Null);
    Ok(match inner {
        serde_json::Value::String(s) => serde_json::from_str(&s).unwrap_or(serde_json::Value::Null),
        other => other,
    })
}

#[cfg(windows)]
fn with_core<R: Runtime, T: Send + 'static>(
    view: &Webview<R>,
    f: impl FnOnce(webview2_com::Microsoft::Web::WebView2::Win32::ICoreWebView2, tokio::sync::oneshot::Sender<T>) + Send + 'static,
) -> Result<tokio::sync::oneshot::Receiver<T>, String> {
    let (tx, rx) = tokio::sync::oneshot::channel();
    view.with_webview(move |pw| unsafe {
        if let Ok(core) = pw.controller().CoreWebView2() {
            f(core, tx);
        }
    })
    .map_err(|e| e.to_string())?;
    Ok(rx)
}

#[tauri::command]
pub async fn browser_view_state<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, tab: String) -> Result<TabState, String> {
    require_main(&webview)?;
    let view = page(&app, &tab)?;
    #[cfg(windows)]
    {
        let rx = with_core(&view, |core, tx| unsafe {
            let mut back = windows::core::BOOL::default();
            let mut fwd = windows::core::BOOL::default();
            let _ = core.CanGoBack(&mut back);
            let _ = core.CanGoForward(&mut fwd);
            let mut src = windows::core::PWSTR::null();
            let mut title = windows::core::PWSTR::null();
            let _ = core.Source(&mut src);
            let _ = core.DocumentTitle(&mut title);
            let _ = tx.send(TabState {
                url: webview2_com::take_pwstr(src),
                title: webview2_com::take_pwstr(title),
                can_go_back: back.as_bool(),
                can_go_forward: fwd.as_bool(),
            });
        })?;
        return tokio::time::timeout(std::time::Duration::from_secs(3), rx).await.map_err(|_| "timeout")?.map_err(|_| "annullato".into());
    }
    #[allow(unreachable_code)]
    Err("solo Windows".into())
}

#[tauri::command]
pub async fn browser_view_go<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, tab: String, action: String) -> Result<(), String> {
    require_main(&webview)?;
    go_tab(&app, &tab, &action)
}

pub fn go_tab<R: Runtime>(app: &AppHandle<R>, tab: &str, action: &str) -> Result<(), String> {
    let view = page(app, tab)?;
    let action = action.to_string();
    #[cfg(windows)]
    {
        let _ = with_core(&view, move |core, tx: tokio::sync::oneshot::Sender<()>| unsafe {
            let _ = match action.as_str() {
                "back" => core.GoBack(),
                "forward" => core.GoForward(),
                "reload" => core.Reload(),
                "stop" => core.Stop(),
                _ => Ok(()),
            };
            let _ = tx.send(());
        })?;
    }
    Ok(())
}

/// Metodo DevTools su una scheda (WebView2 CallDevToolsProtocolMethod): risultato JSON o errore del protocollo.
pub async fn cdp<R: Runtime>(app: &AppHandle<R>, tab: &str, method: &str, params: &serde_json::Value) -> Result<serde_json::Value, String> {
    let view = page(app, tab)?;
    #[cfg(windows)]
    {
        use webview2_com::CallDevToolsProtocolMethodCompletedHandler;
        let m = windows::core::HSTRING::from(method);
        let p = windows::core::HSTRING::from(params.to_string());
        let rx = with_core(&view, move |core, tx| unsafe {
            let tx = Mutex::new(Some(tx));
            let handler = CallDevToolsProtocolMethodCompletedHandler::create(Box::new(move |hr, json| {
                if let Some(tx) = tx.lock().unwrap().take() {
                    let _ = tx.send(hr.map(|_| json).map_err(|e| e.message().to_string()));
                }
                Ok(())
            }));
            let _ = core.CallDevToolsProtocolMethod(&m, &p, &handler);
        })?;
        let raw = tokio::time::timeout(std::time::Duration::from_secs(15), rx)
            .await
            .map_err(|_| "timeout")?
            .map_err(|_| "annullato")??;
        return serde_json::from_str(&raw).map_err(|e| e.to_string());
    }
    #[allow(unreachable_code)]
    Err("solo Windows".into())
}

/// Cattura della pagina (per lo stato "congelato" sotto menu e dialoghi, e per gli screenshot).
#[tauri::command]
pub async fn browser_view_capture<R: Runtime>(app: AppHandle<R>, webview: Webview<R>, tab: String) -> Result<String, String> {
    require_main(&webview)?;
    let view = page(&app, &tab)?;
    let t0 = std::time::Instant::now();
    #[cfg(windows)]
    {
        use webview2_com::CallDevToolsProtocolMethodCompletedHandler;
        let rx = with_core(&view, |core, tx| unsafe {
            let tx = Mutex::new(Some(tx));
            let handler = CallDevToolsProtocolMethodCompletedHandler::create(Box::new(move |_hr, json| {
                if let Some(tx) = tx.lock().unwrap().take() {
                    let _ = tx.send(json);
                }
                Ok(())
            }));
            let _ = core.CallDevToolsProtocolMethod(
                windows::core::w!("Page.captureScreenshot"),
                windows::core::w!("{\"format\":\"jpeg\",\"quality\":75,\"fromSurface\":true,\"optimizeForSpeed\":true}"),
                &handler,
            );
        })?;
        let raw: String = tokio::time::timeout(std::time::Duration::from_secs(5), rx).await.map_err(|_| "timeout")?.map_err(|_| "annullato")?;
        let v: serde_json::Value = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
        diag(&format!("cattura {} ms, {} KB", t0.elapsed().as_millis(), raw.len() / 1024));
        return v["data"].as_str().map(|d| format!("data:image/jpeg;base64,{d}")).ok_or_else(|| "cattura non riuscita".into());
    }
    #[allow(unreachable_code)]
    Err("solo Windows".into())
}

#[tauri::command]
pub async fn browser_proxy_stats<R: Runtime>(webview: Webview<R>) -> Result<serde_json::Value, String> {
    require_main(&webview)?;
    use std::sync::atomic::Ordering;
    Ok(json!({"allowed": crate::proxy::ALLOWED.load(Ordering::Relaxed), "blocked": crate::proxy::BLOCKED.load(Ordering::Relaxed)}))
}
