"""Ricerca letterale nei titoli e nei messaggi visibili della conversazione."""
from __future__ import annotations

import json
import sqlite3
import unicodedata


def fold(value: str | None) -> str:
    text = unicodedata.normalize("NFD", (value or "").casefold().replace("\x00", " "))
    return "".join(char for char in text if not unicodedata.combining(char))


def reply_text(meta: str | None) -> str:
    try:
        result = json.loads(meta or "{}").get("user_input", {})
        if result.get("status") == "skipped":
            return "Richiesta di chiarimento saltata."
        answers = result.get("answers")
    except (AttributeError, ValueError):
        return ""
    if not isinstance(answers, list):
        return ""
    lines = []
    for item in answers:
        if isinstance(item, dict):
            lines.extend(item[key] for key in ("question", "answer") if isinstance(item.get(key), str))
    return "\n".join(lines)


SCHEMA = (
    """
    CREATE VIEW IF NOT EXISTS chat_search_source AS
    SELECT rowid, original, search_fold(original) AS content
    FROM (
        SELECT rowid, CASE
            WHEN role='tool' AND name='ask_user' THEN coalesce(nullif(search_reply_text(meta), ''), content)
            ELSE content
        END AS original
        FROM messages
        WHERE active=1 AND role IN ('user', 'assistant', 'tool')
    )
    WHERE original <> ''
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS chat_message_fts USING fts5(
        content, content='chat_search_source', content_rowid='rowid', tokenize='trigram case_sensitive 1'
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS chat_message_fts_insert AFTER INSERT ON messages BEGIN
        INSERT INTO chat_message_fts(rowid, content)
            SELECT rowid, content FROM chat_search_source WHERE rowid=new.rowid;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS chat_message_fts_delete BEFORE DELETE ON messages BEGIN
        INSERT INTO chat_message_fts(chat_message_fts, rowid, content)
            SELECT 'delete', rowid, content FROM chat_search_source WHERE rowid=old.rowid;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS chat_message_fts_before_update BEFORE UPDATE OF active, role, content, name, meta ON messages
    WHEN old.active IS NOT new.active OR old.role IS NOT new.role OR old.content IS NOT new.content
        OR old.name IS NOT new.name OR old.meta IS NOT new.meta BEGIN
        INSERT INTO chat_message_fts(chat_message_fts, rowid, content)
            SELECT 'delete', rowid, content FROM chat_search_source WHERE rowid=old.rowid;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS chat_message_fts_after_update AFTER UPDATE OF active, role, content, name, meta ON messages
    WHEN old.active IS NOT new.active OR old.role IS NOT new.role OR old.content IS NOT new.content
        OR old.name IS NOT new.name OR old.meta IS NOT new.meta BEGIN
        INSERT INTO chat_message_fts(rowid, content)
            SELECT rowid, content FROM chat_search_source WHERE rowid=new.rowid;
    END
    """,
)


def init(c: sqlite3.Connection) -> None:
    with c:
        c.execute("BEGIN IMMEDIATE")
        installed = c.execute("SELECT 1 FROM sqlite_master WHERE name='chat_message_fts'").fetchone()
        if installed:
            return
        for statement in SCHEMA:
            c.execute(statement)
        c.execute("INSERT INTO chat_message_fts(chat_message_fts) VALUES ('rebuild')")


def excerpt(original: str, term: str) -> dict[str, str]:
    at = fold(original).find(term)
    if at < 0:
        return {"before": original[:150] + ("…" if len(original) > 150 else ""), "match": "", "after": ""}
    start, end = at, at + len(term)
    if not original.isascii():
        offset, found_start = 0, False
        for i, char in enumerate(original):
            offset += len(fold(char))
            if not found_start and offset > at:
                start, found_start = i, True
            if offset >= at + len(term):
                end = i + 1
                break
        while end < len(original) and unicodedata.combining(original[end]):
            end += 1
    left, right = max(0, start - 60), min(len(original), end + 90)
    return {"before": ("…" if left else "") + original[left:start],
            "match": original[start:end],
            "after": original[end:right] + ("…" if right < len(original) else "")}


def find(c: sqlite3.Connection, query: str, chat_id: str | None = None) -> dict:
    term = fold(query.strip())
    if not term:
        return {"chats": [], "messages": []}
    chats = [] if chat_id else [
        dict(row) for row in c.execute(
            "SELECT id, title, updated FROM chats WHERE instr(search_fold(title), ?) > 0 "
            "ORDER BY updated DESC, id LIMIT 12", (term,)
        )
    ]
    messages = []
    if len(term) >= 3:
        # Le virgolette rendono letterali anche i caratteri speciali del linguaggio FTS.
        phrase = '"' + term.replace('"', '""') + '"'
        params = [phrase]
        scope = ""
        if chat_id:
            scope = " AND c.id=?"
            params.append(chat_id)
        rows = c.execute(
            """SELECT m.id AS message_id, c.id AS chat_id, c.title, m.role, m.name, m.created, m.compacted,
                      p.name AS project, s.original
               FROM chat_message_fts
               JOIN messages AS m ON m.rowid=chat_message_fts.rowid
               JOIN chat_search_source AS s ON s.rowid=m.rowid
               JOIN chats AS c ON c.id=m.chat_id
               LEFT JOIN projects AS p ON p.id=c.project_id
               WHERE chat_message_fts MATCH ? AND m.active=1""" + scope +
            " ORDER BY rank, m.created DESC, m.id LIMIT 20", params,
        )
        for row in rows:
            item = dict(row)
            item["excerpt"] = excerpt(item.pop("original"), term)
            messages.append(item)
    return {"chats": chats, "messages": messages}
