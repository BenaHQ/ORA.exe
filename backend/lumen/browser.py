"""Browser integrato pilotabile dal modello (Playwright + Chrome/Edge di sistema, profilo separato)."""
from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path

from .config import DATA_DIR

CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
]

# Marca gli elementi interattivi visibili con un numero e restituisce una vista testuale della pagina.
SNAPSHOT_JS = r"""
() => {
  document.querySelectorAll('[data-lumen-ref]').forEach(e => e.removeAttribute('data-lumen-ref'));
  const sel = 'a[href], button, input:not([type=hidden]), textarea, select, [role=button], [role=link], [role=tab], [role=menuitem], [role=checkbox], [contenteditable=true], summary';
  const out = []; let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    if (r.bottom < 0 || r.top > innerHeight * 2.5) continue;
    n += 1; el.setAttribute('data-lumen-ref', String(n));
    const tag = el.tagName.toLowerCase();
    const type = el.getAttribute('type') || el.getAttribute('role') || '';
    let label = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('name') || '').trim().replace(/\s+/g, ' ').slice(0, 80);
    if (type === 'password') label = '[campo password]';
    const href = tag === 'a' ? ' -> ' + (el.getAttribute('href') || '').slice(0, 80) : '';
    out.push(`[${n}] ${tag}${type ? '(' + type + ')' : ''} "${label}"${href}`);
    if (n >= 150) break;
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').slice(0, 6000);
  return { title: document.title, url: location.href, elements: out.join('\n'), text };
}
"""


class Browser:
    def __init__(self) -> None:
        self._pw = None
        self._ctx = None
        self.page = None
        self.last_shot: str | None = None
        self.headless = True
        self._lock = asyncio.Lock()

    def executable(self) -> str | None:
        for c in CANDIDATES:
            if c.is_file():
                return str(c)
        return None

    async def _ensure(self):
        if self.page and not self.page.is_closed():
            return self.page
        from playwright.async_api import async_playwright
        if not self._pw:
            self._pw = await async_playwright().start()
        exe = self.executable()
        self._ctx = await self._pw.chromium.launch_persistent_context(
            str(DATA_DIR / "browser"), headless=self.headless, executable_path=exe,
            viewport={"width": 1280, "height": 800}, locale="it-IT",
        )
        self.page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        return self.page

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
                    "screenshot": self.last_shot}
        except Exception:
            return {"open": False, "available": True}

    async def open(self, url: str) -> dict:
        async with self._lock:
            if not url.startswith(("http://", "https://", "about:", "file:")):
                url = "https://" + url
            page = await self._ensure()
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            try:
                await page.wait_for_load_state("networkidle", timeout=4000)
            except Exception:
                pass
            await self.shot()
            return await self._snapshot(page)

    async def _snapshot(self, page) -> dict:
        snap = await page.evaluate(SNAPSHOT_JS)
        return snap

    async def snapshot(self) -> dict:
        async with self._lock:
            page = await self._ensure()
            await self.shot()
            return await self._snapshot(page)

    async def click(self, ref: int) -> dict:
        async with self._lock:
            page = await self._ensure()
            loc = page.locator(f'[data-lumen-ref="{ref}"]').first
            await loc.click(timeout=10000)
            await page.wait_for_timeout(1200)
            await self.shot()
            return await self._snapshot(page)

    async def type(self, ref: int, text: str, submit: bool = False) -> dict:
        async with self._lock:
            page = await self._ensure()
            loc = page.locator(f'[data-lumen-ref="{ref}"]').first
            if await loc.get_attribute("type") == "password":
                raise RuntimeError("Per sicurezza il browser integrato non scrive nei campi password.")
            await loc.fill(text, timeout=10000)
            if submit:
                await loc.press("Enter")
                await page.wait_for_timeout(1500)
            await self.shot()
            return await self._snapshot(page)

    async def scroll(self, direction: str = "down") -> dict:
        async with self._lock:
            page = await self._ensure()
            await page.mouse.wheel(0, 700 if direction == "down" else -700)
            await page.wait_for_timeout(500)
            await self.shot()
            return await self._snapshot(page)

    async def back(self) -> dict:
        async with self._lock:
            page = await self._ensure()
            await page.go_back()
            await page.wait_for_timeout(800)
            await self.shot()
            return await self._snapshot(page)

    async def close(self) -> None:
        if self._ctx:
            await self._ctx.close()
        self._ctx, self.page = None, None


browser = Browser()
