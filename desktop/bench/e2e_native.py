"""Prova dal vivo della fase 2: l'agente sul browser nativo della shell desktop.

Avvia un backend di prova (porta e dati passati da LUMEN_PORT / LUMEN_DATA), aspetta che la shell si colleghi e
esegue le prove sulle pagine di backend/tests/browser_pages (servite su LUMEN_BROWSER_TEST_ORIGIN):
  - riempimento come Playwright fill() su campo vuoto, con testo, textarea, contenteditable, campo controllato
  - select, elemento coperto, disabilitato, sostituito dopo la lettura
  - chat con modello finto: clic approvato su «Invia» dopo cambio di scheda o di pagina -> decade, zero clic
  - Stop durante l'attesa e clic approvato normale (controllo: un clic)
Uso:  python e2e_native.py   (poi avviare la shell con le stesse LUMEN_PORT, LUMEN_DATA, LUMEN_BROWSER_TEST_ORIGIN)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

PORT = int(os.environ.get("LUMEN_PORT", "8899"))
ORIGIN = os.environ["LUMEN_BROWSER_TEST_ORIGIN"]
REPS = int(os.environ.get("E2E_REPS", "20"))

from lumen import app_identity, browser_policy, chat, db, main  # noqa: E402
from lumen.native_engine import native  # noqa: E402
from lumen.shell_link import link  # noqa: E402

results: list[dict] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    results.append({"prova": name, "ok": ok, "dettaglio": detail})
    print(("OK   " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)


def hits(reset: bool = False) -> int:
    with urllib.request.urlopen(f"{ORIGIN}/hits" + ("?reset=1" if reset else "")) as r:
        return json.load(r)["hits"]


def ref_of(snap_elements: str, needle: str) -> int:
    for line in snap_elements.splitlines():
        if needle in line:
            return int(line.split("]")[0].strip("["))
    raise LookupError(needle)


async def value(selector: str) -> str:
    code = (f"const el = document.querySelector({json.dumps(selector)}); "
            "return el.isContentEditable ? el.innerText : el.value")
    return json.loads(await native.run_script(code))


async def fills() -> None:
    # etichetta come appare nella lettura della pagina (nome del campo, valore o testo attuale)
    cases = [("#vuoto", '"vuoto"', "ciao mondo"), ("#pieno", "testo da sostituire", "nuovo testo"),
             ("#area", "riga uno", "una riga sola"), ("#ce", "contenuto iniziale", "testo modificato"),
             ("#ctrl", '"ctrl"', "valore controllato")]
    for sel, label, text in cases:
        good = 0
        last = ""
        for i in range(REPS):
            await native.open(f"{ORIGIN}/forms.html")
            snap = await native.snapshot()
            ref = ref_of(snap["elements"], label)
            await native.type(ref, f"{text} {i}")
            last = await value(sel)
            good += last.strip() == f"{text} {i}"
        record(f"riempimento {sel} ({REPS} volte)", good == REPS, f"{good}/{REPS}, ultimo valore «{last}»")
    # testo vuoto: cancella
    await native.open(f"{ORIGIN}/forms.html")
    snap = await native.snapshot()
    await native.type(ref_of(snap["elements"], "testo da sostituire"), "")
    record("riempimento con testo vuoto cancella", await value("#pieno") == "")


async def element_states() -> None:
    await native.open(f"{ORIGIN}/forms.html")
    snap = await native.snapshot()
    await native.select(ref_of(snap["elements"], "select"), "Torino")
    record("select per etichetta", await value("#sel") == "to")
    for label, words in (("Coperto", "coperto"), ("Disabilitato", "disabilitato")):
        snap = await native.snapshot()
        before = hits(reset=True)
        try:
            await native.click(ref_of(snap["elements"], f'"{label}"'))
            record(f"clic su elemento {label.lower()} rifiutato", False, "il clic è partito")
        except browser_policy.TargetGone as e:
            record(f"clic su elemento {label.lower()} rifiutato", words in str(e) and hits() == 0, str(e))
        _ = before
    await native.open(f"{ORIGIN}/forms.html?sostituisci=2")
    snap = await native.snapshot()
    ref = ref_of(snap["elements"], '"Sostituito"')
    await asyncio.sleep(3)
    hits(reset=True)
    try:
        await native.click(ref)
        record("clic su elemento sostituito dopo la lettura rifiutato", False, "il clic è partito")
    except browser_policy.TargetGone as e:
        record("clic su elemento sostituito dopo la lettura rifiutato", "non c'è più" in str(e) and hits() == 0, str(e))


def stream_click(ref: int):
    async def fake(payload, run):
        if not any(m["role"] == "tool" for m in payload["messages"]):
            yield {"choices": [{"delta": {"tool_calls": [
                {"id": "call_invia", "function": {"name": "browser_click", "arguments": json.dumps({"ref": ref})}}]}}]}
        else:
            yield {"choices": [{"delta": {"content": "Fatto."}}]}
    return fake


async def chat_click(on_approval) -> tuple[list[dict], dict]:
    cid = (await main.create_chat({}))["id"]
    events = []
    handlers = []
    snap = await native.snapshot()
    ref = ref_of(snap["elements"], '"Invia"')
    with patch.object(chat, "stream_local", stream_click(ref)), patch.object(chat.manager, "state", {"status": "ready"}):
        async for ev in chat.run_turn(cid, "invia il modulo", [], {"model": "local", "tools": ["browser"], "permission_mode": "auto"}):
            events.append(ev)
            if ev["type"] == "approval":
                # come nell'interfaccia: la risposta arriva mentre la richiesta aspetta (e il bersaglio è sorvegliato)
                handlers.append(asyncio.create_task(on_approval(cid, ev)))
    for h in handlers:
        if not h.done():
            h.cancel()
    tools_msgs = [m for m in chat.history(cid) if m["role"] == "tool"]
    return events, (tools_msgs[-1] if tools_msgs else {})


async def approvals() -> None:
    async def switch_tab_then_allow(cid, ev):
        await link.request("open", {"url": f"{ORIGIN}/index.html", "newTab": True})
        await asyncio.sleep(1.5)
        chat.resolve_approval(cid, ev["id"], "allow")

    async def change_page_then_allow(cid, ev):
        tab = (await link.request("tabs"))["shown"]
        await link.request("navigate", {"tab": tab, "url": f"{ORIGIN}/forms.html?altra=1"})
        await asyncio.sleep(1.5)
        chat.resolve_approval(cid, ev["id"], "allow")

    async def stop_while_pending(cid, ev):
        chat.stop(cid)

    async def allow(cid, ev):
        chat.resolve_approval(cid, ev["id"], "allow")

    for name, action, expect_hits in (("approvato dopo cambio di scheda", switch_tab_then_allow, 0),
                                      ("approvato dopo cambio di pagina", change_page_then_allow, 0),
                                      ("Stop durante l'attesa", stop_while_pending, 0),
                                      ("approvato senza cambiamenti (controllo)", allow, 1)):
        await native.open(f"{ORIGIN}/forms.html")
        hits(reset=True)
        events, tool = await chat_click(action)
        await asyncio.sleep(1)
        n = hits()
        closed = [e for e in events if e["type"] == "approval_closed"]
        detail = f"clic ricevuti {n}; chiusura {closed[0].get('reason', 'risposta') if closed else '-'}; esito «{(tool.get('content') or '')[:90]}»"
        record(f"«Invia» {name}", n == expect_hits, detail)


async def extras() -> None:
    await native.open(f"{ORIGIN}/forms.html")
    shot = await native.screenshot()
    w, h = shot["size"]
    record("screenshot alla dimensione della pagina (coordinate CSS)", shot["image"].startswith("data:image/jpeg") and w > 200 and h > 200, f"{w}×{h}")
    snap = await native.snapshot()
    t0 = time.monotonic()
    snap = await native.click(ref_of(snap["elements"], "Pagina lenta"))
    note = snap.get("note", "")
    record("esito incerto segnalato senza ripetere l'azione", "Esito incerto" in note, f"{time.monotonic() - t0:.1f} s, «{note[:60]}»")


async def manual_input() -> None:
    """L'utente clicca nella pagina mentre l'approvazione aspetta: l'azione decade (clic dell'utente: 1, dell'agente: 0)."""
    async def wait_user(cid, ev):
        print("ATTESA_CLIC_UTENTE", flush=True)
        await asyncio.sleep(25)  # nessuna risposta: deve decadere prima, al primo clic dell'utente
        chat.resolve_approval(cid, ev["id"], "allow")
    await native.open(f"{ORIGIN}/forms.html")
    await asyncio.sleep(1)
    hits(reset=True)
    events, tool = await chat_click(wait_user)
    closed = [e for e in events if e["type"] == "approval_closed"]
    reason = closed[0].get("reason", "risposta") if closed else "-"
    what = json.load(urllib.request.urlopen(f"{ORIGIN}/hits"))["what"]
    agent_clicks = [w for w in what if w.startswith("invia@")]
    record("intervento manuale fa decadere l'azione in attesa", reason == "decaduta" and not agent_clicks,
           f"chiusura {reason}; clic ricevuti {what}; esito «{(tool.get('content') or '')[:80]}»")


async def run_all() -> None:
    for _ in range(600):
        if link.connected:
            break
        await asyncio.sleep(0.2)
    else:
        record("collegamento della shell", False, "la shell non si è collegata in 120 s")
        return
    record("collegamento della shell", True)
    steps = (fills, element_states, approvals, extras, manual_input)
    only = os.environ.get("E2E_ONLY")
    for step in [x for x in steps if not only or x.__name__ in only.split(",")]:
        try:
            await step()
        except Exception as e:  # noqa: BLE001
            record(step.__name__, False, f"{type(e).__name__}: {e}")


def main_() -> None:
    import uvicorn
    db.init()
    config = uvicorn.Config(main.app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(config)
    app_identity.write_run_file(PORT)
    loop = asyncio.new_event_loop()

    async def go():
        serve = asyncio.create_task(server.serve())
        await asyncio.sleep(1)
        await run_all()
        server.should_exit = True
        await serve
    try:
        loop.run_until_complete(go())
    finally:
        app_identity.remove_run_file()
    passed = sum(r["ok"] for r in results)
    print(f"\n{passed}/{len(results)} prove superate", flush=True)
    out = Path(os.environ.get("E2E_OUT", "e2e_native.json"))
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    _ = threading, time
    main_()
