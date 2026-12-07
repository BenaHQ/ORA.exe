"""Versioni della conversazione, con recupero dei turni interrotti."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import db


class RevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["edit", "regenerate"]
    message_id: str = Field(min_length=1, max_length=80)


def target(cid: str, request: RevisionRequest) -> dict:
    row = db.row(
        "SELECT id, created, rowid, meta FROM messages WHERE chat_id=? AND active=1 AND role='user' AND id=?",
        (cid, request.message_id),
    )
    if row is None:
        raise LookupError("Messaggio utente non trovato nella versione corrente.")
    if request.kind == "regenerate" and db.row(
        "SELECT 1 FROM messages WHERE chat_id=? AND active=1 AND role='user' AND (created, rowid) > (?, ?)",
        (cid, row["created"], row["rowid"]),
    ):
        raise ValueError("Puoi rigenerare la risposta all’ultimo messaggio utente.")
    return row


def _archive(c, cid: str, kind: str, *, pending: bool = False) -> str:
    chat = c.execute("SELECT summary, model, meta FROM chats WHERE id=?", (cid,)).fetchone()
    meta = db.jloads(chat["meta"], {})
    messages = c.execute(
        "SELECT id, compacted FROM messages WHERE chat_id=? AND active=1", (cid,),
    ).fetchall()
    excerpt = c.execute(
        "SELECT substr(content, 1, 150) FROM messages "
        "WHERE chat_id=? AND active=1 AND role IN ('user', 'assistant') AND trim(content)<>'' "
        "ORDER BY created DESC, rowid DESC LIMIT 1", (cid,),
    ).fetchone()
    snapshot = {
        "messages": [[m["id"], m["compacted"]] for m in messages],
        "model": chat["model"],
        "summary": chat["summary"],
        "meta": {k: meta[k] for k in ("options", "plan") if k in meta},
        "last_rowid": c.execute("SELECT max(rowid) FROM messages WHERE chat_id=?", (cid,)).fetchone()[0] or 0,
    }
    vid = db.new_id()
    c.execute(
        "INSERT INTO chat_versions(id, chat_id, kind, excerpt, created, snapshot, pending) VALUES (?,?,?,?,?,?,?)",
        (vid, cid, kind, " ".join(excerpt[0].split()) if excerpt else "", db.now(), json.dumps(snapshot), pending),
    )
    return vid


def _meta(c, cid: str) -> dict:
    stored = db.jloads(c.execute("SELECT meta FROM chats WHERE id=?", (cid,)).fetchone()[0], {})
    # Una sessione CLI può essere mutata fuori da SQLite. La versione riparte dalla cronologia salvata.
    return {k: v for k, v in stored.items() if not k.startswith("session_")}


def _cut(c, cid: str, anchor: dict, *, keep_anchor: bool) -> None:
    op = ">" if keep_anchor else ">="
    position = (cid, anchor["created"], anchor["rowid"])
    where = f"chat_id=? AND active=1 AND (created, rowid) {op} (?, ?)"
    summary_stale = c.execute(
        "SELECT 1 FROM messages WHERE chat_id=? AND active=1 AND compacted=1 AND (created, rowid) >= (?, ?) LIMIT 1",
        position,
    ).fetchone()
    c.execute(f"UPDATE messages SET active=0 WHERE {where}", position)
    if summary_stale:
        c.execute("UPDATE messages SET compacted=0 WHERE chat_id=? AND active=1", (cid,))
        c.execute("UPDATE chats SET summary='' WHERE id=?", (cid,))
    meta = _meta(c, cid)
    meta.pop("plan", None)
    c.execute("UPDATE chats SET meta=?, updated=? WHERE id=?", (json.dumps(meta), db.now(), cid))


def stage(cid: str, request: RevisionRequest) -> str:
    anchor = target(cid, request)
    c = db.conn()
    with c:
        vid = _archive(c, cid, request.kind, pending=True)
        _cut(c, cid, anchor, keep_anchor=request.kind == "regenerate")
    return vid


def truncate(cid: str, mid: str) -> None:
    anchor = db.row("SELECT created, rowid FROM messages WHERE chat_id=? AND active=1 AND id=?", (cid, mid))
    if anchor:
        c = db.conn()
        with c:
            _archive(c, cid, "truncate")
            _cut(c, cid, anchor, keep_anchor=False)


def _activate(c, cid: str, snapshot: dict) -> None:
    c.execute("UPDATE messages SET active=0 WHERE chat_id=? AND active=1", (cid,))
    c.executemany("UPDATE messages SET active=1, compacted=? WHERE chat_id=? AND id=?",
                  [(compacted, cid, mid) for mid, compacted in snapshot["messages"]])
    meta = _meta(c, cid)
    for key in ("options", "plan", "turn_error", "turn_revision_failed"):
        meta.pop(key, None)
    meta.update(snapshot["meta"])
    c.execute("UPDATE chats SET summary=?, model=?, meta=?, updated=? WHERE id=?",
              (snapshot["summary"], snapshot["model"], json.dumps(meta), db.now(), cid))


def finish(vid: str, *, success: bool, request_id: str | None = None) -> None:
    c = db.conn()
    with c:
        if success:
            c.execute("UPDATE chat_versions SET pending=0 WHERE id=?", (vid,))
            if request_id:
                c.execute("DELETE FROM turn_requests WHERE id=?", (request_id,))
            return
        version = c.execute("SELECT chat_id, snapshot FROM chat_versions WHERE id=? AND pending=1", (vid,)).fetchone()
        if version:
            cid, snapshot = version["chat_id"], json.loads(version["snapshot"])
            c.execute("DELETE FROM messages WHERE chat_id=? AND rowid>?", (cid, snapshot["last_rowid"]))
            _activate(c, cid, snapshot)
            c.execute("DELETE FROM chat_versions WHERE id=?", (vid,))


def recover() -> None:
    for version in db.rows("SELECT id FROM chat_versions WHERE pending=1"):
        finish(version["id"], success=False)


def listing(cid: str) -> list[dict]:
    if not db.row("SELECT id FROM chats WHERE id=?", (cid,)):
        raise LookupError("Chat non trovata.")
    return db.rows(
        "SELECT id, kind, excerpt, created FROM chat_versions WHERE chat_id=? AND pending=0 ORDER BY created DESC, rowid DESC",
        (cid,),
    )


def restore(cid: str, vid: str) -> None:
    c = db.conn()
    with c:
        version = c.execute("SELECT snapshot FROM chat_versions WHERE chat_id=? AND id=? AND pending=0",
                            (cid, vid)).fetchone()
        if version is None:
            raise LookupError("Versione della chat non trovata.")
        _archive(c, cid, "restore")
        _activate(c, cid, json.loads(version["snapshot"]))
        c.execute("DELETE FROM chat_versions WHERE id=?", (vid,))
