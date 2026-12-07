"""Revisione del codice fatta dal modello locale sulle modifiche non registrate (come la revisione automatica di Codex).

Il risultato resta salvato per chat: un riassunto e un elenco di segnalazioni con file, riga e gravità,
che nell'interfaccia diventano commenti sul diff da rimandare al modello.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

import httpx

from . import git_panel
from .config import DATA_DIR
from .engines import manager

REVIEWS_DIR = DATA_DIR / "reviews"
SEVERITIES = ("alta", "media", "bassa")
_TASKS: dict[str, asyncio.Task] = {}

SYSTEM = (
    "Sei un revisore di codice esperto. Ricevi un diff unificato delle modifiche non ancora registrate. "
    "Cerca bug, errori di logica, rischi di sicurezza, casi limite non gestiti e regressioni; ignora lo stile e le preferenze. "
    "Rispondi SOLO con un oggetto JSON: "
    '{"summary": "una o due frasi sullo stato delle modifiche", "findings": [{"path": "file", "line": numero di riga nel file nuovo, '
    '"severity": "alta|media|bassa", "text": "problema e come correggerlo"}]}. '
    "Se non trovi problemi reali, findings è un elenco vuoto: non inventare segnalazioni. Scrivi in italiano."
)


def _path(cid: str) -> Path:
    return REVIEWS_DIR / f"{Path(cid).name}.json"


def get(cid: str) -> dict:
    try:
        data = json.loads(_path(cid).read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("auto", False)
    data.setdefault("status", "idle")
    data["running"] = cid in _TASKS and not _TASKS[cid].done()
    if data["status"] == "running" and not data["running"]:
        data["status"] = "error"
        data["error"] = "La revisione si è interrotta."
    return data


def _save(cid: str, **patch) -> dict:
    data = {k: v for k, v in get(cid).items() if k != "running"} | patch
    REVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _path(cid).with_suffix(".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(_path(cid))
    return get(cid)


def set_auto(cid: str, enabled: bool) -> dict:
    return _save(cid, auto=bool(enabled))


def parse(content: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", content or "", flags=re.S).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Il modello non ha restituito una revisione leggibile.")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as e:
        raise ValueError(f"Il modello ha restituito JSON non valido ({e}).") from e
    findings = []
    for f in data.get("findings") or []:
        if not isinstance(f, dict) or not str(f.get("text") or "").strip():
            continue
        try:
            line = max(1, int(f.get("line") or 1))
        except (TypeError, ValueError):
            line = 1
        severity = str(f.get("severity") or "media").lower()
        path = str(f.get("path") or "").strip().replace("\\", "/")
        if path.startswith(("a/", "b/")):
            path = path[2:]
        findings.append({"path": path, "line": line, "severity": severity if severity in SEVERITIES else "media",
                         "text": str(f["text"]).strip()})
    findings.sort(key=lambda f: SEVERITIES.index(f["severity"]))
    return {"summary": str(data.get("summary") or "").strip(), "findings": findings[:30]}


async def run(cid: str, root: Path, *, force: bool = True, scope: str = "changes") -> dict:
    """Rivede il diff attuale. Senza force salta se il diff è identico all'ultima revisione riuscita."""
    try:
        review = await asyncio.to_thread(git_panel.branch_review_diff if scope == "branch" else git_panel.review_diff, root)
    except git_panel.GitError as e:
        return _save(cid, status="error", error=str(e), finished=time.time())
    digest = hashlib.sha256(review["diff"].encode("utf-8")).hexdigest()
    previous = get(cid)
    if not force and previous.get("status") == "done" and previous.get("digest") == digest:
        return previous
    _save(cid, status="running", error="", started=time.time())
    try:
        async with manager.borrow_ready() as state:
            if not state:
                return _save(cid, status="error", error="Carica un modello locale per la revisione.", finished=time.time())
            async with httpx.AsyncClient(timeout=900) as c:
                result = None
                for attempt in range(2):
                    r = await c.post(f"{manager.base_url()}/chat/completions", json={
                        "model": state.get("served_id") or "local", "stream": False, "temperature": 0.2, "max_tokens": 4000,
                        "messages": [{"role": "system", "content": SYSTEM},
                                     {"role": "user", "content": _request(review)}],
                        "chat_template_kwargs": {"enable_thinking": False},
                    })
                    r.raise_for_status()
                    try:
                        result = parse(r.json()["choices"][0]["message"].get("content", ""))
                        break
                    except ValueError:
                        if attempt:
                            raise
                model = state.get("model_name") or state.get("served_id") or "locale"
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return _save(cid, status="error", error=str(e) or e.__class__.__name__, finished=time.time())
    return _save(cid, status="done", error="", digest=digest, scope=scope, base=review.get("base"), branch=review["branch"],
                 files=review["files"], omitted=review["omitted"], model=model, finished=time.time(), **result)


def _request(review: dict) -> str:
    if review.get("base"):
        commits = "".join(f"- {c}\n" for c in review.get("commits", [])[:30])
        head = (f"Revisione del ramo {review['branch']} rispetto a {review['base']} ({review['files']} file), come una pull request.\n"
                + (f"Commit:\n{commits}" if commits else ""))
    else:
        head = f"Ramo {review['branch']}, {review['files']} file modificati e non ancora registrati.\n"
    return f"{head}\n```diff\n{review['diff']}\n```"


def schedule(cid: str, root: Path) -> bool:
    """Dopo un turno che ha toccato file: avvia la revisione in sottofondo se la chat la vuole."""
    if not get(cid).get("auto") or (cid in _TASKS and not _TASKS[cid].done()):
        return False
    if not manager.state.get("status") == "ready":
        return False
    task = asyncio.get_running_loop().create_task(run(cid, root, force=False))
    _TASKS[cid] = task
    task.add_done_callback(lambda _t: _TASKS.pop(cid, None) if _TASKS.get(cid) is _t else None)
    return True


async def run_now(cid: str, root: Path, scope: str = "changes") -> dict:
    if cid in _TASKS and not _TASKS[cid].done():
        return get(cid)
    task = asyncio.get_running_loop().create_task(run(cid, root, scope="branch" if scope == "branch" else "changes"))
    _TASKS[cid] = task
    try:
        return await asyncio.shield(task)
    finally:
        if _TASKS.get(cid) is task and task.done():
            _TASKS.pop(cid, None)
