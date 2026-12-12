"""Ricerca, lettura controllata e metadati delle fonti web."""
from __future__ import annotations

import asyncio
import html
import io
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .config import load_settings
from .engines import CREATE_NO_WINDOW
from .evidence import Evidence

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
MAX_BODY = 8 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_RESULTS = 10
REDIRECT_CODES = {301, 302, 303, 307, 308}
REGIONS = {"it-it": ("IT", "it"), "us-en": ("US", "en"), "uk-en": ("GB", "en"),
           "de-de": ("DE", "de"), "fr-fr": ("FR", "fr"), "es-es": ("ES", "es")}
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0 Safari/537.36",
    "Accept": "text/html, text/plain, application/pdf, application/json;q=0.9,*/*;q=0.5",
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
    "Accept-Encoding": "identity",
}


class SearchSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: Literal["ddgs", "brave"] = "ddgs"
    region: Literal["it-it", "us-en", "uk-en", "de-de", "fr-fr", "es-es"] = "it-it"
    max_results: int = Field(default=6, ge=1, le=MAX_RESULTS)
    brave_key_env: str = Field(default="BRAVE_SEARCH_API_KEY", max_length=120, pattern=r"^[a-zA-Z_][a-zA-Z_0-9]*$")


def settings() -> SearchSettings:
    config = dict(load_settings().get("search") or {})
    if config.get("provider") == "duckduckgo":
        config["provider"] = "ddgs"  # le versioni precedenti usavano DDGS automatico
    return SearchSettings.model_validate(config)


def clean_text(value: str, limit: int) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", str(value))).split())[:limit]


def http_url(value: str) -> httpx.URL:
    url = httpx.URL(value.strip())
    if url.scheme not in ("https", "http") or not url.host or url.userinfo:
        raise ValueError("Indica un indirizzo HTTP o HTTPS senza credenziali.")
    return url.copy_with(fragment=None)


def _ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return None
    return (addr.ipv4_mapped or addr) if isinstance(addr, ipaddress.IPv6Address) else addr


def _public(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return addr.is_global and not addr.is_multicast and not addr.is_reserved


def private_target(value: str) -> bool:
    try:
        host = http_url(value).host.lower().rstrip(".")
    except (ValueError, httpx.InvalidURL):
        return False
    addr = _ip(host)
    if addr is not None:
        return not _public(addr)
    return "." not in host or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa"))


def source(url: httpx.URL, *, title: str, snippet: str, kind: str) -> dict:
    return {"url": str(url), "title": clean_text(title, 240) or url.host, "snippet": clean_text(snippet, 420), "kind": kind}


async def _search_brave(query: str, config: SearchSettings, count: int, period: str) -> list[dict]:
    token = os.environ.get(config.brave_key_env, "").strip()
    if not token or any(ord(char) < 33 or ord(char) > 126 for char in token):
        raise ValueError(f"Imposta una chiave Brave valida nella variabile {config.brave_key_env} e riavvia Lumen.")
    country, lang = REGIONS[config.region]
    params = {"q": query, "count": count, "country": country, "search_lang": lang,
              "text_decorations": "false", "result_filter": "web"}
    if period:
        params["freshness"] = {"d": "pd", "w": "pw", "m": "pm", "y": "py"}[period]
    async with httpx.AsyncClient(timeout=20) as client:
        reply = await client.get(BRAVE_URL, params=params, headers={"X-Subscription-Token": token})
        if not reply.is_success:
            raise RuntimeError(f"Brave Search ha restituito HTTP {reply.status_code}.")
        return (reply.json().get("web") or {}).get("results") or []


def _search_ddgs(query: str, config: SearchSettings, count: int, period: str) -> list[dict]:
    params = {"query": query, "max_results": count, "region": config.region, "timelimit": period or None}
    worker = os.path.join(os.path.dirname(__file__), "web_search_worker.py")
    try:
        result = subprocess.run(
            [sys.executable, "-B", worker], input=json.dumps(params).encode("utf-8"),
            capture_output=True, timeout=40, creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("La ricerca ha superato il limite di attesa. Riprova, oppure apri direttamente un indirizzo noto.") from e
    if result.returncode == 3:
        raise RuntimeError("I motori di ricerca hanno limitato le richieste: aspetta un minuto, "
                           "oppure leggi direttamente un indirizzo noto con fetch_url.")
    if result.returncode:
        raise RuntimeError("La ricerca è temporaneamente indisponibile. Riprova tra poco.")
    return json.loads(result.stdout)


async def search(query: str, max_results: int | None = None, period: str = "") -> Evidence:
    query = query.strip()
    if not query or len(query) > 400:
        raise ValueError("La ricerca deve contenere da 1 a 400 caratteri.")
    if period not in ("", "d", "w", "m", "y"):
        raise ValueError("Periodo di ricerca non valido.")
    config = settings()
    count = min(max(int(max_results if max_results is not None else config.max_results), 1), MAX_RESULTS)
    rows = (await _search_brave(query, config, count, period) if config.provider == "brave"
            else await asyncio.to_thread(_search_ddgs, query, config, count, period))
    context = {"provider": config.provider, "region": config.region, "period": period}
    sources = {}
    for row in rows:
        try:
            url = http_url(row.get("url") or row.get("href") or "")
        except (ValueError, httpx.InvalidURL):
            continue
        if private_target(str(url)):
            continue
        sources.setdefault(str(url), source(url, title=row.get("title") or "", snippet=row.get("description") or row.get("body") or "", kind="search"))
        if len(sources) >= count:
            break
    if not sources:
        return Evidence("Nessun risultato per questa ricerca.", [], source_context=context)
    output = "\n\n".join(f"[{i}] {s['title']}\n{s['url']}\n{s['snippet']}" for i, s in enumerate(sources.values(), 1))
    return Evidence(output, list(sources.values()), source_context=context)


async def _resolve(url: httpx.URL, allow_private: bool) -> list[str]:
    if not allow_private and private_target(str(url)):
        raise PermissionError("Il collegamento porta a un indirizzo locale che richiede approvazione.")
    port = url.port or (443 if url.scheme == "https" else 80)
    try:
        answers = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(url.host, port, type=socket.SOCK_STREAM), timeout=8,
        )
    except (OSError, TimeoutError) as e:
        raise RuntimeError(f"Impossibile risolvere {url.host}.") from e
    if not answers:
        raise RuntimeError(f"Impossibile risolvere {url.host}.")
    addresses = list(dict.fromkeys(a[4][0] for a in answers))
    parsed = [_ip(value) for value in addresses]
    if not allow_private and any(addr is None or not _public(addr) for addr in parsed):
        raise PermissionError("Il nome del sito risolve a un indirizzo non pubblico.")
    return addresses[:4]


@dataclass(frozen=True)
class Download:
    status: int
    content_type: str
    body: bytes
    location: str = ""


async def _http_download(url: httpx.URL, address: str) -> Download:
    # L'IP controllato è usato anche per la connessione; Host e SNI conservano il nome del sito.
    async with httpx.AsyncClient(timeout=httpx.Timeout(20, connect=8), trust_env=False) as client:
        async with client.stream(
            "GET", url.copy_with(host=address), headers={**HEADERS, "Host": url.netloc.decode("ascii")},
            extensions={"sni_hostname": url.host},
        ) as reply:
            status = reply.status_code
            ctype = reply.headers.get("content-type", "")
            if status < 200 or status >= 300:
                return Download(status, ctype, b"", reply.headers.get("location", ""))
            length = reply.headers.get("content-length", "")
            if length.isdigit() and int(length) > MAX_BODY:
                raise ValueError("La pagina supera il limite di 8 MB.")
            data = bytearray()
            async for chunk in reply.aiter_bytes(65536):
                data.extend(chunk)
                if len(data) > MAX_BODY:
                    raise ValueError("La pagina supera il limite di 8 MB.")
            return Download(status, ctype, bytes(data))


def _curl_download(curl: str, url: httpx.URL, address: str) -> Download:
    addr = f"[{address}]" if ":" in address else address
    port = url.port or (443 if url.scheme == "https" else 80)
    host = url.raw_host.decode("ascii")
    argv = [curl, "-q", "--silent", "--show-error", "--max-time", "22", "--max-filesize", str(MAX_BODY),
            "--proto", "=http,https", "--noproxy", "*", "--write-out", "\n%{json}"]
    if _ip(url.host) is None:
        argv += ["--resolve", f"{host}:{port}:{addr}"]
    for name, value in HEADERS.items():
        argv += ["--header", f"{name}: {value}"]
    r = subprocess.run([*argv, "--", str(url)], capture_output=True, timeout=25, creationflags=CREATE_NO_WINDOW)
    if r.returncode == 63:
        raise ValueError("La pagina supera il limite di 8 MB.")
    if r.returncode != 0:
        raise RuntimeError("Il sito ha rifiutato il download.")
    body, _, meta = r.stdout.rpartition(b"\n")
    if len(body) > MAX_BODY:
        raise ValueError("La pagina supera il limite di 8 MB.")
    info = json.loads(meta)
    return Download(info["response_code"], info.get("content_type") or "", body, info.get("redirect_url") or "")


BOT_MARKERS = (b"cf-chl", b"cf_chl", b"challenge-form", b"challenge-platform", b"just a moment...", b"attention required! | cloudflare",
               b"captcha-delivery.com", b"datadome", b"g-recaptcha", b"h-captcha", b"hcaptcha.com",
               b"/sorry/index", b"unusual traffic", b"are you a robot", b"verify you are human", b"anomaly-modal")


def bot_check(doc: Download) -> bool:
    """Pagina di verifica anti-bot (Cloudflare, DataDome, reCAPTCHA, hCaptcha, Google, DuckDuckGo)."""
    if doc.status not in (200, 202, 403, 429, 503) or len(doc.body) > 400_000:
        return False
    head = doc.body[:200_000].lower()
    if doc.status != 200:
        return any(marker in head for marker in BOT_MARKERS)
    # Con HTTP 200 solo le pagine-sfida vere e brevi: un modulo di contatto con reCAPTCHA non conta.
    return len(head) < 60_000 and any(m in head for m in (b"cf-chl", b"cf_chl", b"challenge-form", b"challenge-platform", b"just a moment...",
                                                          b"captcha-delivery.com", b"/sorry/index", b"anomaly-modal"))


def _extract(doc: Download, url: httpx.URL) -> tuple[str, str]:
    ctype = doc.content_type.lower()
    if "application/pdf" in ctype or doc.body.startswith(b"%PDF-"):
        from pypdf import PdfReader
        pdf = PdfReader(io.BytesIO(doc.body))
        title = str((pdf.metadata or {}).get("/Title") or "")
        pages = []
        for i, page in enumerate(pdf.pages[:20], 1):
            text = (page.extract_text() or "").strip()
            if text:
                pages.append(f"[pagina {i}]\n{text}")
            if sum(map(len, pages)) >= 12000:
                break
        return title, "\n\n".join(pages)
    if "html" in ctype or (not ctype and doc.body.lstrip().startswith(b"<")):
        import trafilatura
        info = trafilatura.bare_extraction(doc.body, url=str(url), with_metadata=True,
                                           include_comments=False, include_links=False, include_tables=True)
        if info and info.text:
            return info.title or "", info.text
        from lxml import html as lxml_html
        tree = lxml_html.fromstring(doc.body)
        for node in tree.xpath("//script|//style|//noscript"):
            node.drop_tree()
        return tree.findtext(".//title") or "", tree.text_content().strip()
    if ctype.startswith("text/") or any(marker in ctype for marker in ("json", "xml")):
        return "", httpx.Response(200, content=doc.body, headers={"Content-Type": doc.content_type}).text.strip()
    raise ValueError("Tipo di file non leggibile. Il lettore supporta pagine HTML, testo e PDF.")


async def fetch(value: str, *, allow_private: bool = False) -> Evidence:
    start = url = http_url(value)
    for _ in range(MAX_REDIRECTS + 1):
        private = allow_private and (url.scheme, url.host, url.port) == (start.scheme, start.host, start.port)
        addresses = await _resolve(url, private)
        for address in addresses:
            try:
                doc = await _http_download(url, address)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
        else:
            raise RuntimeError(f"Impossibile connettersi a {url.host}.")
        if doc.status in (403, 429, 503):
            curl = shutil.which("curl.exe") or shutil.which("curl")
            if curl:
                doc = await asyncio.to_thread(_curl_download, curl, url, address)
        if doc.status in REDIRECT_CODES and doc.location:
            url = http_url(str(url.join(doc.location)))
            continue
        if not 200 <= doc.status < 300 or bot_check(doc):
            if bot_check(doc):
                # Come Unsloth: non si riprova e non si aggira, si cambia fonte o si passa all'utente.
                raise RuntimeError("Il sito mostra una verifica anti-bot: riprovare non serve. Usa un'altra fonte, "
                                   "oppure apri la pagina con browser_open e chiedi all'utente di completare la verifica nel pannello.")
            raise RuntimeError(f"Il sito ha restituito HTTP {doc.status}.")
        title, text = await asyncio.to_thread(_extract, doc, url)
        if not text.strip():
            raise ValueError("Nessun testo leggibile nella pagina.")
        head = source(url, title=title, snippet=text[:1000], kind="read")
        excerpt = text[:12000]
        if len(text) > len(excerpt):
            excerpt += "\n…[contenuto troncato]"
        return Evidence(f"{head['title']}\nFonte: {head['url']}\n\n{excerpt}", [head],
                        source_context={"requested_url": str(start)})
    raise ValueError("Il collegamento ha troppi reindirizzamenti.")
