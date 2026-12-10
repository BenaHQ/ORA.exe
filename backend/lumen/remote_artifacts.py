"""Versioni dei file prodotti da un turno remoto e copie trasferite nella chat."""
from __future__ import annotations

import hashlib
import re
import stat
from pathlib import Path

import httpx

from . import db, folder_access, remote_jobs, tools, turns, workspace
from .remote_jobs import RemoteError, WORKER_PATH

CHANGE_ID = re.compile(r"[0-9a-f]{16}")
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_FILES = 200


def _relative(value: str) -> Path:
    rel = folder_access.relative_path(value)
    if not rel.parts or ".." in rel.parts:
        raise RemoteError("Percorso del file remoto non valido.")
    return rel


def _check_change_id(value: str) -> None:
    if not CHANGE_ID.fullmatch(value):
        raise RemoteError("Identificativo del file remoto non valido.")


def _worker_ready(job_id: str) -> None:
    remote_jobs._worker_job(job_id)
    if job_id in turns.JOBS:
        raise RemoteError("Attendi la fine del turno remoto per trasferire i file.")


def _source(ctx: tools.Ctx, path: str) -> Path:
    relative = _relative(path)
    ctx.safe(relative.as_posix(), "read")
    return folder_access.direct_target(ctx.root.resolve(), relative)


def worker_list(job_id: str, ctx: tools.Ctx) -> dict:
    _worker_ready(job_id)
    rows = db.rows("""
        WITH ordered AS (
            SELECT id, path, kind, binary, after_digest, row_number() OVER (PARTITION BY path ORDER BY created DESC, rowid DESC) AS position
            FROM file_changes WHERE chat_id=? AND workspace_root=? AND undone IS NULL
        )
        SELECT id, path, kind, binary, after_digest FROM ordered WHERE position=1 ORDER BY path COLLATE NOCASE LIMIT ?
    """, (job_id, str(ctx.root.resolve()), MAX_FILES + 1))
    available = []
    for row in rows[:MAX_FILES]:
        try:
            _source(ctx, row["path"])
        except (ValueError, OSError):
            continue
        available.append({"id": row["id"], "path": row["path"], "kind": row["kind"], "binary": bool(row["binary"]),
                          "transferable": bool(row["after_digest"] and row["kind"] != "deleted")})
    return {"files": available, "truncated": len(rows) > MAX_FILES}


def _worker_change(job_id: str, ctx: tools.Ctx, change_id: str) -> tuple[dict, Path]:
    _worker_ready(job_id)
    _check_change_id(change_id)
    row = db.row("SELECT id, path, kind, before, after, binary, after_digest FROM file_changes "
                 "WHERE chat_id=? AND id=? AND workspace_root=? AND undone IS NULL",
                 (job_id, change_id, str(ctx.root.resolve())))
    if not row:
        raise LookupError("File non registrato per questa attività remota.")
    return row, _source(ctx, row["path"])


def worker_detail(job_id: str, ctx: tools.Ctx, change_id: str) -> dict:
    record, _ = _worker_change(job_id, ctx, change_id)
    diff, added, removed = ("", 0, 0) if record["binary"] else workspace._diff(record["path"], record["before"], record["after"])
    return {"id": change_id, "path": record["path"], "kind": record["kind"], "binary": bool(record["binary"]),
            "diff": diff, "added": added, "removed": removed, "sha256": record["after_digest"]}


def _bounded_read(path: Path) -> bytes:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > workspace.MAX_RESULT_FILE:
        raise RemoteError("Il file supera il limite di trasferimento o non è un file regolare.")
    with path.open("rb") as file:
        return file.read(workspace.MAX_RESULT_FILE + 1)


def worker_bytes(job_id: str, ctx: tools.Ctx, change_id: str) -> tuple[bytes, str]:
    row, path = _worker_change(job_id, ctx, change_id)
    digest = row["after_digest"]
    if not digest or row["kind"] == "deleted":
        raise RemoteError("Non è disponibile una versione del file da trasferire.")
    item = db.row("SELECT data FROM remote_artifacts WHERE change_id=?", (change_id,))
    data = item["data"] if item is not None else _bounded_read(path)
    if len(data) > workspace.MAX_RESULT_FILE or hashlib.sha256(data).hexdigest() != digest:
        raise RemoteError("Il file è cambiato sul remoto e la versione registrata non è disponibile.")
    return data, digest


def _endpoint(job_id: str) -> str:
    return f"{WORKER_PATH}/jobs/{job_id}/artifacts"


def list_files(chat_id: str, job_id: str) -> dict:
    with remote_jobs.worker_connection(chat_id, job_id) as (client, _):
        return remote_jobs._json(client, "GET", _endpoint(job_id))


def detail(chat_id: str, job_id: str, change_id: str) -> dict:
    _check_change_id(change_id)
    with remote_jobs.worker_connection(chat_id, job_id) as (client, _):
        return remote_jobs._json(client, "GET", f"{_endpoint(job_id)}/{change_id}")


def download(chat_id: str, job_id: str, change_id: str) -> tuple[Path, bytes, str]:
    _check_change_id(change_id)
    url = f"{_endpoint(job_id)}/{change_id}"
    with remote_jobs.worker_connection(chat_id, job_id) as (client, _):
        overview = remote_jobs._json(client, "GET", url)
        path, digest = _relative(overview.get("path")), overview.get("sha256")
        if overview.get("id") != change_id or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise RemoteError("Non è disponibile una versione verificabile di questo file.")
        data = bytearray()
        try:
            with client.stream("GET", f"{url}/content") as response:
                if not response.is_success:
                    response.read()
                    message = response.json().get("detail")
                    raise RemoteError(message if isinstance(message, str) else "Il file remoto non è disponibile.")
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > workspace.MAX_RESULT_FILE:
                        raise RemoteError("Il file supera il limite di trasferimento.")
                    data.extend(chunk)
        except (httpx.HTTPError, AttributeError) as e:
            raise RemoteError("Il trasferimento del file remoto si è interrotto.") from e
    if hashlib.sha256(data).hexdigest() != digest:
        raise RemoteError("Il contenuto trasferito non corrisponde alla versione registrata.")
    return path, bytes(data), digest


def import_file(chat_id: str, job_id: str, change_id: str, ctx: tools.Ctx) -> dict:
    source, data, digest = download(chat_id, job_id, change_id)
    root = ctx.root.resolve()
    base = Path(workspace.ATTACH_DIR) / f"remoto-{job_id[:12]}" / source
    for number in range(50):
        suffix = "" if number == 0 else f" ({number + 1})"
        relative = base.with_name(f"{base.stem}{suffix}{base.suffix}")

        def checked():
            path = relative.as_posix()
            ctx.safe(path, "write")
            return folder_access.direct_target(root, relative)

        target = checked()
        try:
            workspace.publish_new_file(target, data, check=checked)
        except FileExistsError:
            try:
                if target.is_file() and hashlib.sha256(_bounded_read(checked())).hexdigest() == digest:
                    return {"path": relative.as_posix(), "existing": True}
            except (OSError, RemoteError):
                pass
        else:
            return {"path": relative.as_posix(), "existing": False}
    raise RemoteError("Non c’è un nome libero per la copia nella cartella della chat.")
