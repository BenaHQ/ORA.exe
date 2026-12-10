"""Browser integrato pilotabile dal modello (Playwright + Chrome/Edge di sistema, profilo separato).

Una sola scheda, visibile dal vivo nel pannello (screencast CDP) e controllabile anche dall'utente.
Apre solo siti pubblici http/https; password, pagamenti e caricamenti di file restano all'utente.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import re
import time
from pathlib import Path

from . import browser_policy, db, web_tools
from .config import DATA_DIR

CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
]
VIEWPORT = {"width": 1280, "height": 800}
DOWNLOADS_DIR = DATA_DIR / "downloads"
DOWNLOAD_TIMEOUT = 120

# Campo che il modello non deve mai compilare: password, codici, dati di pagamento, caricamento file.
SENSITIVE_JS = r"""
(el) => {
  const t = (el.getAttribute('type') || '').toLowerCase();
  const ac = (el.getAttribute('autocomplete') || '').toLowerCase();
  const name = ((el.getAttribute('name') || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('aria-label') || '')).toLowerCase();
  return t === 'password' || t === 'file' || ac.startsWith('cc-') || / cc-/.test(' ' + ac) ||
    ['one-time-code', 'current-password', 'new-password'].some(v => ac.includes(v)) ||
    /(card.?num|cardnumber|cvv|cvc|csc|iban|security.?code|numero.?carta|expir|scadenza)/.test(name);
}
"""

# Rilevatore delle verifiche anti-bot, condiviso con la vista nativa (challenge.js).
CHALLENGE_JS = "\n".join(line for line in (Path(__file__).with_name("challenge.js")).read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith("//"))
ALARM = ("interstitial", "blocking")
CHALLENGE_POLL = 1.5

# Marca gli elementi interattivi visibili con un numero e restituisce una vista testuale della pagina.
SNAPSHOT_JS = r"""
() => {
  const sensitive = """ + SENSITIVE_JS + r""";
  document.querySelectorAll('[data-lumen-ref]').forEach(e => e.removeAttribute('data-lumen-ref'));
  const sel = 'a[href], button, input:not([type=hidden]), textarea, select, [role=button], [role=link], [role=tab], [role=menuitem], [role=checkbox], [role=radio], [role=switch], [role=option], [contenteditable=true], summary';
  const out = []; const meta = []; let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    if (r.bottom < 0 || r.top > innerHeight * 2.5) continue;
    n += 1; el.setAttribute('data-lumen-ref', String(n));
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || el.getAttribute('role') || '').toLowerCase();
    const sens = sensitive(el);
    let label = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('name') || '').trim().replace(/\s+/g, ' ').slice(0, 80);
    if (type === 'password') label = '[campo password: lo compila l\'utente]';
    else if (sens) label = '[campo riservato: lo compila l\'utente] ' + (el.getAttribute('placeholder') || '');
    const href = tag === 'a' ? (el.href || '') : '';
    const submit = (tag === 'button' && (type === '' || type === 'submit') && !!el.form) || (tag === 'input' && (type === 'submit' || type === 'image'));
    out.push(`[${n}] ${tag}${type ? '(' + type + ')' : ''} "${label}"${href ? ' -> ' + href.slice(0, 100) : ''}`);
    meta.push({ n, tag, type, label, href, submit, form: !!el.form, sensitive: sens });
    if (n >= 150) break;
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').slice(0, 6000);
  const challenge = (""" + CHALLENGE_JS + r""")();
  return { title: document.title, url: location.href, elements: out.join('\n'), text, meta, challenge,
           scroll: { y: Math.round(scrollY), height: Math.round(document.documentElement.scrollHeight), viewport: innerHeight } };
}
"""

# Testo visibile dentro un rettangolo del viewport (per "Richiedi modifiche").
SELECTION_JS = r"""
(rect) => {
  const parts = []; const seen = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const value = node.nodeValue.replace(/\s+/g, ' ').trim();
    if (!value) continue;
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) {
      if (r.right >= rect.x && r.left <= rect.x + rect.w && r.bottom >= rect.y && r.top <= rect.y + rect.h) {
        if (!seen.has(node)) { seen.add(node); parts.push(value); }
        break;
      }
    }
  }
  return parts.join(' ').slice(0, 4000);
}
"""


class Browser:
    def __init__(self) -> None:
        self._pw = None
        self._ctx = None
        self.page = None
        self._cdp = None
        self.last_shot: str | None = None
        self.last_frame: str | None = None
        # Come il WebView2 di Unsloth: un Chrome/Edge vero, non headless. La finestra sta fuori schermo
        # e si vede (e si usa) dal pannello di Lumen. LUMEN_BROWSER_HEADLESS=1 per server e test.
        self.headless = os.environ.get("LUMEN_BROWSER_HEADLESS") == "1"
        self.loading = False
        self.refs: dict[int, dict] = {}
        self.blocked: str | None = None
        self.downloads: dict[str, dict] = {}
        self._subs: set[asyncio.Queue] = set()
        self._lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self.challenge: dict = {"state": "none", "reason": ""}
        self._challenge_next: str | None = None
        self._watch: asyncio.Task | None = None
        # Legame delle azioni al bersaglio (come nel motore nativo): navigazioni, letture e input dell'utente
        self.gen = 0
        self._navs = 0
        self._snap_id = 0
        self._inputs = 0

    # ------------------------------------------------------------ avvio
    def executable(self) -> str | None:
        for c in CANDIDATES:
            if c.is_file():
                return str(c)
        return None

    async def _ensure(self):
        if self.page and not self.page.is_closed():
            return self.page
        async with self._start_lock:
            if self.page and not self.page.is_closed():
                return self.page
            from playwright.async_api import async_playwright
            if not self._pw:
                self._pw = await async_playwright().start()
            if self._ctx is None:
                self._ctx = await self._pw.chromium.launch_persistent_context(
                    str(DATA_DIR / "browser"), headless=self.headless, executable_path=self.executable(),
                    viewport=VIEWPORT, locale="it-IT", accept_downloads=True,
                    args=[] if self.headless else [
                        "--window-position=-32000,-32000", "--window-size=1300,900",
                        # fuori schermo la finestra non deve rallentare, altrimenti il pannello si blocca
                        "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                        "--disable-background-timer-throttling"],
                )
                await self._ctx.route("**/*", self._route)
                self._ctx.on("page", self._on_new_page)
            page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
            await self._attach(page)
            return page

    async def _attach(self, page) -> None:
        self.page = page
        page.on("framenavigated", lambda frame: self._on_nav(frame))
        page.on("load", lambda _: asyncio.create_task(self._on_load()))
        page.on("download", lambda d: asyncio.create_task(self._on_download(d)))
        page.on("close", lambda _: self._emit({"type": "closed"}))
        if self._watch is None or self._watch.done():
            self._watch = asyncio.create_task(self._watch_challenge())
        with contextlib.suppress(Exception):
            self._cdp = await self._ctx.new_cdp_session(page)
            self._cdp.on("Page.screencastFrame", lambda p: asyncio.create_task(self._on_frame(p)))
            await self._cdp.send("Page.startScreencast", {
                "format": "jpeg", "quality": 60, "maxWidth": VIEWPORT["width"], "maxHeight": VIEWPORT["height"],
                "everyNthFrame": 1})

    async def _on_new_page(self, popup) -> None:
        """Una sola scheda, come in Unsloth: le finestre nuove si aprono nella scheda principale."""
        if popup is self.page:
            return
        with contextlib.suppress(Exception):
            await popup.wait_for_load_state("commit", timeout=8000)
            url = popup.url
            await popup.close()
            if url and url != "about:blank" and self.page and not self.page.is_closed():
                await self.page.goto(url, wait_until="domcontentloaded", timeout=45000)

    # ------------------------------------------------------------ eventi e live view
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def _emit(self, event: dict) -> None:
        for q in list(self._subs):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()   # i frame vecchi non servono: tieni solo gli ultimi
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(event)

    async def _on_frame(self, params: dict) -> None:
        self.last_frame = params.get("data")
        with contextlib.suppress(Exception):
            await self._cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
        self._emit({"type": "frame", "data": self.last_frame})

    def _set_challenge(self, state: dict) -> None:
        if state.get("state") == self.challenge.get("state"):
            return
        self.challenge = {"state": state.get("state", "none"), "reason": state.get("reason", "")}
        url = self.page.url if self.page and not self.page.is_closed() else ""
        self._emit({"type": "challenge", **self.challenge, "url": url})

    def _observe_challenge(self, state: dict) -> None:
        """Gli avvisi partono solo se lo stato è confermato da due valutazioni consecutive;
        il ritorno a una pagina senza verifiche è immediato."""
        new = state.get("state", "none")
        if new not in ALARM:
            self._challenge_next = None
            self._set_challenge(state)
        elif self.challenge.get("state") == new:
            self._challenge_next = None
        elif self._challenge_next == new:
            self._challenge_next = None
            self._set_challenge(state)
        else:
            self._challenge_next = new

    async def _watch_challenge(self) -> None:
        # Valuta lo stato a intervalli, senza listener nella pagina: una verifica può comparire o
        # sparire senza navigazione e senza cambiare titolo.
        while self.page and not self.page.is_closed():
            with contextlib.suppress(Exception):
                if not self.loading:
                    self._observe_challenge(await self.page.evaluate(CHALLENGE_JS))
            await asyncio.sleep(CHALLENGE_POLL)

    def _on_nav(self, frame) -> None:
        if self.page and frame == self.page.main_frame:
            self._navs += 1
            self.loading = True
            self._challenge_next = None
            self._set_challenge({"state": "none", "reason": ""})
            self._emit({"type": "nav", "url": frame.url, "loading": True})

    async def _on_load(self) -> None:
        self.loading = False
        if not self.page or self.page.is_closed():
            return
        url = self.page.url
        title = ""
        with contextlib.suppress(Exception):
            title = await self.page.title()
        if url.startswith(("http://", "https://")):
            with contextlib.suppress(Exception):
                db.execute("INSERT INTO browser_history(url, title, ts) VALUES (?,?,?)", (url, title[:300], time.time()))
        self._emit({"type": "nav", "url": url, "title": title, "loading": False})

    async def _route(self, route) -> None:
        req = route.request
        url = req.url
        if url.startswith(("data:", "blob:")) or url == "about:blank":
            return await route.continue_()
        why = browser_policy.navigable(url)
        if why is None and req.is_navigation_request() and req.frame == getattr(self.page, "main_frame", None):
            if browser_policy.site_rule(url) == "block":
                why = f"{browser_policy.host_of(url)} è bloccato nelle impostazioni del browser."
            else:
                # Un nome pubblico che risolve a un indirizzo locale (DNS rebinding) resta bloccato.
                try:
                    await web_tools._resolve(web_tools.http_url(url), False)
                except PermissionError:
                    if not browser_policy.is_test_origin(url):
                        why = "Il browser non apre localhost né indirizzi della rete privata."
                except Exception:  # noqa: BLE001 - errori DNS: li mostra il browser stesso
                    pass
        if why:
            if req.is_navigation_request():
                self.blocked = why
                self._emit({"type": "blocked", "url": url, "reason": why})
            return await route.abort("blockedbyclient")
        await route.continue_()

    async def _on_download(self, download) -> None:
        rule = browser_policy.settings().get("downloads", "ask")
        name = re.sub(r'[\\/:*?"<>|]+', "_", download.suggested_filename or "download")[:150]
        if rule == "block":
            with contextlib.suppress(Exception):
                await download.cancel()
            self._emit({"type": "download", "state": "blocked", "name": name})
            return
        did = f"dl_{int(time.time() * 1000)}"
        item = {"id": did, "name": name, "url": download.url, "state": "pending", "_d": download}
        self.downloads[did] = item
        if rule == "allow":
            await self._save_download(did)
            return
        self._emit({"type": "download", **self._public_dl(item)})
        await asyncio.sleep(DOWNLOAD_TIMEOUT)
        if item["state"] == "pending":
            await self.decide_download(did, "deny", reason="timeout")

    def _public_dl(self, item: dict) -> dict:
        return {k: v for k, v in item.items() if not k.startswith("_")}

    async def _save_download(self, did: str) -> None:
        item = self.downloads[did]
        DOWNLOADS_DIR.mkdir(exist_ok=True)
        target = DOWNLOADS_DIR / item["name"]
        stem, suffix, i = target.stem, target.suffix, 1
        while target.exists():
            target = DOWNLOADS_DIR / f"{stem} ({i}){suffix}"
            i += 1
        try:
            await item["_d"].save_as(str(target))
            item.update(state="saved", path=str(target))
        except Exception as e:
            item.update(state="error", error=str(e)[:200])
        self._emit({"type": "download", **self._public_dl(item)})

    async def decide_download(self, did: str, decision: str, reason: str = "") -> dict:
        item = self.downloads.get(did)
        if not item or item["state"] != "pending":
            raise KeyError("Download già gestito.")
        if decision == "allow":
            await self._save_download(did)
        else:
            with contextlib.suppress(Exception):
                await item["_d"].cancel()
            item.update(state="denied", reason=reason)
            self._emit({"type": "download", **self._public_dl(item)})
        return self._public_dl(item)

    def pending_downloads(self) -> list[dict]:
        return [self._public_dl(d) for d in self.downloads.values() if d["state"] == "pending"]

    # ------------------------------------------------------------ stato
    async def shot(self) -> str:
        page = await self._ensure()
        raw = await page.screenshot(type="jpeg", quality=70)
        self.last_shot = base64.b64encode(raw).decode()
        return self.last_shot

    async def state(self) -> dict:
        if not self.page or self.page.is_closed():
            return {"open": False, "available": bool(self.executable())}
        try:
            return {"open": True, "available": True, "url": self.page.url, "title": await self.page.title(),
                    "loading": self.loading, "screenshot": self.last_frame or self.last_shot,
                    "downloads": self.pending_downloads(), "challenge": self.challenge}
        except Exception:
            return {"open": False, "available": True}

    async def _settle(self, page, ms: int = 1200) -> None:
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("domcontentloaded", timeout=8000)
        await page.wait_for_timeout(ms)

    async def _snapshot(self, page) -> dict:
        snap = await page.evaluate(SNAPSHOT_JS)
        self._snap_id += 1
        self.refs = {m["n"]: m for m in snap.pop("meta", [])}
        if self.blocked:
            snap["blocked"] = self.blocked
            self.blocked = None
        pending = self.pending_downloads()
        if pending:
            snap["downloads"] = pending
        return snap

    def element(self, ref) -> dict | None:
        with contextlib.suppress(TypeError, ValueError):
            return self.refs.get(int(ref))
        return None

    # ------------------------------------------------------------ bersaglio delle azioni
    @property
    def available(self) -> bool:
        return True

    async def bind_target(self, name: str, args: dict) -> dict | None:
        if name in browser_policy.UNBOUND_TOOLS:
            return None
        if not self.page or self.page.is_closed():
            raise browser_policy.TargetGone("Nessuna pagina aperta nel browser: usa browser_open.")
        target = {"engine": "legacy", "gen": self.gen, "doc": self._navs, "inputs": self._inputs, "ref": None, "snapshot": None}
        if name in browser_policy.ELEMENT_TOOLS and args.get("ref") is not None:
            meta = self.element(args.get("ref"))
            if not meta:
                raise browser_policy.TargetGone(f"L'elemento [{args.get('ref')}] non c'è nell'ultima lettura della pagina: usa browser_snapshot.")
            target.update(ref=int(args["ref"]), snapshot=self._snap_id, element=meta)
        return target

    async def check(self, target: dict, act: bool = False) -> str | None:
        if target.get("gen") != self.gen:
            return "interrotta"
        if not self.page or self.page.is_closed():
            return "il browser è stato chiuso"
        if target.get("doc") != self._navs:
            return "la pagina è cambiata"
        if target.get("inputs") != self._inputs:
            return "hai usato la pagina nel frattempo"
        if target.get("ref") is None:
            return None
        if target.get("snapshot") != self._snap_id:
            return "la pagina è stata riletta dopo la richiesta"
        meta = target.get("element") or {}
        try:
            now = await self.page.evaluate(
                "(n) => { const el = document.querySelector(`[data-lumen-ref=\"${n}\"]`); if (!el || !el.isConnected) return null;"
                " return { tag: el.tagName.toLowerCase(), disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true' } }",
                target["ref"])
        except Exception:
            return "pagina non raggiungibile"
        if not now:
            return "l'elemento non c'è più"
        if now["tag"] != meta.get("tag"):
            return "l'elemento è cambiato"
        if now["disabled"]:
            return "l'elemento è disabilitato"
        return None

    async def watch(self, target: dict, every: float = 0.4) -> str:
        while True:
            await asyncio.sleep(every)
            if (why := await self.check(target)):
                return why

    def cancel(self) -> None:
        self.gen += 1

    async def _guard(self, target: dict | None) -> None:
        if target is not None and (why := await self.check(target, act=True)):
            raise browser_policy.TargetGone(f"Azione annullata: {why}. Nessun input è stato inviato.")

    # ------------------------------------------------------------ azioni del modello
    async def open(self, url: str) -> dict:
        async with self._lock:
            url = browser_policy.with_scheme(url)
            if (why := browser_policy.navigable(url)):
                raise PermissionError(why)
            page = await self._ensure()
            self.blocked = None
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                if self.blocked:
                    raise PermissionError(self.blocked) from e
                raise
            with contextlib.suppress(Exception):
                await page.wait_for_load_state("networkidle", timeout=4000)
            await self.shot()
            return await self._snapshot(page)

    async def snapshot(self) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self.shot()
            return await self._snapshot(page)

    def _loc(self, page, ref: int):
        return page.locator(f'[data-lumen-ref="{int(ref)}"]').first

    async def click(self, ref: int, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            await self._loc(page, ref).click(timeout=10000)
            await self._settle(page)
            await self.shot()
            return await self._snapshot(page)

    async def type(self, ref: int, text: str, submit: bool = False, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            loc = self._loc(page, ref)
            if await loc.evaluate(SENSITIVE_JS):
                raise PermissionError("Password, dati di pagamento e caricamenti di file li inserisci tu dal pannello del browser.")
            await loc.fill(text, timeout=10000)
            if submit:
                await loc.press("Enter")
                await self._settle(page, 1500)
            await self.shot()
            return await self._snapshot(page)

    async def select(self, ref: int, value: str, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            loc = self._loc(page, ref)
            try:
                await loc.select_option(label=value, timeout=5000)
            except Exception:
                await loc.select_option(value=value, timeout=5000)
            await page.wait_for_timeout(600)
            await self.shot()
            return await self._snapshot(page)

    async def press_key(self, key: str, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            focused_sensitive = await page.evaluate(
                "() => { const s = " + SENSITIVE_JS + "; const el = document.activeElement; "
                "return !!el && el !== document.body && s(el) }")
            if focused_sensitive and len(key) == 1:
                raise PermissionError("Il campo attivo è riservato: lo compila l'utente.")
            await page.keyboard.press(key)
            await self._settle(page, 900)
            await self.shot()
            return await self._snapshot(page)

    async def click_xy(self, x: float, y: float, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            x = max(0.0, min(float(x), VIEWPORT["width"] - 1))
            y = max(0.0, min(float(y), VIEWPORT["height"] - 1))
            await page.mouse.click(x, y)
            await self._settle(page)
            await self.shot()
            return await self._snapshot(page)

    async def scroll(self, direction: str = "down", target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            await page.mouse.wheel(0, 700 if direction == "down" else -700)
            await page.wait_for_timeout(500)
            await self.shot()
            return await self._snapshot(page)

    async def wait(self, seconds: float) -> dict:
        async with self._lock:
            page = await self._ensure()
            await page.wait_for_timeout(max(0.0, min(float(seconds), 10.0)) * 1000)
            await self.shot()
            return await self._snapshot(page)

    async def back(self, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            await page.go_back()
            await page.wait_for_timeout(800)
            await self.shot()
            return await self._snapshot(page)

    async def forward(self, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            await page.go_forward()
            await page.wait_for_timeout(800)
            await self.shot()
            return await self._snapshot(page)

    async def reload(self, target: dict | None = None) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            await page.reload(wait_until="domcontentloaded", timeout=45000)
            await self.shot()
            return await self._snapshot(page)

    async def screenshot(self) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self.shot()
            snap = await self._snapshot(page)
            snap["image"] = "data:image/jpeg;base64," + self.last_shot
            return snap

    async def run_script(self, code: str, target: dict | None = None) -> str:
        async with self._lock:
            page = await self._ensure()
            await self._guard(target)
            result = await page.evaluate(
                "async () => { const r = await (async () => {\n" + code + "\n})(); "
                "try { return JSON.stringify(r, null, 1) } catch { return String(r) } }")
            await page.wait_for_timeout(300)
            await self.shot()
            return str(result if result is not None else "undefined")[:8000]

    # ------------------------------------------------------------ input dell'utente (pannello)
    async def user_input(self, event: dict) -> None:
        """Clic, rotella e tasti dal pannello: l'utente può intervenire (anche nei campi password)."""
        page = await self._ensure()
        kind = event.get("kind")
        if kind in ("click", "key", "type"):
            self._inputs += 1  # fa decadere le azioni dell'agente in attesa su questa pagina
        if kind == "click":
            x = max(0, min(float(event.get("x", 0)), VIEWPORT["width"] - 1))
            y = max(0, min(float(event.get("y", 0)), VIEWPORT["height"] - 1))
            await page.mouse.click(x, y, button="right" if event.get("button") == "right" else "left",
                                   click_count=2 if event.get("double") else 1)
        elif kind == "move":
            await page.mouse.move(float(event.get("x", 0)), float(event.get("y", 0)))
        elif kind == "scroll":
            await page.mouse.wheel(float(event.get("dx", 0)), float(event.get("dy", 0)))
        elif kind == "key":
            key = str(event.get("key", ""))[:40]
            if key:
                await page.keyboard.press(key)
        elif kind == "type":
            await page.keyboard.insert_text(str(event.get("text", ""))[:2000])
        else:
            raise ValueError("Evento non valido.")

    async def selection(self, rect: dict) -> dict:
        page = await self._ensure()
        r = {k: max(0.0, float(rect.get(k, 0))) for k in ("x", "y", "w", "h")}
        r["w"] = min(max(r["w"], 4), VIEWPORT["width"] - r["x"])
        r["h"] = min(max(r["h"], 4), VIEWPORT["height"] - r["y"])
        text = await page.evaluate(SELECTION_JS, r)
        raw = await page.screenshot(type="jpeg", quality=80,
                                    clip={"x": r["x"], "y": r["y"], "width": r["w"], "height": r["h"]})
        return {"text": text, "url": page.url, "title": await page.title(),
                "image": "data:image/jpeg;base64," + base64.b64encode(raw).decode()}

    async def close(self) -> None:
        if self._ctx:
            with contextlib.suppress(Exception):
                await self._ctx.close()
        self._ctx, self.page, self._cdp = None, None, None
        self.last_frame = None
        self._emit({"type": "closed"})


def history(query: str = "", limit: int = 50) -> list[dict]:
    q = f"%{query.strip()}%"
    return db.rows("SELECT url, title, ts FROM browser_history WHERE url LIKE ? OR title LIKE ? "
                   "ORDER BY ts DESC LIMIT ?", (q, q, max(1, min(int(limit), 200))))


def clear_history() -> None:
    db.execute("DELETE FROM browser_history")


legacy_browser = Browser()


class Engines:
    """Motore degli strumenti dell'agente: la vista nativa della shell desktop quando è collegata e scelta nelle
    impostazioni (browser.engine = native), altrimenti Playwright. Il pannello legacy usa sempre legacy_browser."""

    def current(self):
        from .native_engine import native
        if native.available and browser_policy.settings().get("engine", "native") == "native":
            return native
        return legacy_browser

    def __getattr__(self, name):
        return getattr(self.current(), name)

    def cancel(self) -> None:
        # Stop: annulla su entrambi i motori (il motore può cambiare mentre un'azione è in attesa)
        from .native_engine import native
        native.cancel()
        legacy_browser.cancel()


browser = Engines()
