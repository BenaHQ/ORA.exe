"""«Aggiungi alla memoria»: un modello legge la memoria (sola lettura) e propone le modifiche in JSON.

Lumen controlla ogni modifica con memory_files.preview; l'utente sceglie quali applicare.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import aclosing

import httpx

from . import api_endpoints, cli_providers, db, memory_files, memory_guide, memory_private
from .config import DATA_DIR
from .engines import manager

log = logging.getLogger(__name__)
INPUT_LIMIT = 20_000
CLI_BUDGET = 120_000
MAX_OUTPUT = 8000
TASKS: dict[str, asyncio.Task] = {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_jobs (
  id TEXT PRIMARY KEY, status TEXT NOT NULL, model TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
  folder TEXT NOT NULL DEFAULT '', input TEXT NOT NULL, proposal TEXT, raw TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL
);
"""

SYSTEM = ("Sei il curatore della memoria personale dell'utente in Lumen. Leggi la memoria esistente e proponi "
          "le modifiche per integrare le nuove informazioni. Non modifichi nulla da solo: rispondi solo con il JSON richiesto.")

PRIVATE_ALLOWED = """## File privato
Puoi usare anche `private.md`, il file privato che leggono solo i modelli locali (il suo contenuto è più sotto).
- Ci vanno solo dati riservati: credenziali (sito, utente, password), recapiti e dati personali delicati.
- Solo operazioni `append` e `replace` con `"path": "private.md"`. Raggruppa per servizio con un titolo `## Nome servizio`.
- Non copiare mai dati privati negli altri file: lì puoi al massimo scrivere che esistono (es. "Moodle credentials are in the private file")."""

PRIVATE_DENIED = """## Dati riservati
Questo modello non può usare il file privato. Se le informazioni contengono password, credenziali o dati personali delicati,
non inserirli in nessun file: scrivi nel summary che vanno salvati nel file privato usando un modello locale."""

FORMAT = """## Formato della risposta
Rispondi con un solo blocco ```json e nient'altro:
```json
{"summary": "cosa cambia, in una frase (in italiano)",
 "changes": [
  {"op": "append", "path": "areas/gym.md", "text": "- New line", "after": "existing text (optional)", "reason": "perché"},
  {"op": "replace", "path": "topics/hardware.md", "old": "exact text to change", "new": "new text", "reason": "perché"},
  {"op": "create", "path": "people/marco.md", "name": "marco", "description": "Who Marco is", "text": "- …", "reason": "perché"},
  {"op": "describe", "path": "areas/exams.md", "description": "New description", "reason": "perché"}
 ]}
```
- `old` e `after` vanno copiati esattamente dal file e devono comparire una sola volta.
- `append` senza `after` aggiunge in fondo al file.
- `summary` e `reason` sono in italiano (li legge l'utente); tutto il resto in inglese."""


def _row(sql: str, params: tuple = ()) -> dict | None:
    rows = memory_files._rows(sql, params)
    return rows[0] if rows else None


def init(c=None) -> None:
    (c or db.conn()).executescript(SCHEMA)


def recover() -> None:
    memory_files._exec("UPDATE memory_jobs SET status='failed', error='Lumen è stato chiuso mentre il modello lavorava.', updated=? "
               "WHERE status='running'", (db.now(),))


def guide() -> str:
    """Regole per scegliere e catalogare i ricordi: la skill «memoria», o le regole di base se manca."""
    return memory_guide.text()


# ---------------------------------------------------------------- prompt
def context(text: str, folder: str, budget: int) -> str:
    """Indice completo e file interi: prima la radice, poi quelli trovati dalla ricerca, poi gli altri finché c'è spazio."""
    memory_files.sync()
    files = memory_files.list_files()
    index = "\n".join(f"- {f['path']} — {f['description']}" if f["description"] else f"- {f['path']}" for f in files)
    order = [f["path"] for f in files if not f["category"]]
    for hit in memory_files.search(text, None, limit=12):
        order.append(hit["path"])
    if folder:
        order += [f["path"] for f in files if f["folder"] == folder]
    order += [f["path"] for f in files]
    blocks, used = [], len(index)
    for rel in dict.fromkeys(order):
        try:
            item = memory_files.read(rel)
        except (LookupError, ValueError):
            continue
        block = f'<file path="{rel}">\n{item["text"].strip()}\n</file>'
        if used + len(block) > budget:
            continue
        blocks.append(block)
        used += len(block)
    shown = len(blocks)
    note = "" if shown == len(files) else f"\n(Sono mostrati {shown} file su {len(files)}: per gli altri hai solo l'indice.)"
    return (f"## Indice della memoria ({len(files)} file)\n{index or '(memoria vuota)'}\n\n"
            f"## Contenuto dei file{note}\n" + ("\n\n".join(blocks) or "(nessun file)"))


def private_context() -> str:
    item = memory_private.read()
    body = item["body"].strip() or "(vuoto)"
    return f'<file path="{memory_private.PATH}" private="true">\n{body}\n</file>'


def build_prompt(text: str, folder: str, budget: int, *, tools: bool = False, private: bool = False) -> str:
    scope = (f"\nL'utente indica che le informazioni riguardano il progetto con cartella `projects/{folder}/`."
             if folder else "")
    reading = ("\nPuoi aprire altri file con memory_read e cercare con memory_search (sola lettura)." if tools else "")
    secret = private_context() if private else ""
    rules = PRIVATE_ALLOWED if private else PRIVATE_DENIED
    body = context(text, folder, max(2000, budget - len(secret)))
    return (f"{guide()}\n\n{rules}\n\n{FORMAT}\n\n{body}"
            + (f"\n\n## File privato\n{secret}" if secret else "")
            + f"\n\n## Nuove informazioni da integrare{scope}{reading}\n{text.strip()}")


# ---------------------------------------------------------------- risposta
def parse(raw: str) -> dict:
    """Ultimo oggetto JSON con «changes» nella risposta (blocco ```json o testo libero)."""
    raw = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S)
    candidates = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.S)
    start = raw.find("{")
    if start >= 0:
        candidates.append(raw[start:raw.rfind("}") + 1])
    error = "La risposta non contiene un JSON."
    for chunk in reversed(candidates):
        try:
            data = json.loads(chunk)
        except ValueError as e:
            error = f"JSON non valido: {e}"
            continue
        if not isinstance(data, dict) or not isinstance(data.get("changes"), list):
            error = "Il JSON non ha la lista «changes»."
            continue
        changes = []
        for item in data["changes"][:200]:
            if isinstance(item, dict):
                changes.append({k: v for k, v in item.items()
                                if k in ("op", "path", "text", "after", "old", "new", "name", "description", "reason")
                                and isinstance(v, str)})
        return {"summary": str(data.get("summary") or "")[:1000], "changes": changes}
    raise ValueError(error)


# ---------------------------------------------------------------- modelli
def label(choice: str) -> str:
    if choice == "local":
        return manager.state.get("model_name") or "Modello locale"
    if choice.startswith("api:"):
        return choice.split(":", 2)[2]
    if choice.startswith("cli:"):
        _, pid, *rest = choice.split(":")
        pid = cli_providers.ALIASES.get(pid, pid)
        name = cli_providers.PROVIDERS.get(pid, {}).get("name", pid)
        return f"{name} · {rest[0]}" if rest and rest[0] else name
    raise ValueError("Scegli il modello che prepara la proposta.")


def budget(choice: str) -> int:
    if choice == "local":
        n_ctx = manager.state.get("n_ctx") or 8192
        return max(4000, int((n_ctx - MAX_OUTPUT) * 2.5))
    if choice.startswith("api:"):
        endpoint, model = api_endpoints.selected(choice)
        tokens = endpoint.capabilities(model).context_tokens or 32768
        return max(4000, min(CLI_BUDGET, int((tokens - MAX_OUTPUT) * 2.5)))
    return CLI_BUDGET


async def ask(choice: str, prompt: str, job_id: str) -> str:
    if choice == "local":
        base = manager.base_url()
        if not base:
            raise ValueError("Nessun modello locale caricato: caricane uno o scegli un altro modello.")
        async with httpx.AsyncClient(timeout=900, trust_env=False) as c:
            r = await c.post(f"{base}/chat/completions", json={
                "model": manager.state.get("served_id") or "local", "stream": False, "max_tokens": MAX_OUTPUT,
                "temperature": 0.2, "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            })
            r.raise_for_status()
            return r.json()["choices"][0]["message"].get("content") or ""
    if choice.startswith("api:"):
        endpoint, model = api_endpoints.selected(choice)
        return await api_endpoints.summarize(endpoint, model, prompt, instructions=SYSTEM, max_tokens=MAX_OUTPUT)
    if choice.startswith("cli:"):
        _, pid, *rest = choice.split(":")
        cwd = DATA_DIR / "run" / "memory-jobs" / job_id
        cwd.mkdir(parents=True, exist_ok=True)
        text, errors = "", []
        events = cli_providers.stream(pid, f"{SYSTEM}\n\n{prompt}", rest[0] if rest else "", None, cwd, "", "ask", "read")
        async with aclosing(events) as stream:
            async for ev in stream:
                if ev["type"] == "token":
                    text += ev["text"]
                elif ev["type"] == "error":
                    errors.append(ev["text"])
        if not text.strip() and errors:
            raise ValueError(errors[-1])
        return text
    raise ValueError("Modello non valido.")


# ---------------------------------------------------------------- lavori
def _private(change: dict) -> bool:
    return isinstance(change, dict) and str(change.get("path", "")).strip().lower() == memory_private.PATH


def preview(change: dict, private_ok: bool) -> dict:
    if _private(change):
        if not private_ok:
            return {"ok": False, "error": "Il file privato si modifica solo con un modello locale."}
        return memory_private.preview(change)
    return memory_files.preview(change)


def _apply_one(change: dict, private_ok: bool) -> str:
    if _private(change):
        if not private_ok:
            raise ValueError("Il file privato si modifica solo con un modello locale.")
        return memory_private.apply(change)["path"]
    return memory_files.apply(change)["path"]


def _scrub(row: dict) -> None:
    """A proposta chiusa: via la risposta grezza e, se toccava il file privato, anche i dati privati."""
    proposal = db.jloads(row.get("proposal"), {}) or {}
    changes = proposal.get("changes", [])
    fields: dict = {"raw": ""}
    if any(_private(c) for c in changes):
        for c in changes:
            if _private(c):
                for key in ("text", "old", "new", "after"):
                    if c.get(key):
                        c[key] = "[privato]"
        fields.update(proposal=json.dumps(proposal, ensure_ascii=False), input="[contiene dati privati: rimosso]")
    _update(row["id"], **fields)


def _out(row: dict, *, review: bool = False) -> dict:
    job = {k: row[k] for k in ("id", "status", "model", "label", "folder", "input", "error", "created", "updated")}
    job["private"] = memory_private.trusted_choice(row["model"])
    proposal = db.jloads(row.get("proposal"), None)
    job["summary"] = (proposal or {}).get("summary", "")
    job["count"] = len((proposal or {}).get("changes", []))
    if review and proposal:
        changes = []
        private_ok = memory_private.trusted_choice(row["model"])
        for change in proposal["changes"]:
            check = preview(change, private_ok)
            # Solo l'esito: `after` del cambiamento è il punto d'inserimento scelto dal modello.
            changes.append({**change, "ok": check["ok"], "error": check.get("error", ""), "private": _private(change)})
        job["changes"] = changes
    return job


def get(job_id: str, *, review: bool = True) -> dict:
    row = _row("SELECT * FROM memory_jobs WHERE id=?", (job_id,))
    if row is None:
        raise LookupError("Proposta non trovata.")
    return _out(row, review=review)


def recent() -> list[dict]:
    rows = memory_files._rows("SELECT * FROM memory_jobs WHERE status IN ('running','ready','failed') ORDER BY created DESC LIMIT 20")
    return [_out(r) for r in rows]


def _update(job_id: str, **fields) -> None:
    fields["updated"] = db.now()
    memory_files._exec(f"UPDATE memory_jobs SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), job_id))


async def _run(job_id: str, choice: str, text: str, folder: str) -> None:
    try:
        size = await asyncio.to_thread(budget, choice)
        prompt = await asyncio.to_thread(build_prompt, text, folder, size, tools=choice.startswith("cli:"),
                                         private=memory_private.trusted_choice(choice))
        raw = await ask(choice, prompt, job_id)
        try:
            proposal = parse(raw)
        except ValueError as e:
            retry = (f"{prompt}\n\n## Correzione\nLa tua risposta precedente non era valida ({e}). "
                     "Rispondi di nuovo solo con il blocco ```json richiesto.")
            raw = await ask(choice, retry, job_id)
            proposal = parse(raw)
        _update(job_id, status="ready", proposal=json.dumps(proposal, ensure_ascii=False), raw=raw[-20000:])
    except asyncio.CancelledError:
        _update(job_id, status="discarded", error="Annullata.")
        raise
    except Exception as e:  # noqa: BLE001 - l'errore va mostrato nella pagina Memoria
        log.info("Proposta di memoria non riuscita", exc_info=True)
        _update(job_id, status="failed", error=str(e)[:1500] or e.__class__.__name__)
    finally:
        TASKS.pop(job_id, None)
        try:
            from . import turns
            turns.activity_changed()
        except Exception:  # noqa: BLE001
            pass


def start(text: str, choice: str, folder: str = "") -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("Scrivi cosa vuoi che Lumen ricordi.")
    if len(text) > INPUT_LIMIT:
        raise ValueError(f"Al massimo {INPUT_LIMIT:,} caratteri.".replace(",", "."))
    if choice.startswith("api:"):
        api_endpoints.selected(choice)
    name = label(choice)
    folder = memory_files.folder_name(folder) if folder else ""
    jid = db.new_id()
    now = db.now()
    memory_files._exec("INSERT INTO memory_jobs(id, status, model, label, folder, input, created, updated) VALUES (?,?,?,?,?,?,?,?)",
               (jid, "running", choice, name, folder, text, now, now))
    TASKS[jid] = asyncio.get_running_loop().create_task(_run(jid, choice, text, folder))
    return get(jid, review=False)


def apply(job_id: str, accepted: list[int]) -> dict:
    row = _row("SELECT * FROM memory_jobs WHERE id=?", (job_id,))
    if row is None:
        raise LookupError("Proposta non trovata.")
    if row["status"] != "ready":
        raise ValueError("La proposta non è pronta o è già stata applicata.")
    changes = (db.jloads(row["proposal"], {}) or {}).get("changes", [])
    done, failed = [], []
    private_ok = memory_private.trusted_choice(row["model"])
    for i in sorted(set(accepted)):
        if not 0 <= i < len(changes):
            continue
        try:
            done.append(_apply_one(changes[i], private_ok))
        except (ValueError, OSError) as e:
            failed.append({"index": i, "error": str(e)})
    _update(job_id, status="applied")
    _scrub(row)
    return {"applied": done, "failed": failed}


async def discard(job_id: str) -> None:
    task = TASKS.get(job_id)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    memory_files._exec("UPDATE memory_jobs SET status='discarded', updated=? WHERE id=? AND status!='applied'", (db.now(), job_id))
    if row := _row("SELECT * FROM memory_jobs WHERE id=?", (job_id,)):
        _scrub(row)
