"""Richieste accettate da Lumen che devono sopravvivere al riavvio del backend."""
from __future__ import annotations

from . import db


def accept(cid: str, payload: str, *, replaces: str | None = None, revision: bool = False) -> str:
    request_id = db.new_id()
    c = db.conn()
    with c:
        if replaces and not c.execute(
            "DELETE FROM turn_requests WHERE chat_id=? AND id=? AND state='recovered'", (cid, replaces)
        ).rowcount:
            raise LookupError("Richiesta recuperata non trovata.")
        tail = active_tail(cid) if revision else None
        c.execute("INSERT INTO turn_requests(id, chat_id, payload, created, context_tail) VALUES (?,?,?,?,?)",
                  (request_id, cid, payload, db.now(), tail))
    return request_id


def start(request_id: str) -> None:
    db.execute("UPDATE turn_requests SET state='running' WHERE id=? AND state='queued'", (request_id,))


def edit_queued(cid: str, request_id: str, content: str) -> None:
    with db.conn() as c:
        if not c.execute("UPDATE turn_requests SET payload=json_set(payload, '$.content', ?) "
                         "WHERE chat_id=? AND id=? AND state='queued'", (content, cid, request_id)).rowcount:
            raise LookupError("Il messaggio non è più in coda.")


def preview(request_id: str, text: str) -> None:
    db.execute("UPDATE turn_requests SET partial=? WHERE id=?", (text, request_id))


def message_saved(c, request_id: str, mid: str, role: str, completed: bool) -> None:
    if role == "user":
        c.execute("UPDATE turn_requests SET user_message_id=? WHERE id=?", (mid, request_id))
    elif role == "assistant":
        c.execute("UPDATE turn_requests SET partial='', completed=? WHERE id=?", (int(completed), request_id))


def finished(request_id: str, *, keep_draft: bool = False) -> None:
    c = db.conn()
    with c:
        if keep_draft:
            c.execute("UPDATE turn_requests SET state='recovered' WHERE id=? AND user_message_id IS NULL "
                      "AND completed=0", (request_id,))
        c.execute("DELETE FROM turn_requests WHERE id=? AND state<>'recovered'", (request_id,))


def recover(cid: str | None = None) -> None:
    where, params = (" AND chat_id=?", (cid,)) if cid else ("", ())
    c = db.conn()
    with c:
        c.execute("DELETE FROM turn_requests WHERE completed=1 AND state='running'" + where, params)
        c.execute("UPDATE turn_requests SET state='recovered' WHERE state IN ('queued', 'running')" + where, params)


def latest_user(cid: str) -> str | None:
    row = db.row("SELECT id FROM messages WHERE chat_id=? AND active=1 AND role='user' "
                 "ORDER BY created DESC, rowid DESC LIMIT 1", (cid,))
    return row["id"] if row else None


def active_tail(cid: str) -> str | None:
    row = db.row("SELECT id FROM messages WHERE chat_id=? AND active=1 ORDER BY created DESC, rowid DESC LIMIT 1", (cid,))
    return row["id"] if row else None


def entries(cid: str) -> list[dict]:
    rows = db.rows("""
        SELECT id, user_message_id, partial, context_tail,
            json_extract(payload, '$.content') AS content,
            json_extract(payload, '$.revision.kind') AS revision,
            json_extract(payload, '$.plan_message_id') AS plan_message_id,
            coalesce(json_extract(payload, '$.options.planning'), 0) AS planning,
            json_array_length(payload, '$.images') + json_array_length(payload, '$.attachments') AS attachments
        FROM turn_requests WHERE chat_id=? AND state='recovered' ORDER BY created, rowid
    """, (cid,))
    latest = latest_user(cid) if any(row["user_message_id"] and not row["revision"] for row in rows) else None
    tail = active_tail(cid) if any(row["revision"] for row in rows) else None
    for row in rows:
        saved_tail = row.pop("context_tail")
        row["can_resume"] = (saved_tail == tail if row["revision"] else
                             not row["user_message_id"] or row["user_message_id"] == latest)
    return rows


def entry(cid: str, request_id: str) -> dict:
    row = db.row("SELECT * FROM turn_requests WHERE chat_id=? AND id=? AND state='recovered'", (cid, request_id))
    if row is None:
        raise LookupError("Richiesta recuperata non trovata.")
    return row


def discard(cid: str, request_id: str, *, queued: bool = False) -> None:
    state = "queued" if queued else "recovered"
    c = db.conn()
    with c:
        if not c.execute("DELETE FROM turn_requests WHERE chat_id=? AND id=? AND state=?",
                         (cid, request_id, state)).rowcount:
            raise LookupError("Il messaggio non è più in coda." if queued else "Richiesta recuperata non trovata.")
