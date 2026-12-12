"""Blocco «memoria» del prompt: regole, file sempre presenti, indice dei file e blocchi pertinenti alla richiesta.

La memoria vera e propria sono i file Markdown di memory_files; qui si decide cosa ne vede il modello.
"""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing

from . import db, memory_files
from .evidence import Evidence

CORE_BUDGET = 6000
INDEX_BUDGET = 5000
RECALL_BUDGET = 3000
RECALL_LIMIT = 3


def enabled(opts: dict) -> bool:
    return opts.get("use_memory", True) is not False and "memory" in (opts.get("tools", ["memory"]) or [])


WRITING = ("Prima di modificare la memoria chiama memory_guide e segui quelle regole: scrivi sempre in inglese, "
           "un fatto per riga, nel file giusto; prima di creare un file controlla nell'indice se l'argomento esiste già.")

PRIVATE = ("### File privato (solo modelli locali)\n"
           "Esiste anche un file privato con dati riservati dell'utente (credenziali, dati personali). Lo vedono solo i modelli "
           "locali come te: leggilo con private_read quando la richiesta ne ha bisogno (es. accedere a un sito in un'attività "
           "pianificata). Usa quei dati solo per la richiesta in corso e non ripeterli nella risposta se non serve. "
           "Non copiarli mai nei file normali della memoria, che leggono anche i modelli cloud. "
           "Per salvarci qualcosa usa private_append o private_replace solo se l'utente lo chiede: approva ogni modifica. "
           "Mai numeri di carte di pagamento, CVV o PIN.")


def rules(reading: str | None, *, private: bool = False) -> str:
    """reading: 'tools' (strumenti di Lumen), 'mcp' (server lumen-memoria delle CLI) o None (nessuno strumento)."""
    text = ("## Memoria dell'utente\n"
            "La memoria di Lumen è una raccolta di file Markdown, uno per argomento, condivisa da tutti i modelli. "
            "È l'unica memoria da usare: non leggere né aggiornare memorie personali tue o della tua app.")
    if reading:
        via = " (server MCP «lumen-memoria»)" if reading == "mcp" else ""
        text += (f" Qui sotto trovi i file sempre attivi e l'indice degli altri: apri con memory_read{via} i file che "
                 "servono alla richiesta (anche quelli di altri progetti, se utili) e usa memory_search per cercare un dettaglio. "
                 "Modifica la memoria (memory_write, memory_append, memory_replace, memory_delete) solo quando l'utente "
                 "te lo chiede esplicitamente. " + WRITING)
        if not private:
            text += (" Non salvare password, credenziali o dati riservati nella memoria: se l'utente te lo chiede, "
                     "spiegagli che vanno nel file privato, che si gestisce con un modello locale.")
    if private:
        text += "\n\n" + PRIVATE
    return text


def _project(project_id: str | None) -> dict | None:
    if not project_id:
        return None
    with closing(db.connect()) as c:
        row = c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return dict(row) if row else None


def _recall(query: str, folder: str, budget: int, skip: set[str]) -> Evidence:
    if budget < 200 or not query.strip():
        return Evidence("", [])
    hits = [h for h in memory_files.search(query, {"", folder}, limit=8) if h["path"] not in skip][:RECALL_LIMIT]
    blocks, sources = [], []
    for h in hits:
        if budget < 150:
            break
        text = h["content"][:min(1200, budget)].strip()
        blocks.append(f"[{h['path']}] {text}")
        sources.append(memory_files.chunk_source({**h, "content": text}))
        budget -= len(blocks[-1]) + 2
    if not blocks:
        return Evidence("", [])
    return Evidence("### Estratti pertinenti alla richiesta\n" + "\n\n".join(blocks), sources)


def _stable(project: dict | None, reading: str | None, scale: float, private: bool = False) -> Evidence:
    memory_files.sync()
    core, sources = memory_files.core_text(int(CORE_BUDGET * scale))
    index = memory_files.index_text(memory_files.project_folder(project), int(INDEX_BUDGET * scale))
    if not core and not index and not private:
        return Evidence("", [])
    parts = [rules(reading, private=private)]
    if core:
        parts.append("### File sempre attivi\n" + core)
    if index:
        parts.append("### Indice della memoria\n" + index)
    return Evidence("\n\n".join(parts), sources)


def prompt(query: str, project_id: str | None, *, reading: str | None = "tools", scale: float = 1.0,
           private: bool = False) -> Evidence:
    """Tutto il blocco memoria per un turno di un modello locale o API. `private`: il modello vede il file privato."""
    project = _project(project_id)
    stable = _stable(project, reading, scale, private)
    if not stable.text:
        return stable
    recall = _recall(query, memory_files.project_folder(project), int(RECALL_BUDGET * scale), set())
    text = stable.text + ("\n\n" + recall.text if recall.text else "")
    return Evidence(text, [*stable.sources, *recall.sources])


def cli_context(query: str, project_id: str | None) -> tuple[Evidence, Evidence, str]:
    """(parte stabile per il contesto della sessione, estratti del turno, firma della parte stabile)."""
    project = _project(project_id)
    stable = _stable(project, "mcp", 1.0)
    recall = _recall(query, memory_files.project_folder(project), RECALL_BUDGET, set()) if stable.text else Evidence("", [])
    return stable, recall, hashlib.sha256(stable.text.encode()).hexdigest()


def chat_sources(chat_id: str) -> dict[str, dict]:
    """Stato attuale dei ricordi citati nella chat: disponibili (con estratto), modificati o non più presenti."""
    with closing(db.connect()) as c:
        if c.execute("SELECT 1 FROM chats WHERE id=?", (chat_id,)).fetchone() is None:
            raise LookupError("Chat non trovata.")
        refs: dict[str, dict] = {}
        for row in c.execute(
            "SELECT meta FROM messages WHERE chat_id=? AND active=1 AND role IN ('assistant','tool') "
            "AND instr(meta, '#memory-')>0", (chat_id,),
        ):
            meta = db.jloads(row["meta"], {})
            if not isinstance(meta, dict) or not isinstance(meta.get("sources"), list):
                continue
            for ref in meta["sources"]:
                if (isinstance(ref, dict) and ref.get("kind") == "memory"
                        and isinstance(ref.get("ref"), str) and re.fullmatch(r"#memory-[0-9a-f]{32}", ref["ref"])
                        and isinstance(ref.get("path"), str)):
                    refs.setdefault(ref["ref"], ref)
        chunk_ids = [ref["chunk"] for ref in refs.values() if isinstance(ref.get("chunk"), str)]
        current = {r["id"]: dict(r) for r in c.execute(
            "SELECT id, content FROM memory_chunks WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(chunk_ids),))} if chunk_ids else {}
    details = {}
    for key, ref in refs.items():
        try:
            item = memory_files.read(ref["path"])
        except (LookupError, ValueError):
            details[key] = {"status": "unavailable", "path": ref["path"]}
            continue
        detail = {"path": item["path"], "name": item["name"], "folder": item["folder"]}
        chars = max(0, ref["chars"]) if type(ref.get("chars")) is int else 0
        if isinstance(ref.get("chunk"), str):
            whole = (current.get(ref["chunk"]) or {}).get("content")
        else:
            whole = item["body"].strip()
        text = whole[:chars] if whole is not None else None
        if text is None or hashlib.sha256(text.encode()).hexdigest() != ref.get("digest"):
            details[key] = {**detail, "status": "updated"}
            continue
        snippet = text[:1200].rstrip()
        details[key] = {**detail, "status": "available", "snippet": snippet + ("…" if len(snippet) < len(whole.strip()) else "")}
    return details
