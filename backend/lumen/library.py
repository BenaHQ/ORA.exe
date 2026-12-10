"""Libreria dei documenti creati o modificati nelle chat (Word, Excel, PowerPoint, PDF, pagine e testi)."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path

from . import db

KINDS = {
    "word": {".docx", ".doc", ".rtf", ".odt"},
    "excel": {".xlsx", ".xlsm", ".xls", ".csv", ".tsv"},
    "powerpoint": {".pptx", ".ppt"},
    "pdf": {".pdf"},
    "email": {".eml", ".msg", ".ics"},
    "page": {".html", ".htm", ".md", ".markdown", ".svg"},
    "image": {".png", ".jpg", ".jpeg", ".webp", ".gif"},
}
SUFFIX_KIND = {suffix: kind for kind, suffixes in KINDS.items() for suffix in suffixes}
MAX_ITEMS = 500


def kind_of(path: str) -> str | None:
    return SUFFIX_KIND.get(Path(path).suffix.lower())


def items(*, kind: str | None = None, query: str = "", project_id: str | None = None) -> list[dict]:
    """Ultima versione di ogni documento per chat, ancora presente su disco, dal più recente."""
    with closing(db.connect()) as c:
        rows = c.execute(
            "SELECT f.chat_id, f.path, f.kind, f.created, f.workspace_root, c.title AS chat_title, c.project_id, "
            "p.name AS project_name FROM file_changes f JOIN chats c ON c.id = f.chat_id "
            "LEFT JOIN projects p ON p.id = c.project_id WHERE f.undone IS NULL ORDER BY f.created DESC, f.rowid DESC"
        ).fetchall()
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    needle = query.strip().lower()
    for r in rows:
        key = (r["chat_id"], r["path"])
        if key in seen:
            continue
        seen.add(key)
        if r["kind"] == "deleted" or not r["workspace_root"]:
            continue
        file_kind = kind_of(r["path"])
        if file_kind is None or (kind and file_kind != kind):
            continue
        if project_id and r["project_id"] != project_id:
            continue
        name = Path(r["path"]).name
        if needle and needle not in name.lower() and needle not in (r["chat_title"] or "").lower():
            continue
        target = Path(r["workspace_root"]) / r["path"]
        try:
            info = target.stat()
        except OSError:
            continue
        if not target.is_file():
            continue
        out.append({"chat_id": r["chat_id"], "chat_title": r["chat_title"] or "Chat", "project_id": r["project_id"],
                    "project_name": r["project_name"], "path": r["path"], "name": name, "kind": file_kind,
                    "size": info.st_size, "updated": info.st_mtime, "created": r["created"]})
        if len(out) >= MAX_ITEMS:
            break
    return out
