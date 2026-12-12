"""Esportazione della versione attiva e importazione di trascrizioni Lumen."""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import db, media_clips

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
LOCAL_REF = re.compile(r"#(?:file-[0-9a-f]{32}|memory-[0-9a-f]{32}|doc-[0-9a-f]{16}-[1-9][0-9]*-[0-9a-f]{12})")
ASSET_ID = re.compile(r"[0-9a-f]{16}")


def _web_url(value: str) -> str:
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if (url.scheme not in ("http", "https") or not url.hostname or url.username or url.password
            or any(char.isspace() or ord(char) < 32 or char in "<>\\" for char in value)):
        return ""
    return value


class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["web", "reference"]
    title: str = Field(min_length=1, max_length=300)
    url: str | None = Field(default=None, max_length=4096)
    ref: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=120)
    asset_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")
    page: int | None = Field(default=None, gt=0)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def valid_target(self):
        if self.kind == "web":
            if not self.url or not _web_url(self.url) or self.ref or self.asset_id:
                raise ValueError("Indirizzo web della fonte non valido.")
        elif self.url or not self.ref or not LOCAL_REF.fullmatch(self.ref):
            raise ValueError("Riferimento locale della fonte non valido.")
        return self


class ArchiveMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str
    sources: list[Reference] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    image_count: int = Field(default=0, ge=0)
    asset_ids: list[str] | None = None


class Archive(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["lumen-chat-v1"]
    title: str = Field(min_length=1, max_length=200)
    messages: list[ArchiveMessage]


def _name(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1].strip()


def _references(meta: dict, collect_reference=None) -> list[Reference]:
    records = meta.get("sources")
    if not isinstance(records, list):
        return []
    out = []
    for item in records:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if isinstance(url, str) and len(url) <= 4096 and _web_url(url):
            title = str(item.get("title") or urlsplit(url).hostname or url)
            out.append(Reference(kind="web", title=title[:300], url=url))
            continue
        ref = item.get("ref")
        if not isinstance(ref, str) or not LOCAL_REF.fullmatch(ref):
            continue
        if item.get("kind") == "memory":
            path = item.get("path")
            title = _name(path) if isinstance(path, str) and path else "Ricordo della chat"
            location = "Memoria"
        else:
            title = _name(str(item.get("title") or "Documento"))
            location = "File della chat" if item.get("kind") == "file" else "Documento"
            page, start, end = item.get("page"), item.get("start_ms"), item.get("end_ms")
            if type(page) is int and page > 0:
                location = f"Pagina {page}" + (" · OCR" if item.get("ocr") else "")
            elif type(start) is int and type(end) is int and 0 <= start <= end:
                location = f"{media_clips.clock(start)}–{media_clips.clock(end)}"
            elif item.get("kind") == "reference" and isinstance(item.get("location"), str):
                location = item["location"][:120]
        asset_id = collect_reference(item) if collect_reference else None
        out.append(Reference(
            kind="reference", title=title[:300] or "Documento", ref=ref, location=location, asset_id=asset_id,
            page=item.get("page") if asset_id else None, start_ms=item.get("start_ms") if asset_id else None,
            end_ms=item.get("end_ms") if asset_id else None,
        ))
    return out


def capture(chat_id: str) -> tuple[dict, list]:
    with closing(db.connect()) as c:
        c.execute("BEGIN")
        chat = c.execute("SELECT id, title, project_id FROM chats WHERE id=?", (chat_id,)).fetchone()
        if chat is None:
            raise LookupError("Chat non trovata.")
        rows = c.execute(
            "SELECT role, content, meta FROM messages WHERE chat_id=? AND active=1 ORDER BY created, rowid",
            (chat_id,),
        ).fetchall()
    return dict(chat), rows


def snapshot(chat_id: str) -> Archive:
    return transcript(*capture(chat_id))


def transcript(chat: dict, rows: list, *, collect_reference=None, collect_attachments=None) -> Archive:
    messages = []
    turn_references = {}
    turn_start = 0

    def flush_references():
        if len(messages) > turn_start and turn_references:
            messages[-1].sources = list(turn_references.values())
        turn_references.clear()

    for row in rows:
        role = row["role"]
        if role == "user":
            flush_references()
            turn_start = len(messages)
        if role not in ("user", "assistant", "tool"):
            continue
        meta = db.jloads(row["meta"], {})
        meta = meta if isinstance(meta, dict) else {}
        if role != "tool" or meta.get("status", "ok") == "ok":
            for ref in _references(meta, collect_reference):
                turn_references.setdefault(ref.ref or ref.url, ref)
        if role == "tool":
            continue
        content = row["content"] or ""
        names = meta.get("portable_attachments") or [
            item.get("name") for item in meta.get("attachments") or [] if isinstance(item, dict)
        ]
        attachments = [_name(name)[:255] for name in names if isinstance(name, str) and _name(name)]
        images = meta.get("images") or []
        image_count = meta.get("portable_image_count", len(images) if isinstance(images, list) else 0)
        asset_ids = collect_attachments(meta) if collect_attachments else None
        if content.strip() or attachments or image_count:
            messages.append(ArchiveMessage(role=role, content=content, attachments=attachments,
                                           image_count=image_count, asset_ids=asset_ids or None))
    flush_references()
    return Archive(format="lumen-chat-v1", title=(chat["title"] or "Nuova chat")[:200], messages=messages)


def _label(text: str) -> str:
    return re.sub(r"([\\`*_{}\[\]<>#!|])", r"\\\1", " ".join(text.split()))


def markdown(archive: Archive) -> str:
    blocks = [f"# {_label(archive.title)}"]
    anchors = set()
    for msg in archive.messages:
        blocks.append("## Utente" if msg.role == "user" else "## Assistente")
        if msg.content:
            blocks.append(msg.content)
        if msg.attachments or msg.image_count:
            attachments = [_label(name) for name in msg.attachments]
            if msg.image_count:
                attachments.append(f"{msg.image_count} immagini")
            blocks.append("**Allegati citati** · " + ", ".join(attachments))
        if msg.sources:
            items = []
            for ref in msg.sources:
                label = _label(ref.title)
                if ref.url:
                    items.append(f"- [{label}](<{ref.url}>)")
                    continue
                anchor = ""
                if ref.ref not in anchors:
                    anchors.add(ref.ref)
                    anchor = f'<a id="{ref.ref[1:]}"></a>'
                items.append(f"- {anchor}{label}" + (f" · {_label(ref.location)}" if ref.location else ""))
            blocks.append("**Fonti**\n\n" + "\n".join(items))
    return "\n\n".join(blocks) + "\n"


def asset_ids(archive: Archive) -> set[str]:
    return {aid for msg in archive.messages for aid in
            [*(msg.asset_ids or []), *(ref.asset_id for ref in msg.sources if ref.asset_id)]}


def restore(archive: Archive, project_id: str | None, assets: dict[str, tuple[str, bytes]] | None = None) -> str:
    cid = db.new_id()
    now = db.now()
    assets = assets or {}
    if asset_ids(archive) != set(assets):
        raise ValueError("L’archivio contiene riferimenti a file mancanti o non utilizzati.")
    remap = {aid: db.new_id() for aid in assets}
    with closing(db.connect()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        if project_id and c.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None:
            raise LookupError("Progetto non trovato.")
        c.execute("INSERT INTO chats(id, project_id, title, created, updated, meta) VALUES (?,?,?,?,?,?)",
                  (cid, project_id, archive.title, now, now, json.dumps({"imported_transcript": True})))
        c.executemany("INSERT INTO chat_archive_assets(id, name, sha256, data) VALUES (?,?,?,?)",
                      [(remap[aid], name, hashlib.sha256(data).hexdigest(), data) for aid, (name, data) in assets.items()])
        for msg in archive.messages:
            sources = [({"kind": "read", "url": ref.url, "title": ref.title} if ref.kind == "web"
                        else ref.model_dump(exclude_none=True)) for ref in msg.sources]
            for ref in sources:
                if ref.get("asset_id"):
                    ref["asset_id"] = remap[ref["asset_id"]]
            meta = {"portable": True, "sources": sources, "portable_attachments": msg.attachments,
                    "portable_image_count": msg.image_count}
            if msg.asset_ids:
                meta["portable_assets"] = [{"id": remap[aid], "name": assets[aid][0]} for aid in msg.asset_ids]
            c.execute("INSERT INTO messages(id, chat_id, role, content, meta, created) VALUES (?,?,?,?,?,?)",
                      (db.new_id(), cid, msg.role, msg.content, json.dumps(meta, ensure_ascii=False), now))
    return cid


def load_asset(chat_id: str, asset_id: str) -> dict:
    if not ASSET_ID.fullmatch(asset_id):
        raise LookupError("Allegato non disponibile.")
    with closing(db.connect()) as c:
        result = c.execute(
            "SELECT a.name, a.sha256, a.data FROM chat_archive_assets a WHERE a.id=? AND EXISTS ("
            " SELECT 1 FROM messages m WHERE m.chat_id=? AND m.active=1 AND ("
            " EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(m.meta) THEN m.meta ELSE '{}' END, '$.portable_assets') j"
            " WHERE j.type='object' AND j.value ->> 'id'=a.id) OR"
            " EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(m.meta) THEN m.meta ELSE '{}' END, '$.sources') j"
            " WHERE j.type='object' AND j.value ->> 'asset_id'=a.id)))",
            (asset_id, chat_id),
        ).fetchone()
    if result is None:
        raise LookupError("Allegato non disponibile.")
    return dict(result)
