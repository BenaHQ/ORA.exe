//! Canale tra shell e backend per gli strumenti browser dell'agente.
//!
//! È la shell ad aprire la connessione (WebSocket su 127.0.0.1) verso un backend che ha già verificato
//! (pid, porta, HMAC): al primo messaggio il backend manda un nonce e la shell risponde con
//! HMAC(token, "link:" + nonce). Il token non viaggia mai. Poi il backend manda richieste
//! {id, cmd, args} e la shell risponde {id, ok, result | error}.
//!
//! Comandi: `tabs` (scheda mostrata ed elenco), `cdp` (metodi DevTools in elenco chiuso, su una scheda),
//! `navigate` (stesse regole della barra degli indirizzi), `go`, `open` (chiede all'interfaccia di aprire
//! il pannello e caricare un indirizzo nella scheda attiva).

use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, Runtime};
use tokio_tungstenite::tungstenite::Message;

use crate::browser_view;

/// Metodi DevTools che il backend può chiedere. Niente Runtime.enable (rilevabile dai siti), niente
/// Page.navigate (la navigazione passa da `navigate`, con i controlli della barra degli indirizzi),
/// niente domini di rete, cookie, file o sicurezza.
const CDP_ALLOWED: &[&str] = &[
    "Page.getFrameTree",
    "Page.createIsolatedWorld",
    "Page.captureScreenshot",
    "Page.getLayoutMetrics",
    "Runtime.evaluate",
    "Input.dispatchMouseEvent",
    "Input.dispatchKeyEvent",
    "Input.insertText",
];

pub fn start<R: Runtime>(app: AppHandle<R>, port: u16, token: String) {
    tauri::async_runtime::spawn(async move {
        loop {
            if let Err(e) = session(&app, port, &token).await {
                browser_view::diag(&format!("canale backend: {e}"));
            }
            tokio::time::sleep(Duration::from_secs(2)).await;
        }
    });
}

async fn session<R: Runtime>(app: &AppHandle<R>, port: u16, token: &str) -> Result<(), String> {
    let (mut ws, _) = tokio_tungstenite::connect_async(format!("ws://127.0.0.1:{port}/api/shell/link"))
        .await
        .map_err(|e| e.to_string())?;
    // Prova d'identità della shell
    let first = ws.next().await.ok_or("chiuso")?.map_err(|e| e.to_string())?;
    let hello: Value = serde_json::from_str(first.to_text().map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    let nonce = hello["nonce"].as_str().ok_or("nonce mancante")?;
    if !nonce.chars().all(|c| c.is_ascii_hexdigit()) || nonce.len() < 32 || nonce.len() > 128 {
        return Err("nonce non valido".into());
    }
    let proof = crate::backend::sign(token, "link", nonce);
    ws.send(Message::Text(json!({"proof": proof, "pid": std::process::id()}).to_string().into()))
        .await
        .map_err(|e| e.to_string())?;
    browser_view::diag("canale backend aperto");
    while let Some(msg) = ws.next().await {
        let msg = msg.map_err(|e| e.to_string())?;
        let Ok(text) = msg.to_text() else { continue };
        if text.is_empty() {
            continue;
        }
        let req: Value = match serde_json::from_str(text) {
            Ok(v) => v,
            Err(_) => continue,
        };
        let id = req["id"].clone();
        let reply = match handle(app, req["cmd"].as_str().unwrap_or(""), &req["args"]).await {
            Ok(result) => json!({"id": id, "ok": true, "result": result}),
            Err(error) => json!({"id": id, "ok": false, "error": error}),
        };
        ws.send(Message::Text(reply.to_string().into())).await.map_err(|e| e.to_string())?;
    }
    Ok(())
}

async fn handle<R: Runtime>(app: &AppHandle<R>, cmd: &str, args: &Value) -> Result<Value, String> {
    let tab = || args["tab"].as_str().map(String::from).ok_or_else(|| "scheda mancante".to_string());
    match cmd {
        "tabs" => {
            let views = app.state::<browser_view::Views>();
            let shown = views.shown.lock().unwrap().clone();
            let tabs: Vec<String> = app
                .webviews()
                .keys()
                .filter_map(|l| l.strip_prefix("page-").map(String::from))
                .collect();
            let loading: Vec<String> = browser_view::LOADING.lock().unwrap().iter().cloned().collect();
            Ok(json!({"shown": shown, "tabs": tabs, "loading": loading}))
        }
        "cdp" => {
            let method = args["method"].as_str().unwrap_or("");
            if !CDP_ALLOWED.contains(&method) {
                return Err(format!("metodo non consentito: {method}"));
            }
            let params = if args["params"].is_null() { json!({}) } else { args["params"].clone() };
            browser_view::cdp(app, &tab()?, method, &params).await
        }
        "navigate" => {
            let url = args["url"].as_str().ok_or("indirizzo mancante")?;
            browser_view::navigate_tab(app, &tab()?, url)?;
            Ok(Value::Null)
        }
        "go" => {
            browser_view::go_tab(app, &tab()?, args["action"].as_str().unwrap_or(""))?;
            Ok(Value::Null)
        }
        "open" => {
            // L'interfaccia apre il pannello del browser e carica l'indirizzo nella scheda attiva (o in una nuova).
            let url = args["url"].as_str().ok_or("indirizzo mancante")?;
            app.emit_to("main", "lumen-agent", json!({"kind": "open", "url": url, "newTab": args["newTab"].as_bool().unwrap_or(false)}))
                .map_err(|e| e.to_string())?;
            Ok(Value::Null)
        }
        _ => Err(format!("comando sconosciuto: {cmd}")),
    }
}
