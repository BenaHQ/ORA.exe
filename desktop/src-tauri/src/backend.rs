//! Backend Python di Lumen: riconoscerlo senza inviare segreti, avviarlo se serve, chiuderlo solo se è nostro.
//!
//! Riconoscimento di un backend già attivo:
//!  1. si legge DATA_DIR/run/backend.json (pid, porta, token), scritto dal backend all'avvio;
//!  2. dal sistema si ricava il processo in ascolto sulla porta: deve essere quel pid ed essere python;
//!  3. si invia solo un nonce casuale e si verifica HMAC(token, nonce). Il token non lascia mai la shell.
//! Se la porta è occupata da altro, il backend si avvia su una porta libera (--port).

use hmac::{Hmac, Mac};
use serde::Deserialize;
use sha2::Sha256;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

/// Dove stanno sorgenti, interfaccia, dati e Python. Due modalità:
///  - sviluppo: l'exe sta dentro il repo (o c'è LUMEN_ROOT); dati in repo/data, venv preparato da start.ps1;
///  - installata: sorgenti, interfaccia e Python con le librerie (runtime/python) nelle risorse dell'app,
///    tutto ciò che si scrive in %LOCALAPPDATA%\<identifier> (dati, log), che il disinstallatore sa eliminare.
///    Nessun download e nessun servizio esterno all'avvio: l'app funziona così com'è su qualsiasi PC.
#[derive(Clone)]
pub struct Paths {
    /// Cartella che contiene il pacchetto `lumen` (cartella di lavoro del backend).
    pub backend_dir: PathBuf,
    pub static_dir: PathBuf,
    pub data: PathBuf,
    pub python: PathBuf,
    pub logs: PathBuf,
    /// true per l'app installata, false per il repo.
    pub installed: bool,
}

fn is_source(dir: &Path) -> bool {
    dir.join("backend").join("lumen").join("main.py").is_file()
}

impl Paths {
    pub fn discover(resources: Option<PathBuf>, local_data: Option<PathBuf>) -> Result<Paths, String> {
        let exe = std::env::current_exe().map_err(|e| e.to_string())?;
        // Il repo vero ha anche la shell: target/release contiene solo la copia delle risorse dell'installer.
        let is_repo = |d: &Path| is_source(d) && d.join("desktop").join("src-tauri").join("tauri.conf.json").is_file();
        let repo = std::env::var_os("LUMEN_ROOT")
            .map(PathBuf::from)
            .or_else(|| exe.ancestors().find(|d| is_repo(d)).map(Path::to_path_buf));
        if let Some(root) = repo {
            let data = std::env::var_os("LUMEN_DATA").map(PathBuf::from).unwrap_or_else(|| root.join("data"));
            let app_dir = PathBuf::from(std::env::var_os("LOCALAPPDATA").unwrap_or_default()).join("LumenStudio");
            let python = std::env::var_os("LUMEN_PYTHON")
                .map(PathBuf::from)
                .unwrap_or_else(|| app_dir.join("venv").join("Scripts").join("python.exe"));
            return Ok(Paths {
                backend_dir: root.join("backend"),
                static_dir: root.join("frontend").join("dist"),
                data,
                python,
                logs: app_dir,
                installed: false,
            });
        }
        let res = resources.filter(|r| is_source(r)).ok_or("File di Lumen non trovati: reinstalla l'app.")?;
        let local = local_data.ok_or("Cartella dei dati dell'app non disponibile.")?;
        Ok(Paths {
            backend_dir: res.join("backend"),
            static_dir: res.join("frontend").join("dist"),
            data: std::env::var_os("LUMEN_DATA").map(PathBuf::from).unwrap_or_else(|| local.join("data")),
            python: res.join("runtime").join("python").join("python.exe"),
            logs: local.join("logs"),
            installed: true,
        })
    }

    pub fn server_log(&self) -> PathBuf {
        self.logs.join("server.log")
    }
}

#[derive(Deserialize, Clone)]
struct RunFile {
    pid: u32,
    port: u16,
    token: String,
}

pub struct Backend {
    pub port: u16,
    pub pid: u32,
    token: String,
    /// Deciso una volta sola all'avvio: true solo se il backend l'ha avviato questa shell.
    pub spawned: bool,
    child: Option<Child>,
}

fn random_hex(n: usize) -> String {
    let mut b = vec![0u8; n];
    getrandom::getrandom(&mut b).expect("generatore casuale");
    hex::encode(b)
}

pub fn sign(token: &str, purpose: &str, nonce: &str) -> String {
    let mut mac = Hmac::<Sha256>::new_from_slice(token.as_bytes()).expect("hmac");
    mac.update(format!("{purpose}:{nonce}").as_bytes());
    hex::encode(mac.finalize().into_bytes())
}

/// Richiesta HTTP minima verso il backend locale.
pub fn http(port: u16, method: &str, path: &str, body: Option<&str>, timeout: Duration) -> Result<(u16, String), String> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut s = TcpStream::connect_timeout(&addr, Duration::from_secs(3)).map_err(|e| e.to_string())?;
    s.set_read_timeout(Some(timeout)).ok();
    let body = body.unwrap_or("");
    let req = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    s.write_all(req.as_bytes()).map_err(|e| e.to_string())?;
    let mut raw = Vec::new();
    s.read_to_end(&mut raw).map_err(|e| e.to_string())?;
    let text = String::from_utf8_lossy(&raw).to_string();
    let status = text.split(' ').nth(1).and_then(|c| c.parse().ok()).ok_or("risposta non valida")?;
    let body = text.split_once("\r\n\r\n").map(|(_, b)| b.to_string()).unwrap_or_default();
    // il backend risponde con Content-Length (niente chunked per JSON piccoli)
    Ok((status, body))
}

fn read_run_file(data: &Path) -> Option<RunFile> {
    serde_json::from_str(&std::fs::read_to_string(data.join("run").join("backend.json")).ok()?).ok()
}

#[cfg(windows)]
pub fn port_owner(port: u16) -> Option<u32> {
    use windows_sys::Win32::NetworkManagement::IpHelper::{GetExtendedTcpTable, MIB_TCPTABLE_OWNER_PID, TCP_TABLE_OWNER_PID_LISTENER};
    use windows_sys::Win32::Networking::WinSock::AF_INET;
    let mut size: u32 = 0;
    unsafe {
        GetExtendedTcpTable(std::ptr::null_mut(), &mut size, 0, AF_INET as u32, TCP_TABLE_OWNER_PID_LISTENER, 0);
        let mut buf = vec![0u8; size as usize + 1024];
        size = buf.len() as u32;
        if GetExtendedTcpTable(buf.as_mut_ptr().cast(), &mut size, 0, AF_INET as u32, TCP_TABLE_OWNER_PID_LISTENER, 0) != 0 {
            return None;
        }
        let table = &*(buf.as_ptr() as *const MIB_TCPTABLE_OWNER_PID);
        let rows = std::slice::from_raw_parts(table.table.as_ptr(), table.dwNumEntries as usize);
        rows.iter()
            .find(|r| u16::from_be((r.dwLocalPort & 0xffff) as u16) == port && (r.dwLocalAddr == 0 || r.dwLocalAddr == u32::from_ne_bytes([127, 0, 0, 1])))
            .map(|r| r.dwOwningPid)
    }
}

#[cfg(windows)]
fn process_image(pid: u32) -> Option<PathBuf> {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::System::Threading::{OpenProcess, QueryFullProcessImageNameW, PROCESS_QUERY_LIMITED_INFORMATION};
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h.is_null() {
            return None;
        }
        let mut buf = [0u16; 1024];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut len);
        CloseHandle(h);
        (ok != 0).then(|| PathBuf::from(String::from_utf16_lossy(&buf[..len as usize])))
    }
}

/// Il processo in ascolto sulla porta è il backend descritto dal file? Nessun segreto inviato.
fn verify(info: &RunFile) -> bool {
    if port_owner(info.port) != Some(info.pid) {
        return false;
    }
    let is_python = process_image(info.pid)
        .and_then(|p| p.file_name().map(|n| n.to_string_lossy().to_ascii_lowercase()))
        .is_some_and(|n| n.starts_with("python") && n.ends_with(".exe"));
    if !is_python {
        return false;
    }
    let nonce = random_hex(24);
    let Ok((200, body)) = http(info.port, "GET", &format!("/api/app/identity?nonce={nonce}"), None, Duration::from_secs(5)) else {
        return false;
    };
    let reply: serde_json::Value = serde_json::from_str(&body).unwrap_or_default();
    reply["pid"].as_u64() == Some(info.pid as u64) && reply["proof"].as_str() == Some(sign(&info.token, "identity", &nonce).as_str())
}

fn port_free(port: u16) -> bool {
    TcpListener::bind(("127.0.0.1", port)).is_ok() && port_owner(port).is_none()
}

fn free_port() -> u16 {
    TcpListener::bind(("127.0.0.1", 0)).and_then(|l| l.local_addr()).map(|a| a.port()).unwrap_or(18890)
}

pub fn ensure(paths: &Paths, preferred: u16) -> Result<Backend, String> {
    if let Some(info) = read_run_file(&paths.data) {
        if verify(&info) {
            return Ok(Backend { port: info.port, pid: info.pid, token: info.token, spawned: false, child: None });
        }
    }
    let port = if port_free(preferred) { preferred } else { free_port() };
    if !paths.python.is_file() {
        return Err(if paths.installed {
            format!("Python di Lumen non trovato in {}: reinstalla l'app.", paths.python.display())
        } else {
            format!("Python di Lumen non trovato in {}: esegui start.ps1 una volta.", paths.python.display())
        });
    }
    let _ = std::fs::create_dir_all(&paths.logs);
    let log_path = paths.server_log();
    let log = std::fs::File::create(&log_path).map_err(|e| e.to_string())?;
    let mut cmd = Command::new(&paths.python);
    cmd.args(["-m", "lumen.main", "--port", &port.to_string()])
        .current_dir(&paths.backend_dir)
        .env("LUMEN_DATA", &paths.data)
        .env("LUMEN_STATIC", &paths.static_dir)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::from(log));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = cmd.spawn().map_err(|e| format!("Avvio del backend non riuscito: {e}"))?;
    let started = Instant::now();
    while started.elapsed() < Duration::from_secs(120) {
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!("Il backend si è chiuso subito ({status}): vedi {}", log_path.display()));
        }
        if let Some(info) = read_run_file(&paths.data) {
            if info.port == port && verify(&info) {
                return Ok(Backend { port, pid: info.pid, token: info.token, spawned: true, child: Some(child) });
            }
        }
        std::thread::sleep(Duration::from_millis(300));
    }
    let _ = kill_tree(child.id());
    Err("Il backend non ha risposto entro 2 minuti.".into())
}

fn kill_tree(pid: u32) -> std::io::Result<()> {
    let mut cmd = Command::new("taskkill");
    cmd.args(["/PID", &pid.to_string(), "/T", "/F"]).stdout(Stdio::null()).stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    cmd.status().map(|_| ())
}

impl Backend {
    /// Porta e token per il canale shell-backend (il token resta nella shell: serve solo a firmare).
    pub fn link_credentials(&self) -> (u16, String) {
        (self.port, self.token.clone())
    }

    /// Chiusura all'uscita dalla shell. Un backend non avviato da noi resta attivo con il modello caricato.
    pub fn shutdown(mut self) {
        if !self.spawned {
            return;
        }
        let _ = http(self.port, "POST", "/api/engine/unload", Some("{}"), Duration::from_secs(90));
        if let Ok((200, body)) = http(self.port, "GET", "/api/app/shutdown-nonce", None, Duration::from_secs(5)) {
            let nonce = serde_json::from_str::<serde_json::Value>(&body).ok().and_then(|v| v["nonce"].as_str().map(String::from));
            if let Some(nonce) = nonce {
                let proof = sign(&self.token, "shutdown", &nonce);
                let _ = http(self.port, "POST", "/api/app/shutdown", Some(&format!("{{\"nonce\":\"{nonce}\",\"proof\":\"{proof}\"}}")), Duration::from_secs(5));
            }
        }
        // Si aspetta l'uscita del processo, non solo la porta libera: dopo aver chiuso il socket Python deve
        // ancora fermare l'engine e fare la pulizia (atexit, file di identità). Solo dopo 10 s si forza.
        let started = Instant::now();
        let mut child = self.child.take();
        while started.elapsed() < Duration::from_secs(10) {
            let gone = match child.as_mut() {
                Some(c) => !matches!(c.try_wait(), Ok(None)),
                None => port_owner(self.port) != Some(self.pid),
            };
            if gone {
                break;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
        if port_owner(self.port) == Some(self.pid) {
            let _ = kill_tree(self.pid);
        }
        if let Some(mut c) = child {
            if matches!(c.try_wait(), Ok(None)) {
                let _ = kill_tree(c.id());
            }
            let _ = c.wait();
        }
    }
}
