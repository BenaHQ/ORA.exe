"""Passaggi degli allegati associati alla versione attiva della conversazione."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass

from . import db, embeddings, folder_access, rag
from .evidence import Evidence, file_link, file_source

INLINE_BYTES = 2400
MAX_CONTEXT_BYTES = 16_000
STOP_WORDS = set(("altro allegato allegati anche avere che chi come cosa dal dalla dei del della delle dello di el gli hai ha ho il "
                  "in la le lo mi nel nella nelle no non ora per puoi quale quali quello questo questa quel se sia si tra un una "
                  "and are can could did does for from has have how is it of on or please tell that the this to was were what "
                  "which will with would pagina pagine page pages").split())
PAGE = re.compile(r"\b(?:pagina|page|pag\.)\s*(\d{1,6})\b", re.IGNORECASE)
ACTIVE_SCOPE = (
    "EXISTS (SELECT 1 FROM messages m WHERE m.attachment_key=p.attachment_key AND m.chat_id=? "
    "AND m.active=1 AND (p.inline=0 OR m.compacted=1))"
)
BATCH_SIZE = 8


@dataclass(frozen=True)
class Passage:
    path: str
    page: int | None
    ocr: bool
    text: str
    sha256: str | None = None
    inline: bool = False


def init(c: sqlite3.Connection) -> None:
    c.executescript("""
    CREATE INDEX IF NOT EXISTS idx_messages_attachment ON messages(attachment_key) WHERE attachment_key IS NOT NULL;
    CREATE TABLE IF NOT EXISTS attachment_passages (
      id INTEGER PRIMARY KEY, attachment_key TEXT NOT NULL, path TEXT NOT NULL,
      page INTEGER, ocr INTEGER NOT NULL, text TEXT NOT NULL, sha256 TEXT, inline INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS attachment_vectors (
      passage_id INTEGER PRIMARY KEY REFERENCES attachment_passages(id) ON DELETE CASCADE,
      revision TEXT NOT NULL, vector BLOB NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_attachment_passages_key ON attachment_passages(attachment_key, page, id);
    CREATE VIRTUAL TABLE IF NOT EXISTS attachment_fts USING fts5(
      text, content='attachment_passages', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
    );
    CREATE TRIGGER IF NOT EXISTS attachment_fts_insert AFTER INSERT ON attachment_passages BEGIN
      INSERT INTO attachment_fts(rowid, text) VALUES (new.id, new.text);
    END;
    CREATE TRIGGER IF NOT EXISTS attachment_fts_delete AFTER DELETE ON attachment_passages BEGIN
      INSERT INTO attachment_fts(attachment_fts, rowid, text) VALUES ('delete', old.id, old.text);
    END;
    CREATE TRIGGER IF NOT EXISTS attachment_passages_release AFTER DELETE ON messages
    WHEN old.attachment_key IS NOT NULL AND NOT EXISTS (
      SELECT 1 FROM messages WHERE attachment_key=old.attachment_key
    ) BEGIN
      DELETE FROM attachment_passages WHERE attachment_key=old.attachment_key;
    END;
    """)
    columns = {row["name"] for row in c.execute("PRAGMA table_info(attachment_passages)")}
    if "sha256" not in columns:
        c.execute("ALTER TABLE attachment_passages ADD COLUMN sha256 TEXT")
    if "inline" not in columns:
        c.execute("ALTER TABLE attachment_passages ADD COLUMN inline INTEGER NOT NULL DEFAULT 0")


def passages(path: str, file: str | rag.PdfText, *, inline: bool = False) -> list[Passage]:
    if isinstance(file, rag.PdfText):
        return [Passage(path, n, bool(file.recognized.get(n)), text, file.sha256, inline)
                for n in file.embedded if n not in file.pending
                for text in rag.chunk(file.page_text(n), size=1100, overlap=140)]
    return [Passage(path, None, False, text, inline=inline) for text in rag.chunk(file, size=1100, overlap=140)]


def store(c: sqlite3.Connection, key: str, items: list[Passage]) -> None:
    c.executemany("INSERT INTO attachment_passages(attachment_key, path, page, ocr, text, sha256, inline) VALUES(?,?,?,?,?,?,?)",
                  [(key, item.path, item.page, item.ocr, item.text, item.sha256, item.inline) for item in items])


def _access(c: sqlite3.Connection, chat_id: str) -> Callable[[str], bool]:
    from .tools import workspace_root

    record = c.execute("SELECT p.* FROM chats c LEFT JOIN projects p ON p.id=c.project_id WHERE c.id=?", (chat_id,)).fetchone()
    if record is None:
        return lambda _: False
    project = dict(record) if record["id"] else None
    policy = folder_access.for_project(project)
    if policy is None:
        return lambda _: True
    root = workspace_root(chat_id, project)

    def readable(path: str) -> bool:
        try:
            folder_access.checked_target(root.resolve(), path, policy)
        except (OSError, ValueError, RuntimeError):
            return False
        return True

    return readable


def _index(model: embeddings.Model, rows: list[sqlite3.Row], *, cancelled: Callable[[], bool]) -> None:
    if not rows or cancelled():
        return
    distinct = list(dict.fromkeys(row["text"] for row in rows))
    encoded = embeddings.encoder.encode(model, [embeddings.text_input(text) for text in distinct])
    if cancelled():
        return
    by_text = dict(zip(distinct, encoded, strict=True))
    with closing(db.connect()) as c, c:
        c.executemany(
            "INSERT OR REPLACE INTO attachment_vectors(passage_id, revision, vector) "
            "SELECT id, ?, ? FROM attachment_passages WHERE id=? AND attachment_key=? AND text=?",
            [(model.revision, by_text[row["text"]], row["id"], row["attachment_key"], row["text"]) for row in rows],
        )


def index_batch(model: embeddings.Model, *, cancelled: Callable[[], bool]) -> bool:
    rows = []
    seen = set()
    visibility: dict[tuple[str, str], bool] = {}
    readers: dict[str, Callable[[str], bool]] = {}
    with closing(db.connect()) as c:
        candidates = c.execute(
            "SELECT p.id, p.attachment_key, p.path, p.text, m.chat_id FROM attachment_passages p "
            "JOIN messages m ON m.attachment_key=p.attachment_key AND m.active=1 "
            "LEFT JOIN attachment_vectors v ON v.passage_id=p.id AND v.revision=? "
            "WHERE v.passage_id IS NULL ORDER BY p.id", (model.revision,),
        )
        for row in candidates:
            if cancelled():
                return False
            if row["id"] in seen:
                continue
            chat_id, path = row["chat_id"], row["path"]
            if chat_id not in readers:
                readers[chat_id] = _access(c, chat_id)
            if (chat_id, path) not in visibility:
                visibility[chat_id, path] = readers[chat_id](path)
            if visibility[chat_id, path]:
                seen.add(row["id"])
                rows.append(row)
                if len(rows) == BATCH_SIZE:
                    break
    _index(model, rows, cancelled=cancelled)
    return bool(rows) and not cancelled()


def _semantic(c: sqlite3.Connection, query: str, where: str, args: tuple,
              lexical: list[dict], cancelled: Callable[[], bool]) -> list[tuple[dict, float]]:
    model = embeddings.installed()
    if model is None or cancelled():
        return []
    candidates = c.execute(
        "SELECT p.id, p.attachment_key, p.text FROM attachment_passages p "
        "LEFT JOIN attachment_vectors v ON v.passage_id=p.id AND v.revision=? "
        f"WHERE {where} AND v.passage_id IS NULL GROUP BY p.text ORDER BY min(p.id)",
        (model.revision, *args),
    ).fetchall()
    preferred = {row["id"]: i for i, row in enumerate(lexical)}
    prioritized = sorted((row for row in candidates if row["id"] in preferred), key=lambda row: preferred[row["id"]])
    rest = [row for row in candidates if row["id"] not in preferred]
    # Il primo turno distribuisce il lavoro tra inizio e fine. L’indice in background completa il resto.
    slots = BATCH_SIZE - min(len(prioritized), BATCH_SIZE // 2)
    if len(rest) > slots:
        rest = [rest[round(i * (len(rest) - 1) / (slots - 1))] for i in range(slots)]
    batch = (prioritized[:BATCH_SIZE // 2] + rest + prioritized[BATCH_SIZE // 2:])[:BATCH_SIZE]
    try:
        _index(model, batch, cancelled=cancelled)
        if cancelled():
            return []
        [encoded] = embeddings.encoder.encode(model, [embeddings.text_input(query, query=True)])
    except embeddings.Unavailable:
        return []
    c.execute("BEGIN")
    try:
        vectors = c.execute(
            "SELECT min(p.id) AS id, v.vector FROM attachment_vectors v "
            f"JOIN attachment_passages p ON p.id=v.passage_id WHERE v.revision=? AND {where} "
            "GROUP BY v.vector ORDER BY min(p.id)", (model.revision, *args),
        )
        scores = dict(embeddings.rank(encoded, ((row["id"], row["vector"]) for row in vectors), 8))
        if not scores:
            return []
        sources = {row["id"]: dict(row) for row in c.execute(
            "SELECT p.* FROM attachment_passages p WHERE p.id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(scores)),),
        )}
        return [(sources[id], score) for id, score in scores.items()]
    finally:
        c.rollback()


def _merge(lexical: list[dict], semantic: list[tuple[dict, float]]) -> list[dict]:
    ranked = {}
    weights = {}
    for i, row in enumerate(lexical, start=1):
        key = row["id"]
        ranked[key] = row
        weights[key] = 1 / (12 + i)
    weight = 1.10 if semantic[0][1] >= 0.72 else 0.95
    for i, (row, _) in enumerate(semantic, start=1):
        key = row["id"]
        ranked.setdefault(key, row)
        weights[key] = weights.get(key, 0) + weight / (12 + i)
    return [ranked[key] for key in sorted(ranked, key=weights.__getitem__, reverse=True)[:8]]


def retrieve(chat_id: str, query: str, user_id: str, *, accept: Callable[[str], bool] | None = None,
             cancelled: Callable[[], bool] | None = None) -> list[dict]:
    with closing(db.connect()) as c:
        return _retrieve(c, chat_id, query, user_id, accept=accept, cancelled=cancelled or (lambda: False))


def _retrieve(c: sqlite3.Connection, chat_id: str, query: str, user_id: str, *,
              accept: Callable[[str], bool] | None, cancelled: Callable[[], bool]) -> list[dict]:
    def rows(sql: str, args: tuple) -> list[dict]:
        return [dict(row) for row in c.execute(sql, args)]

    if cancelled():
        return []
    terms = [word for word in dict.fromkeys(re.findall(r"[^\W_]{2,}", query.casefold()))
             if word not in STOP_WORDS and not word.isdecimal()][:18]
    search = " OR ".join(f'"{word}"' for word in terms)
    requested = PAGE.search(query)
    page = int(requested[1]) if requested else None
    paths = [row["path"] for row in rows(
        f"SELECT DISTINCT p.path FROM attachment_passages AS p WHERE {ACTIVE_SCOPE}", (chat_id,),
    )]
    folded = query.casefold()
    named = [path for path in paths if re.search(
        r"(?<![\w.])" + re.escape(path.replace("\\", "/").rsplit("/", 1)[-1].casefold()) + r"(?![\w.])", folded,
    )]
    readable = _access(c, chat_id)
    allowed = [path for path in named or paths if readable(path) and (accept is None or accept(path))]
    if not allowed:
        return []
    path_sql = " AND p.path IN (SELECT value FROM json_each(?))"
    path_args = (json.dumps(allowed, ensure_ascii=False),)
    selected = "p.attachment_key=(SELECT attachment_key FROM messages WHERE chat_id=? AND id=? AND active=1)"
    page_sql = " AND p.page=?" if page else ""
    page_arg = (page,) if page else ()
    where = f"{ACTIVE_SCOPE}{path_sql}{page_sql}"
    args = (chat_id, *path_args, *page_arg)
    lexical = []
    if search:
        lexical = rows(
            "SELECT p.*, snippet(attachment_fts, 0, '', '', ' … ', 66) AS excerpt "
            "FROM attachment_fts JOIN attachment_passages AS p ON p.id=attachment_fts.rowid "
            f"WHERE attachment_fts MATCH ? AND {where} "
            f"ORDER BY ({selected}) DESC, attachment_fts.rank, p.id DESC LIMIT 8",
            (search, *args, chat_id, user_id),
        )
        if not page:
            semantic = _semantic(c, query, where, args, lexical, cancelled)
            if cancelled():
                return []
            # Il modello può avere impiegato qualche secondo: rileggi i permessi e la versione attiva.
            readable = _access(c, chat_id)
            active = {row["attachment_key"] for row in rows(
                "SELECT DISTINCT attachment_key FROM messages WHERE chat_id=? AND active=1",
                (chat_id,),
            )}
            visible = {path for path in allowed if readable(path) and (accept is None or accept(path))}
            lexical = [r for r in lexical if r["path"] in visible and r["attachment_key"] in active]
            semantic = [(r, score) for r, score in semantic if r["path"] in visible and r["attachment_key"] in active]
            if semantic:
                return _merge(lexical, semantic)
            path_args = (json.dumps(list(visible), ensure_ascii=False),)
    if lexical:
        return lexical
    if page:
        return rows(f"SELECT p.* FROM attachment_passages AS p WHERE {where} "
                    f"ORDER BY ({selected}) DESC, p.id LIMIT 8", (*args, chat_id, user_id))
    if named:
        return rows(f"SELECT p.* FROM attachment_passages AS p WHERE {ACTIVE_SCOPE}{path_sql} "
                    f"ORDER BY ({selected}) DESC, p.id LIMIT 5", (chat_id, *path_args, chat_id, user_id))
    return rows(f"SELECT p.* FROM attachment_passages AS p WHERE {ACTIVE_SCOPE} AND {selected}{path_sql} ORDER BY p.id LIMIT 5",
                (chat_id, chat_id, user_id, *path_args))


def inline_sources(path: str, file: str | rag.PdfText, first: int) -> list[dict]:
    if isinstance(file, rag.PdfText):
        pages = [(page, file.page_text(page)) for page in file.embedded if page not in file.pending]
        return [file_source(path, text, i, page=page, ocr=bool(file.recognized.get(page)), sha256=file.sha256)
                for i, (page, text) in enumerate(((p, t) for p, t in pages if t), start=first)]
    return [file_source(path, file, first)] if file.strip() else []


def render_file(path: str, pdf: rag.PdfText, budget: int) -> Evidence:
    intro = f"[PDF di {pdf.page_count} pagine]\n"
    evidence = render([asdict(item) for item in passages(path, pdf)], budget - len(intro.encode()))
    return Evidence(intro + evidence.text, evidence.sources) if evidence.text else Evidence(pdf.render(), [])


def render(rows: list[dict], budget: int) -> Evidence:
    if not rows:
        return Evidence("", [])
    header = "Passaggi dai file della chat. Per citare un passaggio, copia esattamente il suo link Markdown."
    parts = [header]
    remaining = budget - len(header.encode())
    seen = set()
    sources = []
    for row in rows:
        label = f"[{row['path']}"
        if row["page"]:
            label += f" · pagina {row['page']}"
        if row["ocr"]:
            label += " · OCR"
        label += "]"
        key = (label, row.get("sha256"), row["text"])
        if key in seen:
            continue
        seen.add(key)
        ordinal = len(sources) + 1
        placeholder = file_link({"ordinal": ordinal, "page": row["page"], "ref": "#file-" + "0" * 32})
        limit = remaining - len(label.encode()) - len(placeholder.encode()) - 4
        if limit < 160:
            continue
        excerpt = row["text"].encode()
        if len(excerpt) > limit and row.get("excerpt"):
            excerpt = row["excerpt"].encode()
        shown = excerpt.decode() if len(excerpt) <= limit else excerpt[:limit - 3].decode(errors="ignore").rstrip() + "…"
        source = file_source(row["path"], shown, ordinal, page=row["page"], ocr=bool(row["ocr"]), sha256=row.get("sha256"))
        part = f"{label}\n{shown}\n{file_link(source)}"
        remaining -= len(part.encode()) + 2
        parts.append(part)
        sources.append(source)
    return Evidence("\n\n".join(parts), sources) if sources else Evidence("", [])
