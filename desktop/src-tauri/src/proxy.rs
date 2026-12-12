//! Proxy locale per le pagine del browser: risolve i nomi da sé, rifiuta le risposte locali o private
//! e si collega all'indirizzo controllato (così un DNS che cambia risposta non porta alla rete locale).
//! Copre navigazioni, redirect, sotto-risorse, fetch/XHR e WebSocket: WebView2 invia tutto qui,
//! anche il loopback (--proxy-bypass-list=<-loopback>). Non registra URL: solo contatori.

use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::OnceLock;
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

const MAX_HEAD: usize = 32 * 1024;
const CONNECT_TIMEOUT: Duration = Duration::from_secs(15);

pub static BLOCKED: AtomicU64 = AtomicU64::new(0);
pub static ALLOWED: AtomicU64 = AtomicU64::new(0);
static PORT: OnceLock<u16> = OnceLock::new();
static TEST_ORIGIN: OnceLock<Option<(String, u16)>> = OnceLock::new();

/// Unica origine locale ammessa, solo nelle prove: LUMEN_BROWSER_TEST_ORIGIN=http://127.0.0.1:<porta>.
fn test_origin() -> &'static Option<(String, u16)> {
    TEST_ORIGIN.get_or_init(|| {
        let raw = std::env::var("LUMEN_BROWSER_TEST_ORIGIN").ok()?;
        let u = url::Url::parse(raw.trim()).ok()?;
        if u.scheme() != "http" {
            return None;
        }
        Some((u.host_str()?.to_ascii_lowercase(), u.port_or_known_default()?))
    })
}

pub fn port() -> Option<u16> {
    PORT.get().copied()
}

pub async fn start() -> Result<u16, String> {
    if let Some(p) = PORT.get() {
        return Ok(*p);
    }
    let listener = TcpListener::bind(("127.0.0.1", 0)).await.map_err(|e| e.to_string())?;
    let port = listener.local_addr().map_err(|e| e.to_string())?.port();
    let _ = PORT.set(port);
    tauri::async_runtime::spawn(async move {
        loop {
            if let Ok((client, _)) = listener.accept().await {
                tauri::async_runtime::spawn(serve(client));
            }
        }
    });
    Ok(port)
}

pub fn is_public(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => public_v4(v4),
        IpAddr::V6(v6) => {
            if let Some(v4) = v6.to_ipv4_mapped() {
                return public_v4(v4);
            }
            let s = v6.segments();
            !(v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                || (s[0] & 0xfe00) == 0xfc00 // fc00::/7 unique local
                || (s[0] & 0xffc0) == 0xfe80 // fe80::/10 link-local
                || (s[0] & 0xffc0) == 0xfec0 // fec0::/10 site-local
                || (s[0] == 0 && s[1] == 0 && s[2] == 0 && s[3] == 0 && s[4] == 0) // ::/80 (compatibili, NAT64 locale)
                || (s[0] == 0x2001 && s[1] == 0x0db8)) // documentazione
        }
    }
}

fn public_v4(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    !(ip.is_loopback()
        || ip.is_private()
        || ip.is_link_local()
        || ip.is_broadcast()
        || ip.is_unspecified()
        || ip.is_multicast()
        || ip.is_documentation()
        || o[0] == 0
        || (o[0] == 100 && (o[1] & 0xc0) == 64) // 100.64/10 CGNAT
        || (o[0] == 192 && o[1] == 0 && o[2] == 0) // 192.0.0/24
        || (o[0] == 198 && (o[1] & 0xfe) == 18) // 198.18/15 benchmark
        || o[0] >= 240)
}

/// Indirizzi a cui collegarsi, o None se la destinazione è locale/privata.
async fn resolve(host: &str, port: u16) -> Option<Vec<SocketAddr>> {
    let host = host.trim_start_matches('[').trim_end_matches(']').to_ascii_lowercase();
    if let Some((h, p)) = test_origin() {
        if *h == host && *p == port {
            if let Ok(ip) = host.parse::<IpAddr>() {
                return Some(vec![SocketAddr::new(ip, port)]);
            }
        }
    }
    if let Ok(ip) = host.parse::<IpAddr>() {
        return is_public(ip).then(|| vec![SocketAddr::new(ip, port)]);
    }
    if host == "localhost" || host.ends_with(".localhost") || host.ends_with(".local") || !host.contains('.') {
        return None;
    }
    let answers: Vec<SocketAddr> = tokio::net::lookup_host((host.as_str(), port)).await.ok()?.collect();
    // Basta una risposta privata per rifiutare: un nome che mescola pubblico e privato è sospetto.
    if answers.is_empty() || answers.iter().any(|a| !is_public(a.ip())) {
        return None;
    }
    Some(answers)
}

async fn dial(addrs: &[SocketAddr]) -> Option<TcpStream> {
    for a in addrs {
        if let Ok(Ok(s)) = tokio::time::timeout(CONNECT_TIMEOUT, TcpStream::connect(a)).await {
            let _ = s.set_nodelay(true);
            return Some(s);
        }
    }
    None
}

async fn refuse(client: &mut TcpStream, status: &str) {
    BLOCKED.fetch_add(1, Ordering::Relaxed);
    let body = "Lumen: destinazione locale o privata bloccata";
    let reply = format!(
        "HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let _ = client.write_all(reply.as_bytes()).await;
}

fn split_host_port(authority: &str, default: u16) -> Option<(String, u16)> {
    if let Some(rest) = authority.strip_prefix('[') {
        let (h, after) = rest.split_once(']')?;
        let port = after.strip_prefix(':').map(|p| p.parse().ok()).unwrap_or(Some(default))?;
        return Some((h.to_string(), port));
    }
    match authority.rsplit_once(':') {
        Some((h, p)) if !h.contains(':') => Some((h.to_string(), p.parse().ok()?)),
        _ => Some((authority.to_string(), default)),
    }
}

async fn serve(mut client: TcpStream) {
    let _ = client.set_nodelay(true);
    let mut buf = Vec::with_capacity(4096);
    let head_end = loop {
        let mut chunk = [0u8; 4096];
        let n = match client.read(&mut chunk).await {
            Ok(0) | Err(_) => return,
            Ok(n) => n,
        };
        buf.extend_from_slice(&chunk[..n]);
        if let Some(i) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break i + 4;
        }
        if buf.len() > MAX_HEAD {
            return refuse(&mut client, "431 Request Header Fields Too Large").await;
        }
    };
    let head = String::from_utf8_lossy(&buf[..head_end]).to_string();
    let rest = buf[head_end..].to_vec();
    let mut lines = head.split("\r\n");
    let request_line = lines.next().unwrap_or_default();
    let mut parts = request_line.split(' ');
    let (method, target, version) = (parts.next().unwrap_or(""), parts.next().unwrap_or(""), parts.next().unwrap_or("HTTP/1.1"));

    if method.eq_ignore_ascii_case("CONNECT") {
        let Some((host, port)) = split_host_port(target, 443) else { return refuse(&mut client, "400 Bad Request").await };
        let Some(addrs) = resolve(&host, port).await else { return refuse(&mut client, "403 Forbidden").await };
        let Some(mut upstream) = dial(&addrs).await else { return refuse(&mut client, "502 Bad Gateway").await };
        ALLOWED.fetch_add(1, Ordering::Relaxed);
        if client.write_all(b"HTTP/1.1 200 Connection Established\r\n\r\n").await.is_err() {
            return;
        }
        if !rest.is_empty() && upstream.write_all(&rest).await.is_err() {
            return;
        }
        let _ = tokio::io::copy_bidirectional(&mut client, &mut upstream).await;
        return;
    }

    // Richiesta HTTP in chiaro in forma assoluta (http:// e ws://)
    let Ok(u) = url::Url::parse(target) else { return refuse(&mut client, "400 Bad Request").await };
    if u.scheme() != "http" && u.scheme() != "ws" {
        return refuse(&mut client, "400 Bad Request").await;
    }
    let (Some(host), Some(port)) = (u.host_str(), u.port_or_known_default()) else {
        return refuse(&mut client, "400 Bad Request").await;
    };
    let Some(addrs) = resolve(host, port).await else { return refuse(&mut client, "403 Forbidden").await };
    let Some(mut upstream) = dial(&addrs).await else { return refuse(&mut client, "502 Bad Gateway").await };
    ALLOWED.fetch_add(1, Ordering::Relaxed);
    let mut path = u.path().to_string();
    if let Some(q) = u.query() {
        path.push('?');
        path.push_str(q);
    }
    let mut out = format!("{method} {path} {version}\r\n");
    let mut upgrade = false;
    let headers: Vec<&str> = lines.filter(|l| !l.is_empty()).collect();
    for h in &headers {
        let name = h.split(':').next().unwrap_or("").trim().to_ascii_lowercase();
        if name == "upgrade" {
            upgrade = true;
        }
    }
    for h in headers {
        let name = h.split(':').next().unwrap_or("").trim().to_ascii_lowercase();
        if name.starts_with("proxy-") || (!upgrade && name == "connection") || (!upgrade && name == "keep-alive") {
            continue;
        }
        out.push_str(h);
        out.push_str("\r\n");
    }
    // Una richiesta per connessione: la connessione successiva può andare verso un altro host.
    if !upgrade {
        out.push_str("Connection: close\r\n");
    }
    out.push_str("\r\n");
    if upstream.write_all(out.as_bytes()).await.is_err() || (!rest.is_empty() && upstream.write_all(&rest).await.is_err()) {
        return;
    }
    let _ = tokio::io::copy_bidirectional(&mut client, &mut upstream).await;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn private_ranges_are_refused() {
        for ip in ["127.0.0.1", "10.0.0.1", "172.16.5.4", "192.168.1.1", "169.254.1.1", "100.64.0.1", "0.0.0.0",
                   "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "224.0.0.1", "255.255.255.255"] {
            assert!(!is_public(ip.parse().unwrap()), "{ip}");
        }
        for ip in ["1.1.1.1", "8.8.8.8", "2606:4700:4700::1111"] {
            assert!(is_public(ip.parse().unwrap()), "{ip}");
        }
    }

    #[test]
    fn authority_parsing() {
        assert_eq!(split_host_port("example.com:443", 443), Some(("example.com".into(), 443)));
        assert_eq!(split_host_port("[::1]:8080", 443), Some(("::1".into(), 8080)));
        assert_eq!(split_host_port("example.com", 80), Some(("example.com".into(), 80)));
    }
}
