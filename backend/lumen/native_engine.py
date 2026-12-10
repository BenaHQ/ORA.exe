"""Motore nativo del browser dell'agente: le schede WebView2 della shell desktop, pilotate via DevTools.

Lettura e controlli girano in un mondo JavaScript isolato ("lumen"): la pagina non vede né i riferimenti agli
elementi né i contatori, e non serve Runtime.enable (che i sistemi anti-bot riconoscono). Clic, tasti e testo
arrivano come input veri (Input.dispatch*, Input.insertText).

Ogni azione è legata a un bersaglio fissato al momento della richiesta (scheda, documento, lettura della pagina,
elemento e sua impronta, contatore degli input dell'utente). Prima di inviare qualsiasi input il bersaglio viene
ricontrollato: se qualcosa è cambiato l'azione decade e non parte nessun input.
"""
from __future__ import annotations

import asyncio
import json
import time

from . import browser_policy
from .browser_policy import TargetGone
from .shell_link import ShellError, link

WORLD = "lumen"
SETTLE_MAX = 10.0

# Stato nel mondo isolato: mappa dei riferimenti, contatore degli input dell'utente (pointerdown e keydown veri,
# esclusi quelli che invia l'agente), numero della lettura corrente.
STATE_JS = r"""(() => {
  const L = window.__lumen || (window.__lumen = { refs: new Map(), inputs: 0, agent: 0, snap: 0 });
  if (!L.on) {
    L.on = true;
    const count = (e) => { if (e.isTrusted && !L.agent) L.inputs++ };
    addEventListener('pointerdown', count, true);
    addEventListener('keydown', count, true);
  }
  return L;
})()"""

COMMON_JS = r"""
  const sensitive = %SENSITIVE%;
  const label = (el) => (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
    el.getAttribute('title') || el.getAttribute('name') || '').trim().replace(/\s+/g, ' ').slice(0, 80);
  const fp = (el) => { const r = el.getBoundingClientRect();
    return [el.tagName, el.getAttribute('type') || '', el.getAttribute('role') || '', el.id || '', el.getAttribute('name') || '',
            el.tagName === 'A' ? el.href : '', label(el), Math.round(r.width), Math.round(r.height)].join('|') };
"""

SNAPSHOT_FN = r"""(L) => {
%COMMON%
  const sel = 'a[href], button, input:not([type=hidden]), textarea, select, [role=button], [role=link], [role=tab], [role=menuitem], [role=checkbox], [role=radio], [role=switch], [role=option], [contenteditable=true], [contenteditable=""], summary';
  L.refs = new Map(); L.snap += 1;
  const out = [], meta = []; let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    if (r.bottom < 0 || r.top > innerHeight * 2.5) continue;
    n += 1; L.refs.set(n, el);
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || el.getAttribute('role') || '').toLowerCase();
    const sens = sensitive(el);
    let lab = label(el);
    if (type === 'password') lab = '[campo password: lo compila l\'utente]';
    else if (sens) lab = '[campo riservato: lo compila l\'utente] ' + (el.getAttribute('placeholder') || '');
    const href = tag === 'a' ? (el.href || '') : '';
    const submit = (tag === 'button' && (type === '' || type === 'submit') && !!el.form) || (tag === 'input' && (type === 'submit' || type === 'image'));
    out.push(`[${n}] ${tag}${type ? '(' + type + ')' : ''} "${lab}"${href ? ' -> ' + href.slice(0, 100) : ''}`);
    meta.push({ n, tag, type, label: lab, href, submit, form: !!el.form, sensitive: sens, fp: fp(el) });
    if (n >= 150) break;
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').slice(0, 6000);
  const challenge = (%CHALLENGE%)();
  return { title: document.title, url: location.href, elements: out.join('\n'), text, meta, challenge,
           snapshot: L.snap, inputs: L.inputs, ready: document.readyState,
           scroll: { y: Math.round(scrollY), height: Math.round(document.documentElement.scrollHeight), viewport: innerHeight } };
}"""

# Controllo del bersaglio. act=true: è il momento dell'azione, quindi porta l'elemento in vista, controlla che
# niente lo copra e segna l'inizio degli input dell'agente (che non contano come input dell'utente).
CHECK_FN = r"""(L, t) => {
%COMMON%
  if (t.snapshot != null && L.snap !== t.snapshot) return { why: 'la pagina è stata riletta dopo la richiesta' };
  if (L.inputs !== t.inputs) return { why: 'hai usato la pagina nel frattempo' };
  if (t.ref == null) { if (t.act) L.agent++; return { ok: true } }
  const el = L.refs.get(t.ref);
  if (!el || !el.isConnected) return { why: "l'elemento non c'è più" };
  if (fp(el) !== t.fp) return { why: "l'elemento è cambiato" };
  if (el.disabled || el.getAttribute('aria-disabled') === 'true') return { why: "l'elemento è disabilitato" };
  const st = getComputedStyle(el);
  if (st.visibility === 'hidden' || st.display === 'none') return { why: "l'elemento non è più visibile" };
  if (t.sensitiveCheck && sensitive(el)) return { why: "è un campo riservato: lo compili tu", sensitive: true };
  if (!t.act) return { ok: true };
  L.agent++;
  el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  const r = el.getBoundingClientRect(); const x = r.left + r.width / 2, y = r.top + r.height / 2;
  const bad = (why) => { L.agent = Math.max(0, L.agent - 1); return { why } };
  if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return bad("l'elemento è fuori dalla parte visibile");
  const hit = document.elementFromPoint(x, y);
  const ok = hit && (hit === el || el.contains(hit) || (hit.control && hit.control === el) || (hit.closest && hit.closest('label') && hit.closest('label').control === el));
  if (!ok) return bad("l'elemento è coperto da un altro");
  return { ok: true, x, y };
}"""

RELEASE_FN = r"""(L) => { setTimeout(() => { L.agent = Math.max(0, L.agent - 1) }, 150); return true }"""

# Riempimento come Playwright fill(): focus, selezione di tutto il contenuto, poi il testo nuovo sostituisce la selezione.
FOCUS_SELECT_FN = r"""(L, t) => {
  const el = L.refs.get(t.ref); if (!el) return { why: "l'elemento non c'è più" };
  el.focus();
  if (el.isContentEditable) { const r = document.createRange(); r.selectNodeContents(el); const s = getSelection(); s.removeAllRanges(); s.addRange(r); return { ok: true, editable: true } }
  if (typeof el.select === 'function') { el.select(); return { ok: true } }
  return { why: "l'elemento non è un campo di testo" };
}"""

FILL_CHECK_FN = r"""(L, t) => {
  const el = L.refs.get(t.ref); if (!el) return { why: "l'elemento non c'è più" };
  const v = el.isContentEditable ? el.innerText.replace(/\n$/, '') : el.value;
  if (!el.isContentEditable) el.dispatchEvent(new Event('change', { bubbles: true }));
  return { ok: v === t.text, value: String(v).slice(0, 200) };
}"""

SELECT_FN = r"""(L, t) => {
  const el = L.refs.get(t.ref); if (!el || el.tagName !== 'SELECT') return { why: "l'elemento non è un menu a tendina" };
  const opt = [...el.options].find(o => o.label.trim() === t.value || o.text.trim() === t.value) || [...el.options].find(o => o.value === t.value);
  if (!opt) return { why: 'opzione non trovata: ' + t.value };
  el.value = opt.value;
  el.dispatchEvent(new Event('input', { bubbles: true })); el.dispatchEvent(new Event('change', { bubbles: true }));
  return { ok: true };
}"""

ACTIVE_SENSITIVE_FN = r"""(L) => {
%COMMON%
  const el = document.activeElement; return !!el && el !== document.body && sensitive(el);
}"""

KEYS = {
    "enter": ("Enter", "Enter", 13, "\r"), "return": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""), "esc": ("Escape", "Escape", 27, ""), "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""), "arrowup": ("ArrowUp", "ArrowUp", 38, ""), "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""), "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""), "pageup": ("PageUp", "PageUp", 33, ""), "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""), "space": (" ", "Space", 32, " "), " ": (" ", "Space", 32, " "),
}
MODS = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "shift": 8}


def _build(fn: str) -> str:
    from .browser import CHALLENGE_JS, SENSITIVE_JS
    return (fn.replace("%COMMON%", COMMON_JS).replace("%SENSITIVE%", SENSITIVE_JS.strip())
            .replace("%CHALLENGE%", CHALLENGE_JS.strip()))


class NativeEngine:
    """Stessa interfaccia del motore Playwright (browser.Browser) per gli strumenti browser_*."""

    def __init__(self) -> None:
        self.gen = 0                      # Stop e annullamenti: un'azione partita con un altro gen non invia input
        self.last: dict | None = None     # ultima lettura: scheda, documento, numero, elementi
        self._lock = asyncio.Lock()
        self._fns: dict[str, str] = {}

    # ------------------------------------------------------------ base
    @property
    def available(self) -> bool:
        return link.connected

    def _fn(self, name: str) -> str:
        if name not in self._fns:
            self._fns[name] = _build(globals()[name])
        return self._fns[name]

    async def _tab(self) -> str | None:
        return (await link.request("tabs") or {}).get("shown")

    async def _frame(self, tab: str) -> dict:
        return (await link.cdp(tab, "Page.getFrameTree"))["frameTree"]["frame"]

    async def _eval(self, tab: str, fn: str, arg=None) -> tuple[object, str]:
        """Esegue fn(L, arg) nel mondo isolato. Restituisce (valore, id del documento)."""
        frame = await self._frame(tab)
        ctx = (await link.cdp(tab, "Page.createIsolatedWorld", {"frameId": frame["id"], "worldName": WORLD}))["executionContextId"]
        expr = f"(() => {{ const L = {STATE_JS}; return ({self._fn(fn)})(L, {json.dumps(arg)}); }})()"
        r = await link.cdp(tab, "Runtime.evaluate", {"expression": expr, "contextId": ctx, "returnByValue": True, "awaitPromise": True})
        if r.get("exceptionDetails"):
            raise RuntimeError("Errore nella pagina: " + str(r["exceptionDetails"].get("text", ""))[:200])
        return r.get("result", {}).get("value"), frame.get("loaderId", "")

    async def _need_tab(self) -> str:
        tab = await self._tab()
        if not tab:
            raise TargetGone("Nessuna pagina aperta nel browser: usa browser_open.")
        return tab

    # ------------------------------------------------------------ bersaglio
    def element(self, ref) -> dict | None:
        try:
            return (self.last or {}).get("refs", {}).get(int(ref))
        except (TypeError, ValueError):
            return None

    async def bind_target(self, name: str, args: dict) -> dict | None:
        """Fissa il bersaglio di una chiamata al momento della richiesta (prima di approvazione ed esecuzione)."""
        if name in browser_policy.UNBOUND_TOOLS:
            return None
        tab = await self._need_tab()
        ref = args.get("ref") if name in browser_policy.ELEMENT_TOOLS else None
        target = {"engine": "native", "tab": tab, "gen": self.gen, "ref": None, "snapshot": None}
        if ref is not None:
            s = self.last
            try:
                ref = int(ref)
            except (TypeError, ValueError) as e:
                raise TargetGone("Numero di elemento non valido.") from e
            meta = (s or {}).get("refs", {}).get(ref)
            if not s or s["tab"] != tab:
                raise TargetGone("La scheda attiva non è quella dell'ultima lettura: usa browser_snapshot e riprova.")
            if not meta:
                raise TargetGone(f"L'elemento [{ref}] non c'è nell'ultima lettura della pagina: usa browser_snapshot.")
            target.update(ref=ref, fp=meta["fp"], snapshot=s["snapshot"], element=meta)
        state, doc = await self._eval(tab, "STATE_PEEK_FN")
        if ref is not None and doc != self.last["doc"]:
            raise TargetGone("La pagina è cambiata dopo l'ultima lettura: usa browser_snapshot e riprova.")
        target.update(doc=doc, inputs=state["inputs"])
        if (why := await self.check(target)):
            raise TargetGone(why)
        return target

    async def check(self, target: dict, act: bool = False) -> str | None:
        """Motivo per cui il bersaglio non vale più, oppure None. Con act=True restituisce anche la posizione."""
        res = await self._check(target, act)
        return res.get("why")

    async def _check(self, target: dict, act: bool) -> dict:
        if target.get("gen") != self.gen:
            return {"why": "interrotta"}
        try:
            tab = await self._tab()
            if tab != target["tab"]:
                return {"why": "è cambiata la scheda attiva"}
            arg = {k: target.get(k) for k in ("ref", "fp", "snapshot", "inputs")}
            arg.update(act=act, sensitiveCheck=bool(target.get("sensitiveCheck")))
            res, doc = await self._eval(tab, "CHECK_FN", arg)
        except (ShellError, KeyError, RuntimeError) as e:
            return {"why": f"browser non raggiungibile ({e})"}
        if doc != target["doc"]:
            return {"why": "la pagina è cambiata"}
        return res or {"why": "controllo non riuscito"}

    async def watch(self, target: dict, every: float = 0.4) -> str:
        """Attende finché il bersaglio smette di valere e ne restituisce il motivo (da usare in concorrenza)."""
        while True:
            await asyncio.sleep(every)
            if (why := await self.check(target)):
                return why

    def cancel(self) -> None:
        self.gen += 1

    # ------------------------------------------------------------ input
    async def _release(self, tab: str) -> None:
        # Con una navigazione appena partita la pagina può non rispondere: il documento nuovo riparte comunque da zero
        try:
            await asyncio.wait_for(self._eval(tab, "RELEASE_FN"), 1.5)
        except Exception:
            pass

    async def _mouse(self, tab: str, x: float, y: float) -> None:
        base = {"x": x, "y": y, "button": "left", "clickCount": 1}
        await link.cdp(tab, "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        await link.cdp(tab, "Input.dispatchMouseEvent", {**base, "type": "mousePressed"})
        await link.cdp(tab, "Input.dispatchMouseEvent", {**base, "type": "mouseReleased"})

    async def _key(self, tab: str, combo: str) -> None:
        parts = [p for p in str(combo).replace(" ", "").split("+") if p] or [" "]
        mods = sum(MODS.get(p.lower(), 0) for p in parts[:-1])
        k = parts[-1]
        key, code, vk, text = KEYS.get(k.lower(), (k, f"Key{k.upper()}" if len(k) == 1 and k.isalpha() else k,
                                               ord(k.upper()) if len(k) == 1 else 0, k if len(k) == 1 else ""))
        if mods & 2 or mods & 1 or mods & 4:
            text = ""
        down = {"type": "keyDown" if text else "rawKeyDown", "key": key, "code": code, "windowsVirtualKeyCode": vk,
                "nativeVirtualKeyCode": vk, "modifiers": mods}
        if text:
            down.update(text=text, unmodifiedText=text)
        await link.cdp(tab, "Input.dispatchKeyEvent", down)
        await link.cdp(tab, "Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code,
                                                         "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": mods})

    async def _arm(self, target: dict | None, name: str, args: dict) -> dict:
        """Bersaglio valido e pronto all'azione: ultimo controllo subito prima di inviare input."""
        if target is None:
            target = await self.bind_target(name, args)
        res = await self._check(target, act=True)
        if res.get("why"):
            raise TargetGone(f"Azione annullata: {res['why']}. Nessun input è stato inviato.")
        if target.get("gen") != self.gen:
            await self._release(target["tab"])
            raise TargetGone("Azione annullata: interrotta. Nessun input è stato inviato.")
        return {**target, **res}

    async def _settle(self, tab: str, doc: str, base: float = 0.8) -> tuple[bool, bool]:
        """Attende la fine di un'eventuale navigazione. Restituisce (navigato, scaduto)."""
        await asyncio.sleep(base)
        deadline = time.monotonic() + SETTLE_MAX
        navigated = False
        while time.monotonic() < deadline:
            try:
                # Durante una navigazione lenta la lettura può restare in attesa della risposta: anche lei ha un limite
                state, now = await asyncio.wait_for(self._eval(tab, "STATE_PEEK_FN"), max(0.5, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                return navigated, True
            except (ShellError, RuntimeError, KeyError):
                await asyncio.sleep(0.3)
                continue
            navigated = navigated or now != doc
            busy = tab in ((await link.request("tabs")) or {}).get("loading", [])
            if state.get("ready") == "complete" and not busy:
                if navigated:
                    await asyncio.sleep(0.4)
                return navigated, False
            await asyncio.sleep(0.25)
        return navigated, True

    # ------------------------------------------------------------ lettura
    async def _snapshot(self, tab: str) -> dict:
        snap, doc = await self._eval(tab, "SNAPSHOT_FN")
        refs = {m["n"]: m for m in snap.pop("meta", [])}
        self.last = {"tab": tab, "doc": doc, "snapshot": snap["snapshot"], "inputs": snap["inputs"], "refs": refs}
        return snap

    async def snapshot(self) -> dict:
        async with self._lock:
            return await self._snapshot(await self._need_tab())

    async def _after(self, tab: str, doc: str, risky: bool) -> dict:
        navigated, timed_out = await self._settle(tab, doc)
        try:
            snap = await asyncio.wait_for(self._snapshot(tab), 5 if timed_out else 20)
        except asyncio.TimeoutError:
            snap = {"title": "", "url": "", "text": "(la pagina sta ancora caricando)", "elements": ""}
        if timed_out and risky:
            snap["note"] = ("Esito incerto: la pagina non ha finito di caricare dopo l'azione. Non ripeterla: "
                            "guarda la pagina (browser_snapshot) per capire se è andata a buon fine.")
        return snap

    # ------------------------------------------------------------ azioni
    async def open(self, url: str) -> dict:
        async with self._lock:
            url = browser_policy.with_scheme(url)
            if (why := browser_policy.navigable(url)):
                raise PermissionError(why)
            tab = await self._tab()
            if tab:
                _, doc = await self._eval(tab, "STATE_PEEK_FN")
                await link.request("navigate", {"tab": tab, "url": url})
            else:
                doc = ""
                # La richiesta si ripete finché compare una scheda: l'interfaccia potrebbe non essere ancora
                # caricata (va persa) e la prima vista di un profilo nuovo può richiedere vari secondi.
                for i in range(150):
                    if i % 15 == 0:
                        await link.request("open", {"url": url})
                    await asyncio.sleep(0.2)
                    if (tab := await self._tab()):
                        break
                if not tab:
                    raise TargetGone("Il pannello del browser non si è aperto.")
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                await asyncio.sleep(0.3)
                try:
                    state, now = await self._eval(tab, "STATE_PEEK_FN")
                except (ShellError, RuntimeError, KeyError):
                    continue
                if now != doc and state.get("ready") in ("interactive", "complete") and state.get("href") != "about:blank":
                    break
            await asyncio.sleep(0.6)
            return await self._snapshot(tab)

    async def click(self, ref: int, target: dict | None = None) -> dict:
        async with self._lock:
            t = await self._arm(target, "browser_click", {"ref": ref})
            try:
                await self._mouse(t["tab"], t["x"], t["y"])
            finally:
                await self._release(t["tab"])
            meta = t.get("element") or {}
            return await self._after(t["tab"], t["doc"], risky=bool(meta.get("submit") or meta.get("href")))

    async def type(self, ref: int, text: str, submit: bool = False, target: dict | None = None) -> dict:
        async with self._lock:
            if target is None:
                target = await self.bind_target("browser_type", {"ref": ref})
            target = {**target, "sensitiveCheck": True}
            t = await self._arm(target, "browser_type", {"ref": ref})
            tab = t["tab"]
            try:
                res, _ = await self._eval(tab, "FOCUS_SELECT_FN", {"ref": t["ref"]})
                if not (res or {}).get("ok"):
                    raise TargetGone(f"Azione annullata: {(res or {}).get('why')}.")
                if text:
                    await link.cdp(tab, "Input.insertText", {"text": text})
                else:
                    await self._key(tab, "Delete")
                res, _ = await self._eval(tab, "FILL_CHECK_FN", {"ref": t["ref"], "text": text})
                if submit:
                    await self._key(tab, "Enter")
            finally:
                await self._release(tab)
            snap = await self._after(tab, t["doc"], risky=submit)
            if not (res or {}).get("ok"):
                snap["note"] = (snap.get("note", "") + f"\nIl campo contiene «{(res or {}).get('value', '')}» invece del testo "
                                "richiesto (la pagina lo ha modificato).").strip()
            return snap

    async def select(self, ref: int, value: str, target: dict | None = None) -> dict:
        async with self._lock:
            t = await self._arm(target, "browser_select", {"ref": ref})
            try:
                res, _ = await self._eval(t["tab"], "SELECT_FN", {"ref": t["ref"], "value": str(value)})
            finally:
                await self._release(t["tab"])
            if not (res or {}).get("ok"):
                raise ValueError(str((res or {}).get("why")))
            return await self._after(t["tab"], t["doc"], risky=False)

    async def press_key(self, key: str, target: dict | None = None) -> dict:
        async with self._lock:
            t = await self._arm(target, "browser_press_key", {"key": key})
            tab = t["tab"]
            try:
                sens, _ = await self._eval(tab, "ACTIVE_SENSITIVE_FN")
                if sens and len(str(key)) == 1:
                    raise PermissionError("Il campo attivo è riservato: lo compila l'utente.")
                await self._key(tab, str(key))
            finally:
                await self._release(tab)
            return await self._after(tab, t["doc"], risky=str(key).lower() in ("enter", "return"))

    async def click_xy(self, x: float, y: float, target: dict | None = None) -> dict:
        async with self._lock:
            t = await self._arm(target, "browser_click_xy", {"x": x, "y": y})
            try:
                await self._mouse(t["tab"], max(0.0, float(x)), max(0.0, float(y)))
            finally:
                await self._release(t["tab"])
            return await self._after(t["tab"], t["doc"], risky=True)

    async def scroll(self, direction: str = "down", target: dict | None = None) -> dict:
        async with self._lock:
            t = await self._arm(target, "browser_scroll", {"direction": direction})
            tab = t["tab"]
            try:
                m = await link.cdp(tab, "Page.getLayoutMetrics")
                vp = m.get("cssLayoutViewport") or m.get("layoutViewport") or {}
                cx, cy = vp.get("clientWidth", 800) / 2, vp.get("clientHeight", 600) / 2
                await link.cdp(tab, "Input.dispatchMouseEvent", {"type": "mouseWheel", "x": cx, "y": cy, "deltaX": 0,
                                                                  "deltaY": 700 if direction == "down" else -700})
            finally:
                await self._release(tab)
            await asyncio.sleep(0.5)
            return await self._snapshot(tab)

    async def wait(self, seconds: float) -> dict:
        await asyncio.sleep(max(0.0, min(float(seconds), 10.0)))
        return await self.snapshot()

    async def _go(self, action: str, target: dict | None) -> dict:
        async with self._lock:
            tab = (target or {}).get("tab") or await self._need_tab()
            if target and (why := await self.check(target)):
                raise TargetGone(f"Azione annullata: {why}.")
            _, doc = await self._eval(tab, "STATE_PEEK_FN")
            await link.request("go", {"tab": tab, "action": action})
            await self._settle(tab, doc)
            return await self._snapshot(tab)

    async def back(self, target: dict | None = None) -> dict:
        return await self._go("back", target)

    async def forward(self, target: dict | None = None) -> dict:
        return await self._go("forward", target)

    async def reload(self, target: dict | None = None) -> dict:
        return await self._go("reload", target)

    async def screenshot(self) -> dict:
        async with self._lock:
            tab = await self._need_tab()
            m = await link.cdp(tab, "Page.getLayoutMetrics")
            vp = m.get("cssVisualViewport") or m.get("visualViewport") or {}
            dpr, _ = await self._eval(tab, "DPR_FN")
            w, h = vp.get("clientWidth", 1280), vp.get("clientHeight", 800)
            shot = await link.cdp(tab, "Page.captureScreenshot", {
                "format": "jpeg", "quality": 75, "fromSurface": True,
                "clip": {"x": vp.get("pageX", 0), "y": vp.get("pageY", 0), "width": w, "height": h, "scale": 1 / max(1.0, float(dpr or 1))}})
            snap = await self._snapshot(tab)
            snap["image"] = "data:image/jpeg;base64," + shot["data"]
            snap["size"] = (round(w), round(h))
            return snap

    async def run_script(self, code: str, target: dict | None = None) -> str:
        async with self._lock:
            tab = (target or {}).get("tab") or await self._need_tab()
            if target and (why := await self.check(target)):
                raise TargetGone(f"Azione annullata: {why}.")
            expr = ("(async () => { const r = await (async () => {\n" + code + "\n})(); "
                    "try { return JSON.stringify(r, null, 1) } catch { return String(r) } })()")
            r = await link.cdp(tab, "Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout=30)
            if r.get("exceptionDetails"):
                return "Errore: " + str(r["exceptionDetails"].get("exception", {}).get("description") or r["exceptionDetails"].get("text"))[:2000]
            v = r.get("result", {}).get("value")
            return str(v if v is not None else "undefined")[:8000]

    async def state(self) -> dict:
        return {"open": bool(link.connected and await self._tab()), "available": link.connected, "engine": "native"}


STATE_PEEK_FN = r"""(L) => ({ inputs: L.inputs, ready: document.readyState, href: location.href })"""
DPR_FN = r"""() => devicePixelRatio"""

native = NativeEngine()
