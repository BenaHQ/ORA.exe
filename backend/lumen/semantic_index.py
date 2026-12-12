"""Indice locale incrementale per documenti e contenuti multimediali."""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from typing import Literal

from . import db, embeddings, media_clips
from .config import find_llama_server

log = logging.getLogger(__name__)
wake = threading.Event()
PROJECT_SCOPE = "(d.project_id=? OR COALESCE(d.project_id, '')='')"
RESULT_FIELDS = ("c.text, d.id AS doc_id, CAST(c.ord AS INTEGER) + 1 AS ordinal, d.name, "
                 "p.page, COALESCE(p.ocr, 0) AS ocr, d.sha256 IS NOT NULL AS has_original, d.media_type, "
                 "m.start_ms, m.end_ms")
CURRENT_REVISION = ("v.revision=CASE WHEN d.media_type IS NULL THEN ? "
                    "WHEN d.media_type LIKE 'image/%' THEN ? ELSE ? END")
MODALITY = {"text": "d.media_type IS NULL", "image": "d.media_type LIKE 'image/%'",
            "clip": "m.doc_id IS NOT NULL", "soundtrack": "m.doc_id IS NOT NULL AND d.media_soundtrack=1"}
MediaFilter = Literal["all", "text", "image", "audio", "video"]
FILTERS = {"text": "d.media_type IS NULL", "image": "d.media_type LIKE 'image/%'",
           "audio": "d.media_type LIKE 'audio/%'", "video": "d.media_type LIKE 'video/%'"}


def reference_modality(query: dict) -> str:
    return {"image_url": "image", "input_audio": "audio", "input_video": "video"}[query["content"][0]["type"]]


def search_scope(project_id: str | None, all_projects: bool, media: MediaFilter) -> tuple[str, tuple]:
    clauses = [] if all_projects else [PROJECT_SCOPE]
    if media != "all":
        clauses.append(FILTERS[media])
    return "".join(f" AND {clause}" for clause in clauses), () if all_projects else (project_id or "",)


def _revisions(model: embeddings.Model) -> tuple[str, str, str]:
    image = embeddings.image_revision(model)
    return model.revision, image, f"{image}/clips-v1" if image else ""


def _soundtrack_revision(image_revision: str) -> str:
    return f"{image_revision}/soundtrack-v1" if image_revision else ""


def _discover_soundtrack() -> bool:
    from . import rag

    with closing(db.connect()) as c:
        row = c.execute(
            "SELECT id, path, sha256 FROM documents "
            "WHERE media_type LIKE 'video/%' AND media_soundtrack IS NULL ORDER BY created, id LIMIT 1"
        ).fetchone()
    if row is None:
        return False
    try:
        path = rag._managed_path(row["path"])
        available = int(media_clips.soundtrack_present(path, row["sha256"]))
    except (OSError, ValueError, RuntimeError):
        available = -1
    with closing(db.connect()) as c, c:
        c.execute(
            "UPDATE documents SET media_soundtrack=? WHERE id=? AND path=? AND sha256 IS ? AND media_soundtrack IS NULL",
            (available, row["id"], row["path"], row["sha256"]),
        )
    return True


def _update_batch(model: embeddings.Model, *, modality: str = "text") -> bool:
    revision = model.revision if modality == "text" else embeddings.image_revision(model)
    if not revision:
        return False
    soundtrack = modality == "soundtrack"
    clip = modality in ("clip", "soundtrack")
    if clip:
        if not media_clips.binaries():
            return False
        revision = _soundtrack_revision(revision) if soundtrack else f"{revision}/clips-v1"
    table = "document_soundtrack_vectors" if soundtrack else "document_vectors"
    with closing(db.connect()) as c:
        rows = c.execute(
            "SELECT c.rowid AS chunk_id, c.text, d.id AS doc_id, d.path, d.sha256, d.media_type, m.start_ms, m.end_ms "
            "FROM chunks c JOIN documents d ON d.id=c.doc_id "
            f"LEFT JOIN {table} v ON v.chunk_id=c.rowid AND v.doc_id=d.id AND v.revision=? "
            "LEFT JOIN document_media m ON m.doc_id=d.id AND m.ord=c.ord "
            f"WHERE v.chunk_id IS NULL AND {MODALITY[modality]} ORDER BY c.rowid LIMIT ?",
            (revision, 6 if modality == "text" else 1),
        ).fetchall()
    if not rows:
        return False
    if modality == "text":
        vectors = embeddings.encoder.encode(model, [embeddings.text_input(row["text"]) for row in rows])
    else:
        from . import rag

        row = rows[0]
        try:
            path = rag._managed_path(row["path"])
            if clip:
                item = media_clips.input_part(path, row["start_ms"], row["end_ms"], row["media_type"], row["sha256"],
                                              soundtrack=soundtrack)
            else:
                with path.open("rb") as file:
                    data = file.read(embeddings.MAX_IMAGE_BYTES + 1)
                if len(data) > embeddings.MAX_IMAGE_BYTES or hashlib.sha256(data).hexdigest() != row["sha256"]:
                    raise ValueError("L’immagine è cambiata.")
                item = embeddings.image_input(data)
        except (OSError, ValueError, RuntimeError):
            vectors = [None]
        else:
            try:
                vectors = embeddings.encoder.encode(model, [item])
            except embeddings.RejectedMedia:
                vectors = [None]
    # Il file può essere stato rimosso o reindicizzato mentre il modello lavorava.
    with closing(db.connect()) as c, c:
        c.executemany(
            f"INSERT OR REPLACE INTO {table}(chunk_id, doc_id, revision, vector) "
            "SELECT c.rowid, d.id, ?, ? FROM chunks c JOIN documents d ON d.id=c.doc_id "
            "LEFT JOIN document_media m ON m.doc_id=d.id AND m.ord=c.ord "
            "WHERE c.rowid=? AND c.doc_id=? AND c.text=? AND d.sha256 IS ? AND m.start_ms IS ? AND m.end_ms IS ?",
            [(revision, vector, row["chunk_id"], row["doc_id"], row["text"], row["sha256"], row["start_ms"], row["end_ms"])
             for row, vector in zip(rows, vectors, strict=True)],
        )
    return True


def run(stopped: threading.Event) -> None:
    from . import attachment_context, memory_files

    try:
        while not stopped.is_set():
            wake.clear()
            model = embeddings.installed()
            try:
                if model:
                    memories = memory_files.index_batch(model)
                    attachments = attachment_context.index_batch(model, cancelled=stopped.is_set)
                    documents = not stopped.is_set() and _update_batch(model)
                    images = not stopped.is_set() and _update_batch(model, modality="image")
                    has_decoder = not stopped.is_set() and model.projector and media_clips.binaries()
                    discovered = has_decoder and _discover_soundtrack()
                    soundtracks = not stopped.is_set() and _update_batch(model, modality="soundtrack")
                    clips = not stopped.is_set() and _update_batch(model, modality="clip")
                    if memories or attachments or documents or images or discovered or soundtracks or clips:
                        stopped.wait(0.08)
                        continue
                embeddings.encoder.release_idle()
            except (embeddings.Unavailable, sqlite3.Error):
                log.debug("Indice semantico in attesa di riprovare.", exc_info=True)
            wake.wait(5)
    finally:
        embeddings.encoder.close()


def status() -> dict:
    model = embeddings.installed()
    if not model:
        return {"available": False, "images": False, "clips": False, "reason": "missing_model"}
    if not find_llama_server():
        return {"available": False, "images": False, "clips": False, "reason": "missing_engine"}
    revisions = _revisions(model)
    images = bool(revisions[1])
    clips = images and bool(media_clips.binaries())
    active_revisions = (*revisions[:2], revisions[2] if clips else "")
    with closing(db.connect()) as c:
        counts = c.execute(
            f"SELECT counts.*, (SELECT count(*) FROM document_vectors v JOIN documents d ON d.id=v.doc_id "
            f"WHERE v.vector IS NOT NULL AND {CURRENT_REVISION}) AS indexed, "
            f"(SELECT count(*) FROM document_vectors v JOIN documents d ON d.id=v.doc_id "
            f"WHERE v.vector IS NULL AND {CURRENT_REVISION}) AS skipped "
            "FROM (SELECT COALESCE(sum(CASE WHEN media_type IS NULL THEN chunks ELSE 0 END), 0) AS text_total, "
            "sum(CASE WHEN media_type LIKE 'image/%' THEN chunks ELSE 0 END) AS image_total, "
            "sum(CASE WHEN media_type LIKE 'audio/%' OR media_type LIKE 'video/%' THEN chunks ELSE 0 END) AS clip_total, "
            "sum(CASE WHEN media_soundtrack=1 THEN chunks ELSE 0 END) AS soundtrack_total, "
            "count(CASE WHEN media_type LIKE 'video/%' AND media_soundtrack IS NULL THEN 1 END) AS pending_probe, "
            "count(CASE WHEN media_soundtrack=-1 THEN 1 END) AS failed_probe "
            "FROM documents) counts",
            (*active_revisions, *active_revisions),
        ).fetchone()
        sound = c.execute(
            "SELECT count(v.vector) AS indexed, count(*)-count(v.vector) AS skipped "
            "FROM document_soundtrack_vectors v JOIN documents d ON d.id=v.doc_id "
            "WHERE d.media_soundtrack=1 AND v.revision=?", (_soundtrack_revision(revisions[1]) if clips else "",),
        ).fetchone()
    total = counts["text_total"] + ((counts["image_total"] or 0) if images else 0)
    if clips:
        total += (counts["clip_total"] or 0) + (counts["soundtrack_total"] or 0) + counts["failed_probe"]
    return {"available": True, "images": images, "clips": clips, "indexed": counts["indexed"] + sound["indexed"],
            "skipped": counts["skipped"] + sound["skipped"] + (counts["failed_probe"] if clips else 0),
            "probing": counts["pending_probe"] if clips else 0, "total": total,
            "model_file": model.path.name, "projector_file": model.projector.name if model.projector else None,
            "dimensions": embeddings.VECTOR.size // 4,
            "retrying": embeddings.encoder.failed_model == model and time.monotonic() < embeddings.encoder.retry_after}


def search(query: str | dict, project_id: str | None, limit: int, *, all_projects: bool,
           media: MediaFilter = "all") -> tuple[list[dict], str]:
    model = embeddings.installed()
    if model is None:
        return [], "missing_model"
    revisions = _revisions(model)
    if isinstance(query, dict) and not revisions[1]:
        return [], "missing_projector"
    scope, scope_args = search_scope(project_id, all_projects, media)
    sql = (
        "SELECT v.chunk_id, v.vector, CASE WHEN d.media_type LIKE 'video/%' THEN 'visual' END AS matched_track "
        "FROM document_vectors v JOIN documents d ON d.id=v.doc_id "
        f"WHERE v.vector IS NOT NULL AND {CURRENT_REVISION}{scope} UNION ALL "
        "SELECT v.chunk_id, v.vector, 'soundtrack' AS matched_track FROM document_soundtrack_vectors v "
        "JOIN documents d ON d.id=v.doc_id WHERE d.media_soundtrack=1 AND v.vector IS NOT NULL AND v.revision=?" + scope
    )
    args = (*revisions, *scope_args, _soundtrack_revision(revisions[1]), *scope_args)
    with closing(db.connect()) as c:
        if not c.execute(sql + " LIMIT 1", args).fetchone():
            return [], "empty_index"
        try:
            item = embeddings.text_input(query, query=True) if isinstance(query, str) else query
            [encoded] = embeddings.encoder.encode(model, [item])
        except embeddings.Unavailable:
            return [], "encoder_unavailable"
        except embeddings.RejectedMedia:
            if isinstance(query, dict) and reference_modality(query) != "image":
                return [], "unsupported_clip"
            return [], "unsupported_image"
        c.execute("BEGIN")
        ranked = embeddings.rank(encoded, (((r["chunk_id"], r["matched_track"]), r["vector"])
                                           for r in c.execute(sql, args)), limit * 2)
        scores: dict[int, tuple[float, str | None]] = {}
        for (chunk_id, track), score in ranked:
            scores.setdefault(chunk_id, (score, track))
            if len(scores) >= limit:
                break
        if not scores:
            return [], "ready"
        hits = {row["chunk_id"]: dict(row) for row in c.execute(
            f"SELECT c.rowid AS chunk_id, {RESULT_FIELDS} FROM chunks c JOIN documents d ON d.id=c.doc_id "
            "LEFT JOIN document_pages p ON p.doc_id=d.id AND p.ord=c.ord "
            "LEFT JOIN document_media m ON m.doc_id=d.id AND m.ord=c.ord "
            "WHERE c.rowid IN (SELECT value FROM json_each(?))" + scope,
            (json.dumps(list(scores)), *scope_args),
        )}
    return ([{**hits[chunk_id], "similarity": score, "matched_track": track}
             for chunk_id, (score, track) in scores.items() if chunk_id in hits], "ready")
