"""Memoria di Lumen: file Markdown per argomento, con `name` e `description` in testa (formato dell'export di Claude).

data/memory/
  profile.md, preferences.md      file nella radice: sempre interi nel prompt
  topics/ areas/ people/ …        categorie libere
  projects/<nome>/                memoria di un progetto (index.md lo descrive), consultabile anche da fuori
  .history/<percorso>/            versioni precedenti, salvate prima di ogni modifica

I file sono la fonte di verità; le tabelle memory_chunks* sono solo l'indice di ricerca.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import time
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any

from . import db
from .config import DATA_DIR

ROOT = DATA_DIR / "memory"
HISTORY = ".history"
PROJECTS = "projects"
HISTORY_KEEP = 20
FILE_LIMIT = 200_000
CHUNK = 1200
MAX_FILES = 3000
MAX_DEPTH = 6
STRONG_MATCH = 0.72
BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')
FRONT = re.compile(r"\A﻿?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
OPS = ("create", "write", "append", "replace", "describe", "delete")
CATEGORY_NAMES = {"topics": "Argomenti", "areas": "Aree", "people": "Persone", PROJECTS: "Progetti"}
STOP_WORDS = set((
    "che per con non del dei dal una uno gli nel nella nei nelle alla delle come cosa quando dove perché "
    "sono siamo questo questa queste questi quale quali the and for with from are was were can you your this "
    "that have has into what when where how why tell about please help make fare devo posso voglio"
).split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_chunks (
  id TEXT PRIMARY KEY, path TEXT NOT NULL, ord INTEGER NOT NULL, folder TEXT NOT NULL DEFAULT '',
  heading TEXT NOT NULL DEFAULT '', content TEXT NOT NULL, mtime REAL NOT NULL, size INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_chunks_path ON memory_chunks(path);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_chunk_fts USING fts5(heading, content, tokenize = 'unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS memory_chunk_fts_insert AFTER INSERT ON memory_chunks BEGIN
  INSERT INTO memory_chunk_fts(rowid, heading, content) VALUES (new.rowid, new.heading, new.content);
END;
CREATE TRIGGER IF NOT EXISTS memory_chunk_fts_update AFTER UPDATE OF heading, content ON memory_chunks BEGIN
  UPDATE memory_chunk_fts SET heading = new.heading, content = new.content WHERE rowid = old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS memory_chunk_fts_delete AFTER DELETE ON memory_chunks BEGIN
  DELETE FROM memory_chunk_fts WHERE rowid = old.rowid;
END;
CREATE TABLE IF NOT EXISTS memory_chunk_vectors (
  chunk_id TEXT PRIMARY KEY REFERENCES memory_chunks(id) ON DELETE CASCADE,
  revision TEXT NOT NULL,
  vector BLOB NOT NULL
);
"""

_lock = threading.RLock()
_meta_cache: dict[str, tuple[float, int, dict]] = {}


def init(c: sqlite3.Connection | None = None) -> None:
    c = c or db.conn()
    c.executescript(SCHEMA)
    columns = {row["name"] for row in c.execute("PRAGMA table_info(projects)")}
    if not columns:  # database senza progetti (server MCP avviato su dati nuovi)
        c.commit()
        return
    if "memory_folder" not in columns:
        c.execute("ALTER TABLE projects ADD COLUMN memory_folder TEXT")
    for row in c.execute("SELECT id, name FROM projects WHERE memory_folder IS NULL OR memory_folder=''").fetchall():
        c.execute("UPDATE projects SET memory_folder=? WHERE id=?", (folder_name(row["name"], row["id"]), row["id"]))
    c.commit()


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    """Query con una connessione propria: queste funzioni girano anche nei thread di asyncio.to_thread."""
    with closing(db.connect()) as c:
        return [dict(r) for r in c.execute(sql, params)]


def _exec(sql: str, params: tuple = ()) -> None:
    with closing(db.connect()) as c, c:
        c.execute(sql, params)


def _wake() -> None:
    try:
        from .semantic_index import wake
    except Exception:  # noqa: BLE001 - il server MCP non ha l'indicizzatore
        return
    wake.set()


# ---------------------------------------------------------------- percorsi e frontmatter
def folder_name(name: str, fallback: str = "progetto") -> str:
    """Nome di cartella sicuro per la memoria di un progetto."""
    clean = BAD_CHARS.sub("-", (name or "").replace("/", "-").replace("\\", "-")).strip().strip(".")
    clean = re.sub(r"\s+", " ", clean)[:80].strip()
    return clean or fallback


def safe_path(rel: str, *, folder: bool = False) -> tuple[str, Path]:
    """Percorso relativo normalizzato e assoluto. Solo .md dentro la radice, niente cartelle nascoste o `..`."""
    rel = str(rel or "").strip().replace("\\", "/").strip("/")
    if folder and rel == "":
        return "", ROOT
    parts = PurePosixPath(rel).parts
    if (not parts or len(parts) > MAX_DEPTH or len(rel) > 240 or BAD_CHARS.search(rel)
            or any(p in ("", ".", "..") or p.startswith(".") or p != p.strip() for p in parts)):
        raise ValueError(f"Percorso di memoria non valido: {rel or '(vuoto)'}")
    if not folder and not rel.lower().endswith(".md"):
        raise ValueError("I file di memoria sono file Markdown: il percorso deve finire con .md")
    path = ROOT.joinpath(*parts)
    root = ROOT.resolve()
    if os.path.commonpath([str(path.resolve()), str(root)]) != str(root):
        raise ValueError("Il percorso esce dalla cartella della memoria.")
    return "/".join(parts), path


def parse(text: str) -> tuple[dict[str, str], str]:
    m = FRONT.match(text)
    if not m:
        return {}, text.lstrip("﻿")
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        key, sep, value = line.partition(":")
        if not sep or not key.strip() or line[:1].isspace():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == '"':
            try:
                value = json.loads(value)
            except ValueError:
                value = value[1:-1]
        elif len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1].replace("''", "'")
        meta[key.strip()] = str(value)
    return meta, text[m.end():].lstrip("\r\n")


def render(meta: dict[str, str], body: str) -> str:
    keys = ["name", "description", *[k for k in meta if k not in ("name", "description")]]
    head = "".join(f"{k}: {json.dumps(str(meta.get(k) or ''), ensure_ascii=False)}\n" for k in keys)
    body = body.strip()
    return f"---\n{head}---\n\n{body}\n" if body else f"---\n{head}---\n"


def _stem(rel: str) -> str:
    return PurePosixPath(rel).stem


def _info(rel: str, path: Path, stat: os.stat_result) -> dict:
    hit = _meta_cache.get(rel)
    if hit and hit[0] == stat.st_mtime and hit[1] == stat.st_size:
        meta = hit[2]
    else:
        try:
            with path.open(encoding="utf-8", errors="replace") as f:
                head = f.read(4096)
        except OSError:
            head = ""
        meta, _ = parse(head)
        meta = {"name": meta.get("name") or _stem(rel), "description": meta.get("description", "")}
        _meta_cache[rel] = (stat.st_mtime, stat.st_size, meta)
    parts = rel.split("/")
    category = parts[0] if len(parts) > 1 else ""
    folder = parts[1] if parts[0] == PROJECTS and len(parts) > 2 else ""
    return {"path": rel, "name": meta["name"], "description": meta["description"], "size": stat.st_size,
            "mtime": stat.st_mtime, "category": category, "folder": folder}


def list_files() -> list[dict]:
    """Tutti i file .md della memoria, ordinati per percorso (le cartelle nascoste sono escluse)."""
    if not ROOT.is_dir():
        return []
    out = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        base = Path(dirpath)
        rel_dir = base.relative_to(ROOT).as_posix()
        depth = 0 if rel_dir == "." else rel_dir.count("/") + 1
        if depth >= MAX_DEPTH:
            dirnames[:] = []
        for name in sorted(filenames):
            if name.startswith(".") or not name.lower().endswith(".md"):
                continue
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            path = base / name
            try:
                stat = path.stat()
            except OSError:
                continue
            out.append(_info(rel, path, stat))
            if len(out) >= MAX_FILES:
                return out
    return out


def read(rel: str) -> dict:
    rel, path = safe_path(rel)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        stat = path.stat()
    except FileNotFoundError:
        raise LookupError(f"Il file di memoria {rel} non esiste.") from None
    meta, body = parse(text)
    info = _info(rel, path, stat)
    return {**info, "name": meta.get("name") or _stem(rel), "description": meta.get("description", ""),
            "body": body, "text": text}


def folders() -> list[dict]:
    """Cartelle dei progetti con la descrizione (da index.md) e i progetti Lumen collegati."""
    files = list_files()
    names = sorted({f["folder"] for f in files if f["folder"]}
                   | ({p.name for p in (ROOT / PROJECTS).iterdir() if p.is_dir() and not p.name.startswith(".")}
                      if (ROOT / PROJECTS).is_dir() else set()), key=str.casefold)
    linked: dict[str, list[dict]] = {}
    for p in _rows("SELECT id, name, memory_folder FROM projects"):
        linked.setdefault(p["memory_folder"] or "", []).append({"id": p["id"], "name": p["name"]})
    out = []
    for name in names:
        inside = [f for f in files if f["folder"] == name]
        index = next((f for f in inside if f["path"].endswith("/index.md")), None)
        out.append({"folder": name, "description": (index or {}).get("description", ""),
                    "files": len(inside), "projects": linked.get(name, [])})
    return out


def project_folder(project: dict | None) -> str:
    if not project:
        return ""
    folder = project.get("memory_folder")
    if not folder:
        rows = _rows("SELECT memory_folder FROM projects WHERE id=?", (project.get("id"),))
        folder = (rows[0] if rows else {}).get("memory_folder") or folder_name(project.get("name", ""), project.get("id") or "progetto")
    return folder


def link_project(project_id: str, folder: str) -> None:
    folder = folder_name(folder)
    if not _rows("SELECT 1 FROM projects WHERE id=?", (project_id,)):
        raise LookupError("Progetto non trovato.")
    _exec("UPDATE projects SET memory_folder=? WHERE id=?", (folder, project_id))


# ---------------------------------------------------------------- testo per il modello
def core_text(budget: int = 6000) -> tuple[str, list[dict]]:
    """File nella radice (profilo, preferenze…): sempre interi nel prompt, entro il budget."""
    blocks, sources = [], []
    for f in list_files():
        if f["category"] or budget < 200:
            continue
        try:
            item = read(f["path"])
        except (LookupError, ValueError):
            continue
        body = item["body"].strip()
        prefix = body[:max(0, budget - 120)]
        shown = prefix.rstrip() + "\n… (continua: leggi il file per intero)" if len(prefix) < len(body) else prefix
        block = f"### {item['path']} — {item['description']}\n{shown}" if item["description"] else f"### {item['path']}\n{shown}"
        blocks.append(block)
        sources.append(file_source(item, prefix))
        budget -= len(block) + 2
    return "\n\n".join(blocks), sources


def index_text(project: str = "", budget: int = 5000) -> str:
    """Indice dei file (non della radice): per il progetto corrente ogni file, per gli altri una riga per cartella."""
    files = [f for f in list_files() if f["category"]]
    if not files:
        return ""
    groups: dict[str, list[dict]] = {}
    projects: dict[str, list[dict]] = {}
    for f in files:
        if f["folder"]:
            projects.setdefault(f["folder"], []).append(f)
        else:
            groups.setdefault(f["category"], []).append(f)

    def line(f: dict) -> str:
        return f"- {f['path']} — {f['description']}" if f["description"] else f"- {f['path']}"

    def project_line(name: str, items: list[dict]) -> str:
        index = next((f for f in items if f["path"].endswith("/index.md")), None)
        desc = (index or {}).get("description") or ""
        return f"- {PROJECTS}/{name}/ — {desc} ({len(items)} file)" if desc else f"- {PROJECTS}/{name}/ ({len(items)} file)"

    def build(collapse: bool) -> str:
        out = []
        if project and project in projects:
            out.append(f"Progetto di questa chat ({PROJECTS}/{project}/):")
            out += [line(f) for f in projects[project]]
        for cat, items in groups.items():
            if collapse:
                names = ", ".join(_stem(f["path"]) for f in items[:30])
                out.append(f"- {cat}/ — {len(items)} file: {names}")
            else:
                out += [line(f) for f in items]
        others = [(n, items) for n, items in projects.items() if n != project]
        if others:
            out.append("Altri progetti (consultabili con memory_read sulla cartella):")
            out += [project_line(n, items) for n, items in others]
        return "\n".join(out)

    text = build(False)
    if len(text) > budget:
        text = build(True)
    if len(text) > budget:
        text = text[:budget].rsplit("\n", 1)[0] + "\n- … (indice troncato: usa memory_read su una cartella)"
    return text


def listing(rel: str = "") -> str:
    """Elenco di una cartella con le descrizioni, per memory_read su una cartella."""
    rel, _ = safe_path(rel, folder=True)
    prefix = f"{rel}/" if rel else ""
    files = [f for f in list_files() if f["path"].startswith(prefix)]
    if not files:
        raise LookupError(f"La cartella di memoria {rel or '(radice)'} è vuota o non esiste.")
    lines = [f"Cartella {rel or '(radice della memoria)'}:"]
    lines += [f"- {f['path']} — {f['description']}" if f["description"] else f"- {f['path']}" for f in files]
    return "\n".join(lines)


def file_source(item: dict, shown: str) -> dict:
    digest = hashlib.sha256(shown.encode()).hexdigest()
    ref = hashlib.sha256(f"{item['path']}:{digest}".encode()).hexdigest()[:32]
    return {"kind": "memory", "ref": f"#memory-{ref}", "path": item["path"], "digest": digest, "chars": len(shown)}


def chunk_source(chunk: dict) -> dict:
    digest = hashlib.sha256(chunk["content"].encode()).hexdigest()
    ref = hashlib.sha256(f"{chunk['id']}:{digest}".encode()).hexdigest()[:32]
    return {"kind": "memory", "ref": f"#memory-{ref}", "path": chunk["path"], "chunk": chunk["id"],
            "digest": digest, "chars": len(chunk["content"])}


# ---------------------------------------------------------------- indice di ricerca
def chunks(body: str) -> list[str]:
    """Blocchi di al massimo CHUNK caratteri, divisi per titoli e paragrafi (poi per righe)."""
    pieces: list[str] = []
    for block in re.split(r"\n(?=#{1,6}\s)|\n[ \t]*\n", body):
        block = block.strip()
        while len(block) > CHUNK:
            cut = block.rfind("\n", 0, CHUNK)
            if cut < CHUNK // 3:
                cut = block.rfind(" ", 0, CHUNK)
            if cut < CHUNK // 3:
                cut = CHUNK
            pieces.append(block[:cut].strip())
            block = block[cut:].strip()
        if block:
            pieces.append(block)
    out: list[str] = []
    for piece in pieces:
        if out and len(out[-1]) + len(piece) + 2 <= CHUNK:
            out[-1] += "\n\n" + piece
        else:
            out.append(piece)
    return out


def signature(files: list[dict] | None = None) -> str:
    files = list_files() if files is None else files
    return hashlib.sha256(json.dumps([(f["path"], f["mtime"], f["size"]) for f in files]).encode()).hexdigest()


def sync() -> bool:
    """Allinea l'indice di ricerca ai file. Restituisce True se qualcosa è cambiato."""
    files = {f["path"]: f for f in list_files()}
    changed = False
    with _lock, closing(db.connect()) as c, c:
        known = {r["path"]: (r["mtime"], r["size"]) for r in c.execute(
            "SELECT path, MAX(mtime) AS mtime, MAX(size) AS size FROM memory_chunks GROUP BY path")}
        for gone in known.keys() - files.keys():
            c.execute("DELETE FROM memory_chunks WHERE path=?", (gone,))
            changed = True
        for rel, f in files.items():
            if known.get(rel) == (f["mtime"], f["size"]):
                continue
            try:
                item = read(rel)
            except (LookupError, ValueError):
                continue
            heading = f"{item['name']} — {item['description']}" if item["description"] else item["name"]
            pieces = chunks(item["body"][:FILE_LIMIT]) or [""]
            rows = []
            for i, content in enumerate(pieces):
                cid = hashlib.sha256(f"{rel}\0{i}\0{heading}\0{content}".encode()).hexdigest()[:32]
                rows.append((cid, rel, i, f["folder"], heading, content, f["mtime"], f["size"]))
            ids = [r[0] for r in rows]
            c.execute("DELETE FROM memory_chunks WHERE path=? AND id NOT IN (SELECT value FROM json_each(?))",
                      (rel, json.dumps(ids)))
            c.executemany("INSERT OR IGNORE INTO memory_chunks(id, path, ord, folder, heading, content, mtime, size) "
                          "VALUES (?,?,?,?,?,?,?,?)", rows)
            c.execute("UPDATE memory_chunks SET mtime=?, size=?, folder=? WHERE path=?", (f["mtime"], f["size"], f["folder"], rel))
            changed = True
    if changed:
        _wake()
    return changed


def index_batch(model) -> bool:
    from . import embeddings
    with closing(db.connect()) as c:
        pending = c.execute(
            "SELECT m.id, m.heading, m.content FROM memory_chunks m "
            "LEFT JOIN memory_chunk_vectors v ON v.chunk_id=m.id AND v.revision=? "
            "WHERE v.chunk_id IS NULL ORDER BY m.path, m.ord LIMIT 8", (model.revision,),
        ).fetchall()
    if not pending:
        return False
    vectors = embeddings.encoder.encode(model, [embeddings.text_input(f"{m['heading']}\n{m['content']}") for m in pending])
    with closing(db.connect()) as c, c:
        c.executemany(
            "INSERT OR REPLACE INTO memory_chunk_vectors(chunk_id, revision, vector) "
            "SELECT id, ?, ? FROM memory_chunks WHERE id=?",
            [(model.revision, encoded, m["id"]) for m, encoded in zip(pending, vectors, strict=True)],
        )
    return True


def _scope(folders: set[str] | None) -> tuple[str, tuple]:
    if folders is None:
        return "1", ()
    return "m.folder IN (SELECT value FROM json_each(?))", (json.dumps(sorted(folders)),)


def _lexical(c: sqlite3.Connection, query: str, folders: set[str] | None, limit: int) -> list[dict]:
    tokens = dict.fromkeys(w for w in re.findall(r"[^\W_]{2,}", query[:4000].lower()) if w not in STOP_WORDS)
    match = " OR ".join(f'"{w}"' for w in list(tokens)[:24])
    if not match:
        return []
    scope, args = _scope(folders)
    return [dict(row) for row in c.execute(
        "SELECT m.* FROM memory_chunk_fts JOIN memory_chunks AS m ON m.rowid=memory_chunk_fts.rowid "
        f"WHERE memory_chunk_fts MATCH ? AND {scope} ORDER BY bm25(memory_chunk_fts), m.path, m.ord LIMIT ?",
        (match, *args, limit),
    )]


def _semantic(c: sqlite3.Connection, query: str, folders: set[str] | None, limit: int) -> list[tuple[dict, float]]:
    from . import embeddings
    model = embeddings.installed()
    if model is None:
        return []
    scope, args = _scope(folders)
    sql = f"FROM memory_chunk_vectors v JOIN memory_chunks m ON m.id=v.chunk_id WHERE v.revision=? AND {scope}"
    params = (model.revision, *args)
    if not c.execute(f"SELECT 1 {sql} LIMIT 1", params).fetchone():
        return []
    try:
        [vector] = embeddings.encoder.encode(model, [embeddings.text_input(query, query=True)])
    except embeddings.Unavailable:
        return []
    ranked = embeddings.rank(vector, ((r["id"], r["vector"]) for r in c.execute(f"SELECT m.id, v.vector {sql}", params)), limit)
    if not ranked:
        return []
    if ranked[0][1] < STRONG_MATCH:
        ranked = ranked[:1]
    rows = {r["id"]: dict(r) for r in c.execute(
        "SELECT m.* FROM memory_chunks m WHERE m.id IN (SELECT value FROM json_each(?))",
        (json.dumps([cid for cid, _ in ranked]),))}
    return [(rows[cid], score) for cid, score in ranked if cid in rows]


def search(query: str, folders: set[str] | None = None, *, limit: int = 8, semantic: bool = True) -> list[dict]:
    """Blocchi pertinenti. `folders`: cartelle di progetto ammesse ('' = memoria generale); None = tutte."""
    if not query.strip() or limit <= 0:
        return []
    with closing(db.connect()) as c:
        found = _semantic(c, query, folders, limit) if semantic and any(ch.isalnum() for ch in query) else []
        lexical = _lexical(c, query, folders, limit)
    if not found:
        return lexical
    entries = {item["id"]: item for item in lexical}
    rank = {item["id"]: 1 / (12 + i) for i, item in enumerate(lexical, start=1)}
    for i, (item, score) in enumerate(found, start=1):
        entries[item["id"]] = entries.get(item["id"]) or {**item, "semantic": True}
        rank[item["id"]] = rank.get(item["id"], 0) + (1.10 if score >= STRONG_MATCH else 0.95) / (12 + i)
    return [entries[cid] for cid in sorted(entries, key=rank.__getitem__, reverse=True)[:limit]]


def search_text(query: str, *, semantic: bool = True, limit: int = 8) -> tuple[str, list[dict]]:
    sync()
    hits = search(query, None, limit=limit, semantic=semantic)
    if not hits:
        return "Nessun ricordo pertinente.", []
    blocks = [f"[{h['path']}] {h['heading']}\n{h['content']}" for h in hits]
    return "\n\n---\n\n".join(blocks), [{**chunk_source(h), "via": "search"} for h in hits]


def read_text(rel: str = "") -> tuple[str, list[dict]]:
    """memory_read: un file intero oppure l'elenco di una cartella."""
    rel = str(rel or "").strip().replace("\\", "/").strip("/")
    if not rel or not rel.lower().endswith(".md"):
        return listing(rel), []
    item = read(rel)
    head = f"# {item['path']}\nname: {item['name']}\ndescription: {item['description']}\n\n"
    body = item["body"].strip()
    shown = body if len(body) <= FILE_LIMIT else body[:FILE_LIMIT] + "\n… (file troncato)"
    return head + shown, [{**file_source(item, body[:1200]), "via": "search"}]


# ---------------------------------------------------------------- modifiche
def _text(value: Any, field: str, *, required: bool = True) -> str:
    if value is None or value == "":
        if required:
            raise ValueError(f"Manca il campo «{field}».")
        return ""
    if not isinstance(value, str):
        raise ValueError(f"Il campo «{field}» deve essere testo.")
    return value


def _once(body: str, needle: str, what: str) -> int:
    count = body.count(needle)
    if count == 0:
        raise ValueError(f"{what} non si trova nel file.")
    if count > 1:
        raise ValueError(f"{what} compare {count} volte: aggiungi un po' di contesto perché sia unico.")
    return body.index(needle)


def plan(change: dict) -> tuple[str, Path, str | None, str | None]:
    """(percorso, file, testo prima, testo dopo) di una modifica, senza scrivere. Solleva ValueError se non applicabile."""
    if not isinstance(change, dict):
        raise ValueError("Modifica non valida.")
    op = change.get("op")
    if op not in OPS:
        raise ValueError(f"Operazione sconosciuta: {op!r}.")
    rel, path = safe_path(_text(change.get("path"), "path"))
    before = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
    return rel, path, before, edit_text(op, rel, before, change)


def edit_text(op: str, rel: str, before: str | None, change: dict) -> str | None:
    """Testo del file dopo la modifica (None = eliminato). Condiviso con il file privato."""
    if op in ("create", "write"):
        if op == "create" and before is not None:
            raise ValueError(f"Il file {rel} esiste già: aggiungi testo o sostituiscine una parte.")
        meta = parse(before)[0] if before is not None else {}
        body = _text(change.get("text", change.get("content")), "text")
        meta["name"] = str(change.get("name") or meta.get("name") or _stem(rel))
        meta["description"] = str(change.get("description") or meta.get("description") or "")
        after = render(meta, body)
    elif before is None:
        raise ValueError(f"Il file {rel} non esiste.")
    else:
        meta, body = parse(before)
        if not FRONT.match(before):
            meta = {"name": _stem(rel), "description": ""}
        if op == "append":
            text = _text(change.get("text"), "text").strip("\n")
            anchor = _text(change.get("after"), "after", required=False)
            if anchor:
                end = _once(body, anchor, "Il testo dopo cui aggiungere") + len(anchor)
                newline = body.find("\n", end)
                end = len(body) if newline < 0 else newline
                body = body[:end].rstrip("\n") + "\n" + text + body[end:]
            else:
                last = body.rstrip().rsplit("\n", 1)[-1].lstrip()
                joiner = "\n" if last[:2] in ("- ", "* ") and text.lstrip()[:2] in ("- ", "* ") else "\n\n"
                body = body.rstrip() + (joiner if body.strip() else "") + text
        elif op == "replace":
            old = _text(change.get("old"), "old")
            new = _text(change.get("new"), "new", required=False)
            start = _once(body, old, "Il testo da sostituire")
            body = body[:start] + new + body[start + len(old):]
            if not new:
                body = re.sub(r"\n{3,}", "\n\n", re.sub(r"(?m)^[ \t]*\n(?=[ \t]*\n)", "", body))
                body = re.sub(r"(?m)^(- .*)\n\n(?=- )", r"\1\n", body)
        elif op == "describe":
            meta["description"] = _text(change.get("description"), "description")
            if change.get("name"):
                meta["name"] = str(change["name"])
        if op == "delete":
            return None
        after = render(meta, body)
    if len(after) > FILE_LIMIT:
        raise ValueError(f"Il file {rel} supererebbe {FILE_LIMIT:,} caratteri.".replace(",", "."))
    return after


def preview(change: dict) -> dict:
    try:
        rel, _, before, after = plan(change)
    except (ValueError, OSError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "path": rel, "before": before, "after": after}


def _snapshot(rel: str, text: str) -> None:
    folder = ROOT / HISTORY / rel
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
    (folder / f"{stamp}.md").write_text(text, encoding="utf-8")
    old = sorted(folder.glob("*.md"))
    for extra in old[:-HISTORY_KEEP]:
        extra.unlink(missing_ok=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def apply(change: dict) -> dict:
    """Applica una modifica, salvando prima la versione precedente nella cronologia."""
    with _lock:
        rel, path, before, after = plan(change)
        if before is not None:
            if before == after:
                return {"path": rel, "op": change["op"], "changed": False}
            _snapshot(rel, before)
        if after is None:
            path.unlink()
            _prune(path.parent)
        else:
            _write(path, after)
        _meta_cache.pop(rel, None)
    sync()
    return {"path": rel, "op": change["op"], "changed": True}


def _prune(folder: Path) -> None:
    root = ROOT.resolve()
    while folder.resolve() != root and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def save(rel: str, *, name: str, description: str, body: str, create: bool = False) -> dict:
    return apply({"op": "create" if create else "write", "path": rel, "name": name.strip(),
                  "description": description.strip(), "text": body if body.strip() else " "})


def history(rel: str) -> list[dict]:
    rel, _ = safe_path(rel)
    folder = ROOT / HISTORY / rel
    if not folder.is_dir():
        return []
    out = []
    for f in sorted(folder.glob("*.md"), reverse=True):
        stat = f.stat()
        out.append({"id": f.stem, "mtime": stat.st_mtime, "size": stat.st_size})
    return out


def version(rel: str, vid: str) -> str:
    rel, _ = safe_path(rel)
    if not re.fullmatch(r"\d{8}-\d{6}-\d{9}", vid or ""):
        raise ValueError("Versione non valida.")
    f = ROOT / HISTORY / rel / f"{vid}.md"
    if not f.is_file():
        raise LookupError("Versione non trovata.")
    return f.read_text(encoding="utf-8", errors="replace")


def restore(rel: str, vid: str) -> dict:
    text = version(rel, vid)
    with _lock:
        rel, path = safe_path(rel)
        if path.is_file():
            _snapshot(rel, path.read_text(encoding="utf-8", errors="replace"))
        _write(path, text)
        _meta_cache.pop(rel, None)
    sync()
    return {"path": rel}


# ---------------------------------------------------------------- import e migrazione
def import_zip(data: bytes, *, max_bytes: int = 40 * 1024 * 1024) -> dict:
    """Importa un export di memoria (zip di file .md, come quello di Claude)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("Il file non è uno zip valido.") from None
    entries = [i for i in archive.infolist() if not i.is_dir()]
    if len(entries) > MAX_FILES:
        raise ValueError(f"Lo zip contiene troppi file (massimo {MAX_FILES}).")
    split = [(i, PurePosixPath(i.filename.replace("\\", "/")).parts) for i in entries]
    tops = {parts[0] for _, parts in split if parts}
    strip = len(tops) == 1 and all(len(parts) > 1 for _, parts in split)
    result = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0, "linked": []}
    total = 0
    imported_folders: set[str] = set()
    with _lock:
        for info, parts in split:
            parts = parts[1:] if strip else parts
            rel = "/".join(parts)
            if not rel.lower().endswith(".md"):
                result["skipped"] += 1
                continue
            try:
                rel, path = safe_path(rel)
            except ValueError:
                result["skipped"] += 1
                continue
            total += info.file_size
            if info.file_size > FILE_LIMIT * 4 or total > max_bytes:
                result["skipped"] += 1
                continue
            with archive.open(info) as f:
                raw = f.read(FILE_LIMIT * 4 + 1)
            text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
            if path.is_file():
                current = path.read_text(encoding="utf-8", errors="replace")
                if current == text:
                    result["unchanged"] += 1
                    continue
                _snapshot(rel, current)
                result["updated"] += 1
            else:
                result["created"] += 1
            _write(path, text)
            _meta_cache.pop(rel, None)
            bits = rel.split("/")
            if bits[0] == PROJECTS and len(bits) > 2:
                imported_folders.add(bits[1])
    for folder in sorted(imported_folders):
        for p in _rows("SELECT id, name, memory_folder FROM projects"):
            if folder.casefold() in (p["name"].casefold(), (p["memory_folder"] or "").casefold()):
                _exec("UPDATE projects SET memory_folder=? WHERE id=?", (folder, p["id"]))
                result["linked"].append({"folder": folder, "project": p["name"]})
    sync()
    return result


def migrate_legacy() -> int:
    """Una sola volta: i ricordi della vecchia memoria (tabella memories) diventano file."""
    marker = ROOT / HISTORY / "legacy-migrated"
    if marker.exists():
        return 0
    try:
        rows = _rows("SELECT m.content, m.project_id, m.created, p.name AS project_name, p.memory_folder "
                       "FROM memories m LEFT JOIN projects p ON p.id=m.project_id ORDER BY m.created, m.id")
    except sqlite3.Error:
        rows = []
    groups: dict[str, list[str]] = {}
    for r in rows:
        folder = (r["memory_folder"] or folder_name(r["project_name"])) if r["project_name"] else ""
        text = r["content"].strip().replace("\n", "\n  ")
        groups.setdefault(folder, []).append(f"- {text}")
    for folder, lines in groups.items():
        rel = f"{PROJECTS}/{folder}/notes.md" if folder else "topics/notes.md"
        _, path = safe_path(rel)
        if path.is_file():
            apply({"op": "append", "path": rel, "text": "\n".join(lines)})
        else:
            apply({"op": "create", "path": rel, "name": "notes",
                   "description": "Notes saved by the previous Lumen memory", "text": "\n".join(lines)})
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(str(len(rows)), encoding="utf-8")
    return len(rows)
