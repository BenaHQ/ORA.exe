"""Archivio SQLite: progetti, chat, messaggi, memoria, documenti (FTS5), profili modello."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from typing import Any

from . import chat_search
from .config import DATA_DIR

DB_PATH = DATA_DIR / "lumen.db"
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, instructions TEXT DEFAULT '',
  folder TEXT DEFAULT '', color TEXT DEFAULT '#17b88b', created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS chats (
  id TEXT PRIMARY KEY, project_id TEXT, title TEXT, model TEXT DEFAULT '',
  summary TEXT DEFAULT '', meta TEXT DEFAULT '{}', created REAL, updated REAL
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT DEFAULT '',
  reasoning TEXT DEFAULT '', tool_calls TEXT DEFAULT '', tool_call_id TEXT DEFAULT '',
  name TEXT DEFAULT '', meta TEXT DEFAULT '{}', compacted INTEGER DEFAULT 0, created REAL
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, created);
CREATE TABLE IF NOT EXISTS chat_archive_assets (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, sha256 TEXT NOT NULL, data BLOB NOT NULL
);
CREATE TRIGGER IF NOT EXISTS chat_archive_assets_release AFTER DELETE ON messages
WHEN instr(old.meta, '"portable_assets"')>0 OR instr(old.meta, '"asset_id"')>0 BEGIN
  DELETE FROM chat_archive_assets WHERE instr(old.meta, id)>0
    AND NOT EXISTS (SELECT 1 FROM messages m WHERE instr(m.meta, chat_archive_assets.id)>0);
END;
CREATE TABLE IF NOT EXISTS chat_versions (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, kind TEXT NOT NULL,
  excerpt TEXT NOT NULL, created REAL NOT NULL, snapshot TEXT NOT NULL,
  pending INTEGER NOT NULL DEFAULT 0,
  FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_chat_versions ON chat_versions(chat_id, pending, created);
CREATE TABLE IF NOT EXISTS turn_requests (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued', user_message_id TEXT, partial TEXT NOT NULL DEFAULT '',
  completed INTEGER NOT NULL DEFAULT 0, context_tail TEXT,
  FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_turn_requests_chat ON turn_requests(chat_id, state, created);
CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY, content TEXT NOT NULL, project_id TEXT, source TEXT DEFAULT 'user', created REAL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(content, tokenize = 'unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS memory_fts_insert AFTER INSERT ON memories BEGIN
  INSERT INTO memory_fts(rowid, content) VALUES (new.rowid, new.content);
END;
CREATE TRIGGER IF NOT EXISTS memory_fts_update AFTER UPDATE OF content ON memories BEGIN
  UPDATE memory_fts SET content = new.content WHERE rowid = old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS memory_fts_delete AFTER DELETE ON memories BEGIN
  DELETE FROM memory_fts WHERE rowid = old.rowid;
END;
CREATE TABLE IF NOT EXISTS memory_vectors (
  memory_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
  revision TEXT NOT NULL,
  vector BLOB NOT NULL
);
CREATE TRIGGER IF NOT EXISTS memory_vector_update AFTER UPDATE OF content ON memories
WHEN new.content IS NOT old.content BEGIN
  DELETE FROM memory_vectors WHERE memory_id=old.id;
END;
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY, project_id TEXT, name TEXT, path TEXT, size INTEGER, chunks INTEGER, created REAL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(
  text, doc_id UNINDEXED, project_id UNINDEXED, ord UNINDEXED,
  tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS document_pages (
  doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ord INTEGER NOT NULL, page INTEGER NOT NULL, ocr INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(doc_id, ord)
);
CREATE TABLE IF NOT EXISTS document_vectors (
  chunk_id INTEGER PRIMARY KEY,
  doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  revision TEXT NOT NULL,
  vector BLOB
);
CREATE INDEX IF NOT EXISTS idx_document_vectors_doc ON document_vectors(doc_id);
CREATE TABLE IF NOT EXISTS document_soundtrack_vectors (
  chunk_id INTEGER PRIMARY KEY,
  doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  revision TEXT NOT NULL,
  vector BLOB
);
CREATE INDEX IF NOT EXISTS idx_document_soundtrack_vectors_doc ON document_soundtrack_vectors(doc_id);
CREATE TABLE IF NOT EXISTS document_media (
  doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  ord INTEGER NOT NULL,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER NOT NULL,
  PRIMARY KEY(doc_id, ord)
);
CREATE TABLE IF NOT EXISTS profiles (
  model_id TEXT NOT NULL, engine TEXT NOT NULL, params TEXT NOT NULL, updated REAL,
  PRIMARY KEY (model_id, engine)
);
CREATE TABLE IF NOT EXISTS engine_presets (
  id TEXT PRIMARY KEY, model_id TEXT NOT NULL, engine TEXT NOT NULL, name TEXT NOT NULL,
  params TEXT NOT NULL, created REAL, used REAL
);
CREATE INDEX IF NOT EXISTS engine_presets_model ON engine_presets(model_id, engine);
CREATE TABLE IF NOT EXISTS api_endpoints (
  id TEXT PRIMARY KEY, config TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS model_comparisons (
  id TEXT PRIMARY KEY, created REAL NOT NULL, status TEXT NOT NULL, report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_downloads (
  id TEXT PRIMARY KEY, item TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_identity (
  slot INTEGER PRIMARY KEY CHECK(slot=1), instance_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS remote_worker_jobs (
  id TEXT PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
  request TEXT NOT NULL, started INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS remote_chat_jobs (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  target TEXT NOT NULL, request TEXT NOT NULL, created REAL NOT NULL, snapshot TEXT
);
CREATE INDEX IF NOT EXISTS idx_remote_chat_jobs ON remote_chat_jobs(chat_id, created);
CREATE TABLE IF NOT EXISTS browser_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, title TEXT DEFAULT '', ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_browser_history_ts ON browser_history(ts);
"""


def connect() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    c.create_function("search_fold", 1, chat_search.fold, deterministic=True)
    c.create_function("search_reply_text", 1, chat_search.reply_text, deterministic=True)
    return c


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = connect()
        _local.conn = c
    return c


def init() -> None:
    c = conn()
    c.executescript(SCHEMA)
    with c:
        for table, columns in (
            ("memories", {"pinned": "INTEGER NOT NULL DEFAULT 0", "chat_id": "TEXT"}),
            ("projects", {"skill_slugs": "TEXT", "folder_policy": "TEXT", "mcp_servers": "TEXT", "instructions_file": "TEXT"}),
            ("messages", {"provider_data": "TEXT NOT NULL DEFAULT ''", "active": "INTEGER NOT NULL DEFAULT 1",
                          "attachment_key": "TEXT"}),
            ("turn_requests", {"context_tail": "TEXT"}),
            ("documents", {"sha256": "TEXT", "ocr_pages": "INTEGER", "ocr_pending": "INTEGER NOT NULL DEFAULT 0",
                           "media_type": "TEXT", "media_soundtrack": "INTEGER"}),
            ("document_pages", {"ocr": "INTEGER NOT NULL DEFAULT 0"}),
        ):
            existing = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns.items():
                if name not in existing:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        c.execute("CREATE INDEX IF NOT EXISTS idx_messages_active ON messages(chat_id, active, created)")
        c.execute(
            "INSERT INTO memory_fts(rowid, content) SELECT rowid, content FROM memories "
            "WHERE rowid NOT IN (SELECT rowid FROM memory_fts)"
        )
    chat_search.init(c)
    from . import attachment_context, memory_files, memory_jobs, schedules
    attachment_context.init(c)
    schedules.init(c)
    memory_files.init(c)
    memory_jobs.init(c)


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def now() -> float:
    return time.time()


def rows(sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn().execute(sql, params).fetchall()]


def row(sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
    r = conn().execute(sql, params).fetchone()
    return dict(r) if r else None


def execute(sql: str, params: tuple | list = ()) -> None:
    c = conn()
    c.execute(sql, params)
    c.commit()


def jloads(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except Exception:
        return default
