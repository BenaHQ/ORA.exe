"""Ricordi globali o di progetto, con recupero lessicale e semantico."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing

from . import db, embeddings
from .evidence import Evidence
from .semantic_index import wake


VISIBLE = "(m.project_id IS NULL OR m.project_id = '' OR m.project_id = ?)"
LIMIT = 4000
STRONG_MATCH = 0.72
STOP_WORDS = set((
    "che per con non del dei dal una uno gli nel nella nei nelle alla delle come cosa quando dove perché "
    "sono siamo questo questa queste questi quale quali the and for with from are was were can you your this "
    "that have has into what when where how why tell about please help make fare devo posso voglio"
).split())


def enabled(opts: dict) -> bool:
    return opts.get("use_memory", True) is not False and "memory" in (opts.get("tools", ["memory"]) or [])


def clean(content: str) -> str:
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Il ricordo deve contenere del testo.")
    content = content.strip()
    if len(content) > LIMIT:
        raise ValueError(f"Un ricordo può contenere al massimo {LIMIT} caratteri.")
    return content


def add(content: str, project_id: str | None, *, source: str = "user",
        chat_id: str | None = None, pinned: bool = False) -> dict:
    content = clean(content)
    if source == "assistant":
        prior = db.row("SELECT * FROM memories WHERE project_id IS ? AND content=? COLLATE NOCASE",
                       (project_id, content))
        if prior:
            return prior
    mid = db.new_id()
    db.execute("INSERT INTO memories(id, content, project_id, source, created, pinned, chat_id) VALUES (?,?,?,?,?,?,?)",
               (mid, content, project_id, source, db.now(), int(pinned), chat_id))
    wake.set()
    return db.row("SELECT * FROM memories WHERE id=?", (mid,)) or {}


def index_batch(model: embeddings.Model) -> bool:
    with closing(db.connect()) as c:
        pending = c.execute(
            "SELECT m.id, m.content FROM memories m LEFT JOIN memory_vectors v ON v.memory_id=m.id AND v.revision=? "
            "WHERE v.memory_id IS NULL ORDER BY m.pinned DESC, m.created DESC, m.id LIMIT 8",
            (model.revision,),
        ).fetchall()
    if not pending:
        return False
    vectors = embeddings.encoder.encode(model, [embeddings.text_input(m["content"]) for m in pending])
    with closing(db.connect()) as c, c:
        c.executemany(
            "INSERT OR REPLACE INTO memory_vectors(memory_id, revision, vector) "
            "SELECT id, ?, ? FROM memories WHERE id=? AND content=?",
            [(model.revision, encoded, m["id"], m["content"]) for m, encoded in zip(pending, vectors, strict=True)],
        )
    return True


def _lexical(c: sqlite3.Connection, query: str, scope: str, args: tuple, limit: int) -> list[dict]:
    tokens = dict.fromkeys(w for w in re.findall(r"[^\W_]{2,}", query[:4000].lower()) if w not in STOP_WORDS)
    match = " OR ".join(f'"{w}"' for w in list(tokens)[:24])
    if not match:
        return []
    return [dict(row) for row in c.execute(
        "SELECT m.* FROM memory_fts JOIN memories AS m ON m.rowid=memory_fts.rowid "
        f"WHERE memory_fts MATCH ? AND {scope} "
        "ORDER BY bm25(memory_fts), m.pinned DESC, m.created DESC, m.id LIMIT ?",
        (match, *args, limit),
    )]


def _semantic(c: sqlite3.Connection, query: str, scope: str, args: tuple, limit: int) -> list[tuple[dict, float]]:
    model = embeddings.installed()
    if model is None:
        return []
    sql = ("FROM memory_vectors v JOIN memories m ON m.id=v.memory_id "
           f"WHERE v.revision=? AND {scope}")
    params = (model.revision, *args)
    if not c.execute(f"SELECT 1 {sql} LIMIT 1", params).fetchone():
        return []
    try:
        [query_vector] = embeddings.encoder.encode(model, [embeddings.text_input(query, query=True)])
    except embeddings.Unavailable:
        return []
    c.execute("BEGIN")
    try:
        ranked = embeddings.rank(query_vector, ((r["id"], r["vector"]) for r in c.execute(f"SELECT m.id, v.vector {sql}", params)), limit)
        if not ranked:
            return []
        if ranked[0][1] < STRONG_MATCH:
            ranked = ranked[:1]
        rows = {r["id"]: dict(r) for r in c.execute(
            "SELECT m.* FROM memories m WHERE m.id IN (SELECT value FROM json_each(?)) " + f"AND {scope}",
            (json.dumps([mid for mid, _ in ranked]), *args),
        )}
        return [(rows[mid], score) for mid, score in ranked if mid in rows]
    finally:
        c.rollback()


def search(query: str, project_id: str | None, *, limit: int = 8, archive_scope: str | None = None) -> list[dict]:
    if not query.strip() or limit <= 0:
        return []
    if archive_scope == "*":
        scope, args = "1", ()
    elif archive_scope is not None:
        scope, args = "COALESCE(m.project_id, '')=?", (archive_scope,)
    else:
        scope, args = VISIBLE, (project_id,)
    with closing(db.connect()) as c:
        semantic = _semantic(c, query, scope, args, limit) if any(ch.isalnum() for ch in query) else []
        lexical = _lexical(c, query, scope, args, limit)
    if not semantic:
        return lexical
    entries = {item["id"]: item for item in lexical}
    rank = {item["id"]: 1 / (12 + i) for i, item in enumerate(lexical, start=1)}
    for i, (item, score) in enumerate(semantic, start=1):
        mid = item["id"]
        entries[mid] = item if mid in entries else {**item, "semantic": True}
        rank[mid] = rank.get(mid, 0) + (1.10 if score >= STRONG_MATCH else 0.95) / (12 + i)
    return [entries[mid] for mid in sorted(entries, key=rank.__getitem__, reverse=True)[:limit]]


def _base(project_id: str | None) -> tuple[list[dict], list[dict]]:
    with closing(db.connect()) as c:
        pinned = [dict(row) for row in c.execute(
            f"SELECT m.* FROM memories AS m WHERE m.pinned=1 AND {VISIBLE} "
            "ORDER BY (m.project_id IS ?) DESC, m.created DESC, m.id LIMIT 12", (project_id, project_id),
        )]
        recent = [dict(row) for row in c.execute(
            f"SELECT m.* FROM memories AS m WHERE {VISIBLE} "
            "ORDER BY (m.project_id IS ?) DESC, m.created DESC, m.id LIMIT 4", (project_id, project_id),
        )]
    return pinned, recent


def source(item: dict, chars: int) -> dict:
    digest = hashlib.sha256(item["content"].encode()).hexdigest()
    ref = hashlib.sha256(f"{item['id']}:{digest}:{chars}".encode()).hexdigest()[:32]
    return {"kind": "memory", "ref": f"#memory-{ref}", "memory_id": item["id"], "digest": digest, "chars": chars}


def _render(items: list[dict]) -> Evidence:
    entries = {}
    for item in items:
        entries.setdefault(item["id"], item)
    budget = 6000
    lines = []
    sources = []
    for item in entries.values():
        if budget < 50:
            break
        text = item["content"][:min(1200, budget)].strip()
        sources.append(source(item, len(text)))
        if len(text) < len(item["content"]):
            text += "…"
        lines.append("- " + text)
        budget -= len(lines[-1]) + 1
    if not lines:
        return Evidence("", [])
    return Evidence("## Ricordi rilevanti\n" + "\n".join(lines), sources)


def prompt(query: str, project_id: str | None) -> Evidence:
    matches = search(query, project_id)
    pinned, recent = _base(project_id)
    return _render([*pinned, *matches, *recent])


def cli_context(query: str, project_id: str | None) -> tuple[Evidence, Evidence, str]:
    matches = search(query, project_id)
    pinned, recent = _base(project_id)
    base = pinned + recent
    known = {item["id"] for item in base}
    with closing(db.connect()) as c:
        entries = [tuple(row) for row in c.execute(
            f"SELECT id, content, pinned, project_id FROM memories m WHERE {VISIBLE} ORDER BY id", (project_id,),
        )]
    signature = hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode()).hexdigest()
    return _render(base), _render([item for item in matches if item["id"] not in known]), signature


def chat_sources(chat_id: str) -> dict[str, dict]:
    with closing(db.connect()) as c:
        c.execute("BEGIN")
        chat = c.execute("SELECT project_id FROM chats WHERE id=?", (chat_id,)).fetchone()
        if chat is None:
            raise LookupError("Chat non trovata.")
        refs = {}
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
                        and isinstance(ref.get("memory_id"), str)):
                    refs.setdefault(ref["ref"], ref)
        if not refs:
            return {}
        visible = {row["id"]: dict(row) for row in c.execute(
            "SELECT m.*, p.name AS project_name FROM memories m LEFT JOIN projects p ON p.id=m.project_id "
            f"WHERE m.id IN (SELECT value FROM json_each(?)) AND {VISIBLE}",
            (json.dumps(list({ref["memory_id"] for ref in refs.values()})), chat["project_id"]),
        )}
    details = {}
    for key, ref in refs.items():
        item = visible.get(ref["memory_id"])
        if item is None:
            details[key] = {"status": "unavailable"}
            continue
        detail = {"id": item["id"], "project_id": item["project_id"], "project_name": item["project_name"]}
        chars = ref.get("chars", 0)
        current = source(item, 0)
        if current["digest"] != ref.get("digest"):
            details[key] = {**detail, "status": "updated"}
            continue
        length = min(1200, max(0, chars)) if type(chars) is int else 0
        snippet = item["content"][:length].rstrip()
        if length < len(item["content"]):
            snippet += "…"
        details[key] = {**detail, "status": "available", "snippet": snippet}
    return details
