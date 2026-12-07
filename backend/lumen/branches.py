"""Copia un prefisso della conversazione in una nuova chat."""
from __future__ import annotations

import json
import shutil
import tempfile
from contextlib import closing, nullcontext
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from . import db, workspace


class BranchRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    message_id: str | None = Field(default=None, min_length=1, max_length=80)
    title: str | None = Field(default=None, max_length=120)
    copy_workspace: bool = True


def create(source_id: str, request: BranchRequest, workspaces: Path) -> dict:
    with closing(db.connect()) as c:
        source = c.execute("SELECT * FROM chats WHERE id=?", (source_id,)).fetchone()
        if source is None:
            raise LookupError("Chat originale non trovata.")
        anchor = c.execute(
            "SELECT id, created, rowid FROM messages WHERE chat_id=? AND active=1 AND id=?",
            (source_id, request.message_id),
        ).fetchone() if request.message_id else c.execute(
            "SELECT id, created, rowid FROM messages WHERE chat_id=? AND active=1 ORDER BY created DESC, rowid DESC LIMIT 1",
            (source_id,),
        ).fetchone()
        if request.message_id and anchor is None:
            raise LookupError("Messaggio originale non trovato.")
        # La parità sul timestamp si risolve usando l'ordine di inserimento.
        cutoff = (anchor["created"], anchor["rowid"]) if anchor else None
        missed_summary = cutoff and c.execute(
            "SELECT 1 FROM messages WHERE chat_id=? AND active=1 AND compacted=1 AND (created, rowid) > (?, ?) LIMIT 1",
            (source_id, *cutoff),
        ).fetchone()
        project_id = source["project_id"]
        if project_id and c.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None:
            project_id = None
        source_meta = db.jloads(source["meta"], {}) or {}
        meta = {"branch": {"chat_id": source_id, "title": source["title"] or "Nuova chat",
                           "message_id": anchor["id"] if anchor else None}}
        if source_meta.get("options"):
            meta["options"] = source_meta["options"]
        if source_meta.get("imported_transcript"):
            meta["imported_transcript"] = True

        cid = db.new_id()
        title = request.title or f"Ramo di {source['title'] or 'Nuova chat'}"[:120]
        now = db.now()
        original_root = workspace.resolve_path(workspaces, source_id) if not project_id and request.copy_workspace else None
        clone_files = original_root is not None and original_root.is_dir()
        if clone_files and ((workspaces / source_id).is_symlink() or (workspaces / source_id).is_junction()):
            raise PermissionError("La cartella originale è collegata a un altro percorso.")
        target = workspace.resolve_path(workspaces, cid) if clone_files else None
        stage = tempfile.TemporaryDirectory(dir=workspaces, prefix=".ramo-") if clone_files else nullcontext()
        count = 0
        moved = False
        with stage as temp:
            if clone_files:
                staged = workspace.resolve_path(Path(temp), "workspace")
                staged.mkdir()
                for item in workspace.walk(original_root, limit=None):
                    relative = item.relative_to(original_root)
                    dest = workspace.resolve_path(staged, relative)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(workspace.resolve_path(original_root, relative), dest)
                    count += 1
            try:
                with c:
                    c.execute("INSERT INTO chats(id, project_id, title, model, summary, meta, created, updated) VALUES (?,?,?,?,?,?,?,?)",
                              (cid, project_id, title, source["model"], "" if missed_summary or not cutoff else source["summary"],
                               json.dumps(meta, ensure_ascii=False), now, now))
                    if cutoff:
                        c.execute(
                            "INSERT INTO messages(id, chat_id, role, content, reasoning, tool_calls, tool_call_id, "
                            "name, meta, compacted, created, provider_data, attachment_key) "
                            "SELECT lower(hex(randomblob(8))), ?, role, content, reasoning, tool_calls, tool_call_id, "
                            "name, meta, CASE WHEN ? THEN 0 ELSE compacted END, created, provider_data, attachment_key "
                            "FROM messages WHERE chat_id=? AND active=1 AND (created, rowid) <= (?, ?) ORDER BY created, rowid",
                            (cid, int(bool(missed_summary)), source_id, *cutoff),
                        )
                    if clone_files:
                        if target.exists():
                            raise FileExistsError("La cartella del nuovo ramo è già presente.")
                        staged.rename(target)
                        moved = True
            except BaseException:
                if moved:
                    shutil.rmtree(workspace.resolve_path(workspaces, target))
                raise
        return {"id": cid, "title": title, "project_id": project_id, "copied_files": count}
