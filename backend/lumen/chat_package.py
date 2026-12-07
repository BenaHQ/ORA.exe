"""Pacchetti ZIP delle chat e dei file accessibili al momento dell’esportazione."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import zipfile
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import BinaryIO, Literal

from pydantic import BaseModel, ConfigDict, Field

from . import chat_archive, db, folder_access, rag, tools

MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_PACKAGE_BYTES = MAX_FILE_BYTES + chat_archive.MAX_ARCHIVE_BYTES
MANIFEST = "conversazione.json"


class Asset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[0-9a-f]{16}$")
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=0, le=MAX_FILE_BYTES)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def entry(self) -> str:
        extension = Path(self.name).suffix.lower()
        return "file/" + self.id + (extension if re.fullmatch(r"\.[a-z0-9]{1,10}", extension) else "")


class Package(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["lumen-pack-v1"]
    chat: chat_archive.Archive
    files: list[Asset]


def _name(value: str) -> str:
    return re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", value).strip(" .")[:255] or "Allegato"


class Collector:
    def __init__(self, target: zipfile.ZipFile, chat: dict, rows: list):
        self.target = target
        self.chat = chat
        with closing(db.connect()) as c:
            project = c.execute("SELECT * FROM projects WHERE id=?", (chat["project_id"],)).fetchone()
            archived = c.execute(
                "SELECT DISTINCT a.path, a.sha256 FROM attachment_passages a JOIN messages m "
                "ON m.attachment_key=a.attachment_key WHERE m.chat_id=? AND m.active=1 AND a.sha256 IS NOT NULL",
                (chat["id"],),
            ).fetchall()
        self.project = dict(project) if project else None
        self.root = tools.workspace_root(chat["id"], self.project).resolve()
        self.policy = folder_access.for_project(self.project)
        self.files: dict[tuple[str, str], Asset] = {}
        self.remaining = MAX_FILE_BYTES
        self.pins: dict[str, set[str]] = {}
        for row in rows:
            meta = db.jloads(row["meta"], {})
            if not isinstance(meta, dict):
                continue
            for item in meta.get("sources") or ():
                if isinstance(item, dict) and item.get("kind") == "file" and item.get("sha256") and item.get("path"):
                    self.pins.setdefault(item["path"], set()).add(item["sha256"])
        for item in archived:
            self.pins.setdefault(item["path"], set()).add(item["sha256"])

    def _add(self, name: str, data: bytes, digest: str) -> str:
        name = _name(name)
        key = (name, digest)
        if key in self.files:
            return self.files[key].id
        if len(data) > self.remaining:
            raise ValueError("I file dell’archivio superano 128 MiB. Usa il formato della sola conversazione.")
        asset = Asset(id=db.new_id(), name=name, size=len(data), sha256=digest)
        self.target.writestr(asset.entry, data)
        self.files[key] = asset
        self.remaining -= len(data)
        return asset.id

    def _read(self, path: Path, expected: set[str], *, name: str | None = None,
              recheck: Callable[[], Path] | None = None) -> str | None:
        try:
            with path.open("rb") as f:
                before = os.fstat(f.fileno())
                if not stat.S_ISREG(before.st_mode):
                    return None
                if before.st_size > MAX_FILE_BYTES:
                    raise ValueError("Un allegato supera 128 MiB. Usa il formato della sola conversazione.")
                data = f.read(MAX_FILE_BYTES + 1)
                after = os.fstat(f.fileno())
                if recheck is not None and not os.path.samestat(after, recheck().stat()):
                    return None
        except (OSError, RuntimeError):
            return None
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns
        ) or len(data) != before.st_size:
            return None
        digest = hashlib.sha256(data).hexdigest()
        return None if expected and digest not in expected else self._add(name or path.name, data, digest)

    def _workspace(self, relative: str, expected: set[str]) -> str | None:
        if self.chat["project_id"] and self.project is None:
            return None

        def accepted() -> Path:
            if self.policy:
                return folder_access.checked_target(self.root, relative, self.policy)
            return folder_access.direct_target(self.root, folder_access.relative_path(relative))

        try:
            path = accepted()
        except (OSError, ValueError, RuntimeError):
            return None
        return self._read(path, expected, recheck=accepted)

    def _imported(self, aid: str) -> str | None:
        try:
            file = chat_archive.load_asset(self.chat["id"], aid)
        except LookupError:
            return None
        digest = hashlib.sha256(file["data"]).hexdigest()
        return self._add(file["name"], file["data"], digest) if digest == file["sha256"] else None

    def reference(self, item: dict) -> str | None:
        if item.get("kind") == "reference" and isinstance(item.get("asset_id"), str):
            return self._imported(item["asset_id"])
        if item.get("kind") == "file" and isinstance(item.get("path"), str) and item.get("sha256"):
            return self._workspace(item["path"], {item["sha256"]})
        if item.get("kind") == "document" and isinstance(item.get("doc_id"), str):
            with closing(db.connect()) as c:
                doc = c.execute("SELECT * FROM documents WHERE id=?", (item["doc_id"],)).fetchone()
            if doc and doc["sha256"] and doc["project_id"] in (None, "", self.chat["project_id"]):
                try:
                    path = rag._managed_path(doc["path"])
                except (OSError, ValueError, RuntimeError):
                    return None
                return self._read(path, {doc["sha256"]}, name=doc["name"])
        return None

    def attachments(self, meta: dict) -> list[str]:
        ids = []
        for item in meta.get("attachments") or ():
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            path = item["path"]
            if item.get("how", "allegato") == "allegato":
                ids.append(self._workspace(path, self.pins.get(path, set())))
        for item in meta.get("portable_assets") or ():
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                ids.append(self._imported(item["id"]))
        return list(dict.fromkeys(aid for aid in ids if aid))


def build(chat_id: str) -> tuple[str, BinaryIO]:
    chat, rows = chat_archive.capture(chat_id)
    buffer = tempfile.SpooledTemporaryFile(max_size=4 * 1024 * 1024)
    try:
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as target:
            collector = Collector(target, chat, rows)
            archive = chat_archive.transcript(chat, rows, collect_reference=collector.reference,
                                               collect_attachments=collector.attachments)
            linked = chat_archive.asset_ids(archive)
            files = [asset for asset in collector.files.values() if asset.id in linked]
            if len(files) != len(collector.files):
                raise ValueError("L’archivio contiene riferimenti a file senza un messaggio associato.")
            package = Package(format="lumen-pack-v1", chat=archive, files=files)
            content = package.model_dump_json(exclude_none=True).encode()
            if len(content) > chat_archive.MAX_ARCHIVE_BYTES:
                raise ValueError("La trascrizione nell’archivio supera 16 MiB.")
            target.writestr(MANIFEST, content)
        if buffer.tell() > MAX_PACKAGE_BYTES:
            raise ValueError("L’archivio supera 144 MiB.")
        buffer.seek(0)
        return archive.title, buffer
    except BaseException:
        buffer.close()
        raise


def restore(source: BinaryIO, project_id: str | None) -> str:
    with zipfile.ZipFile(source) as bundle:
        entries = bundle.infolist()
        by_name = {item.filename: item for item in entries}
        manifest = by_name.get(MANIFEST)
        if len(entries) != len(by_name) or manifest is None or manifest.file_size > chat_archive.MAX_ARCHIVE_BYTES:
            raise ValueError("Manifesto dell’archivio non valido.")
        package = Package.model_validate_json(bundle.read(manifest))
        files = {item.id: item for item in package.files}
        if (len(files) != len(package.files) or set(files) != chat_archive.asset_ids(package.chat)
                or set(by_name) != {MANIFEST, *(item.entry for item in files.values())}
                or sum(item.size for item in files.values()) > MAX_FILE_BYTES):
            raise ValueError("L’elenco dei file dell’archivio non corrisponde al manifesto.")
        assets = {}
        for aid, item in files.items():
            member = by_name[item.entry]
            if (member.file_size != item.size or member.flag_bits & 1
                    or stat.S_ISLNK(member.external_attr >> 16)):
                raise ValueError("Un allegato dell’archivio non è valido.")
            data = bundle.read(member)
            if len(data) != item.size or hashlib.sha256(data).hexdigest() != item.sha256:
                raise ValueError("L’impronta di un allegato non corrisponde.")
            assets[aid] = (_name(item.name), data)
    return chat_archive.restore(package.chat, project_id, assets)
