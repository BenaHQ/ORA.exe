"""Raccolta di Lumen: estrazione, indicizzazione e ricerca di documenti e immagini."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from . import db, embeddings, media_clips, office, pdf_ocr, semantic_index
from .config import DATA_DIR

UPLOADS_DIR = DATA_DIR / "uploads"
TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".json", ".py", ".js", ".ts", ".tsx", ".html", ".htm", ".xml",
            ".yaml", ".yml", ".ini", ".toml", ".log", ".tex", ".c", ".cpp", ".h", ".java", ".rs", ".go", ".sql"}


@dataclass(frozen=True)
class PdfText:
    page_count: int
    embedded: dict[int, str]
    recognized: dict[int, str]
    pending: set[int]
    sha256: str | None = None

    def page_text(self, number: int) -> str:
        if number in self.pending:
            return "(OCR non disponibile per questa pagina.)"
        return self.embedded[number] or self.recognized.get(number, "")

    def render(self) -> str:
        blocks = []
        if len(self.embedded) != self.page_count:
            blocks.append(f"[PDF di {self.page_count} pagine]")
        for number in self.embedded:
            label = f"pagina {number} · OCR" if self.recognized.get(number) else f"pagina {number}"
            blocks.append(f"[{label}]\n{self.page_text(number)}")
        return "\n\n".join(blocks)


class PdfPageError(ValueError):
    pass


class PdfVersionError(ValueError):
    pass


def read_pdf(path: Path, *, page: int | None = None, ocr: bool = True,
             snapshot: bool = False, cancelled: Callable[[], bool] | None = None,
             fingerprint: bool = False, expected_sha256: str | None = None) -> PdfText:
    from pypdf import PdfReader

    with path.open("rb") as file:
        identity = os.fstat(file.fileno()) if fingerprint or expected_sha256 else None
        sha256 = None
        if identity:
            sha256 = hashlib.file_digest(file, "sha256").hexdigest()
            file.seek(0)
            if expected_sha256 and sha256 != expected_sha256:
                raise PdfVersionError("Il PDF attuale è diverso da quello citato.")
        reader = PdfReader(file)
        count = len(reader.pages)
        if page is not None and (type(page) is not int or not 1 <= page <= count):
            raise PdfPageError(f"Indica una pagina da 1 a {count}." if count else "Il PDF non contiene pagine.")
        embedded = {}
        numbers = range(1, count + 1) if page is None else (page,)
        for number in numbers:
            if cancelled and cancelled():
                raise InterruptedError("Lettura del PDF interrotta.")
            embedded[number] = (reader.pages[number - 1].extract_text() or "").strip()
        scans = [number for number, text in embedded.items() if not text] if ocr else []
        if scans and snapshot:
            # L’OCR legge la copia del file già aperto, senza riaprire il percorso del progetto.
            with tempfile.TemporaryDirectory(prefix="lumen-pdf-") as temp:
                frozen = Path(temp) / "document.pdf"
                file.seek(0)
                with frozen.open("wb") as target:
                    while block := file.read(1024 * 1024):
                        if cancelled and cancelled():
                            raise InterruptedError("Lettura del PDF interrotta.")
                        target.write(block)
                recognized = pdf_ocr.recognize(frozen, scans, cancelled=cancelled)
        else:
            recognized = pdf_ocr.recognize(path, scans, cancelled=cancelled) if scans else {}
        if identity:
            after = os.fstat(file.fileno())
            if (identity.st_size, identity.st_mtime_ns, identity.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns
            ):
                raise PdfVersionError("Il PDF è cambiato durante la lettura.")
    return PdfText(count, embedded, recognized, set(scans) - recognized.keys(), sha256)


def _legacy_pdf_text(pages: dict[int, str]) -> str:
    return "\n\n".join(f"[pagina {i}]\n{text}" for i, text in pages.items())


def extract_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _legacy_pdf_text(read_pdf(path, ocr=False).embedded)
    if ext == ".docx":
        import docx
        d = docx.Document(str(path))
        # il testo dentro le revisioni di Word (w:ins) sfugge a p.text: lo legge office.paragraph_text
        parts = [office.paragraph_text(p) for p in d.paragraphs if not office.paragraph_deleted(p)]
        for t in d.tables:
            for r in t.rows:
                parts.append(" | ".join("\n".join(office.paragraph_text(p) for p in c.paragraphs) for c in r.cells))
        return "\n".join(parts) + office.comments_text(d)
    if ext in office.OFFICE_EXT:
        return office.extract_text(path)
    if ext in (".html", ".htm"):
        import trafilatura
        raw = path.read_text("utf-8", errors="replace")
        return trafilatura.extract(raw) or raw
    if ext in TEXT_EXT or not ext:
        return path.read_text("utf-8", errors="replace")
    raise ValueError(f"Formato non supportato: {ext}")


def chunk(text: str, size: int = 1400, overlap: int = 250) -> list[str]:
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    paras = text.split("\n\n")
    chunks, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 2 <= size:
            cur = f"{cur}\n\n{p}" if cur else p
            continue
        if cur:
            chunks.append(cur)
            cur = cur[-overlap:] + "\n\n" + p if overlap else p
        else:
            cur = p
        start = 0
        while len(cur) - start > size:
            chunks.append(cur[start:start + size])
            start += size - overlap
        if start:
            cur = cur[start:]
    if cur.strip():
        chunks.append(cur)
    return chunks


def _hash(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _managed_path(path: str | Path | None) -> Path:
    if not path:
        raise FileNotFoundError("File originale non disponibile.")
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(UPLOADS_DIR.resolve()):
        raise PermissionError("Il file originale non appartiene alla raccolta di Lumen.")
    return resolved


@dataclass
class IndexedText:
    parts: list[tuple[str, int | None, bool]]
    legacy_parts: list[str] | None = None
    ocr_pages: int | None = None
    ocr_pending: int = 0
    media_type: str | None = None
    segments: list[tuple[int, int]] | None = None


def _extract(path: Path, name: str, *, legacy: bool = False) -> IndexedText:
    if path.suffix.lower() in media_clips.MIME:
        mime, segments = media_clips.segments(path)
        parts = [(name if i == 0 else "", None, False) for i in range(len(segments))]
        return IndexedText(parts, media_type=mime, segments=segments)
    if path.suffix.lower() in embeddings.IMAGE_EXT:
        return IndexedText([(name, None, False)], media_type=embeddings.image_mime(path))
    if path.suffix.lower() == ".pdf":
        pdf = read_pdf(path)
        parts = [(part, i, i in pdf.recognized) for i, text in pdf.embedded.items()
                 for part in chunk(text or pdf.recognized.get(i, ""))]
        return IndexedText(parts, chunk(_legacy_pdf_text(pdf.embedded)) if legacy else None,
                           sum(bool(text) for text in pdf.recognized.values()), len(pdf.pending))
    parts = chunk(extract_text(path))
    return IndexedText([(part, None, False) for part in parts], parts if legacy else None)


def _save_chunks(c, did: str, project_id: str | None, extracted: IndexedText) -> None:
    c.executemany("INSERT INTO chunks(text, doc_id, project_id, ord) VALUES (?,?,?,?)",
                  [(text, did, project_id or "", i) for i, (text, _, _) in enumerate(extracted.parts)])
    c.executemany("INSERT INTO document_pages(doc_id, ord, page, ocr) VALUES (?,?,?,?)",
                  [(did, i, page, ocr) for i, (_, page, ocr) in enumerate(extracted.parts) if page is not None])
    c.executemany("INSERT INTO document_media(doc_id, ord, start_ms, end_ms) VALUES (?,?,?,?)",
                  [(did, i, start, end) for i, (start, end) in enumerate(extracted.segments or [])])


def ingest(path: Path, name: str, project_id: str | None, *, verify_project: bool = False) -> dict:
    extracted = _extract(path, name)
    did = db.new_id()
    sha256 = _hash(path)
    with closing(db.connect()) as c, c:
        if verify_project and project_id:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone():
                raise FileNotFoundError("Progetto non trovato.")
        c.execute("INSERT INTO documents(id, project_id, name, path, size, chunks, created, sha256, ocr_pages, ocr_pending, media_type) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (did, project_id, name, str(path), path.stat().st_size, len(extracted.parts), db.now(), sha256,
                   extracted.ocr_pages, extracted.ocr_pending, extracted.media_type))
        _save_chunks(c, did, project_id, extracted)
        saved = c.execute("SELECT * FROM documents WHERE id=?", (did,)).fetchone()
    semantic_index.wake.set()
    return dict(saved)


def ingest_upload(source: BinaryIO, name: str, project_id: str | None) -> dict:
    suffix = Path(name).suffix.lower()
    if suffix and suffix not in TEXT_EXT | {".pdf"} | office.OFFICE_EXT | embeddings.IMAGE_EXT | media_clips.MIME.keys():
        raise ValueError(f"Formato non supportato: {suffix}")
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    dest: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix="doc-", suffix=suffix, dir=UPLOADS_DIR, delete=False) as file:
            dest = Path(file.name)
            shutil.copyfileobj(source, file, length=64 * 1024)
        return ingest(dest, name, project_id, verify_project=True)
    except Exception:
        if dest is not None:
            dest.unlink(missing_ok=True)
        raise


def reindex(doc_id: str) -> dict:
    with closing(db.connect()) as c, c:
        doc = c.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
        if doc is None:
            raise FileNotFoundError("Documento non trovato.")
        path = _managed_path(doc["path"])
        sha256 = _hash(path)
        known = doc["sha256"]
        if known and known != sha256:
            raise ValueError("Il file originale è cambiato. Puoi caricarlo come nuovo documento.")
        extracted = _extract(path, doc["name"], legacy=not known)
        if _hash(path) != sha256:
            raise ValueError("Il file originale è cambiato durante la lettura.")
        if doc["ocr_pages"] and (extracted.ocr_pending or (extracted.ocr_pages or 0) < doc["ocr_pages"]):
            raise ValueError("L’OCR non ha riletto tutte le pagine. L’indice già salvato è ancora disponibile.")
        if not c.execute("UPDATE documents SET chunks=?, sha256=?, ocr_pages=?, ocr_pending=?, media_type=?, media_soundtrack=NULL "
                         "WHERE id=? AND path=? AND sha256 IS ? AND ocr_pages IS ? AND ocr_pending IS ?",
                         (len(extracted.parts), sha256, extracted.ocr_pages, extracted.ocr_pending, extracted.media_type,
                          doc_id, doc["path"], known, doc["ocr_pages"], doc["ocr_pending"])).rowcount:
            raise ValueError("La raccolta è cambiata. Riapri il documento.")
        if not known:
            indexed = [row["text"] for row in c.execute("SELECT text FROM chunks WHERE doc_id=? ORDER BY ord", (doc_id,))]
            if extracted.legacy_parts != indexed:
                raise ValueError("Il file attuale non corrisponde agli estratti salvati. Puoi caricarlo come nuovo documento.")
        c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM document_pages WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM document_media WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM document_vectors WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM document_soundtrack_vectors WHERE doc_id=?", (doc_id,))
        _save_chunks(c, doc_id, doc["project_id"], extracted)
        saved = dict(c.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())
    semantic_index.wake.set()
    return saved


def original(doc: dict) -> Path:
    path = _managed_path(doc["path"])
    av = (doc.get("media_type") or "").startswith(("audio/", "video/"))
    digest = media_clips.digest(path, media_clips.stamp(path)) if av else _hash(path)
    if not doc["sha256"] or digest != doc["sha256"]:
        raise ValueError("L’originale non corrisponde alla versione indicizzata.")
    return path


def delete(doc_id: str) -> None:
    d = db.row("SELECT * FROM documents WHERE id=?", (doc_id,))
    c = db.conn()
    with c:
        c.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
    if d and d["path"] and not db.row("SELECT 1 FROM documents WHERE path=? LIMIT 1", (d["path"],)):
        try:
            _managed_path(d["path"]).unlink(missing_ok=True)
        except (OSError, RuntimeError, ValueError):
            pass


def _fts_query(q: str) -> str:
    words = [w for w in re.findall(r"\w{2,}", q.lower())][:16]
    return " OR ".join(f'"{w}"' for w in words)


def _lexical(query: str, project_id: str | None, k: int, *, all_projects: bool,
             media: semantic_index.MediaFilter) -> list[dict]:
    fq = _fts_query(query)
    if not fq:
        return []
    # La ricerca FTS sta in una subquery: documents ha una colonna "chunks" che renderebbe ambiguo il MATCH.
    sql = (f"SELECT {semantic_index.RESULT_FIELDS}, c.score FROM "
           "(SELECT text, doc_id, ord, bm25(chunks) AS score FROM chunks WHERE chunks MATCH ?) AS c "
           "JOIN documents AS d ON d.id = c.doc_id "
           "LEFT JOIN document_pages AS p ON p.doc_id = c.doc_id AND p.ord = c.ord "
           "LEFT JOIN document_media AS m ON m.doc_id = c.doc_id AND m.ord = c.ord")
    params: list = [fq]
    scope, scope_args = semantic_index.search_scope(project_id, all_projects, media)
    sql += " WHERE 1=1" + scope
    params.extend(scope_args)
    sql += " ORDER BY c.score, c.doc_id, c.ord LIMIT ?"
    params.append(k)
    with closing(db.connect()) as c:
        return [dict(row) for row in c.execute(sql, params)]


def search(query: str, project_id: str | None = None, k: int = 6, *,
           all_projects: bool = False, lexical_only: bool = False, media: semantic_index.MediaFilter = "all") -> list[dict]:
    return search_report(query, project_id, k, all_projects=all_projects, lexical_only=lexical_only, media=media)["hits"]


def search_report(query: str | dict, project_id: str | None = None, k: int = 6, *,
                  all_projects: bool = False, lexical_only: bool = False, media: semantic_index.MediaFilter = "all") -> dict:
    if isinstance(query, dict):
        hits, state = semantic_index.search(query, project_id, k, all_projects=all_projects, media=media)
        return {"method": semantic_index.reference_modality(query), "semantic": state, "hits": [
            {"score": 0.0, **{key: value for key, value in hit.items() if key != "chunk_id"}} for hit in hits
        ]}
    if not query.strip() or k <= 0:
        return {"method": "lexical", "semantic": "not_requested", "hits": []}
    lexical = _lexical(query, project_id, k, all_projects=all_projects, media=media)
    if lexical_only or not any(char.isalnum() for char in query):
        return {"method": "lexical", "semantic": "not_requested", "hits": lexical}
    semantic, state = semantic_index.search(query, project_id, k, all_projects=all_projects, media=media)
    method = "hybrid" if state == "ready" else "lexical"
    if not semantic:
        return {"method": method, "semantic": state, "hits": lexical}
    combined: dict[tuple[str, int], dict] = {}
    weights: dict[tuple[str, int], float] = {}
    semantic_weight = 1.10 if semantic[0]["similarity"] >= 0.72 else 0.95
    for matches, weight in ((lexical, 1.0), (semantic, semantic_weight)):
        for rank, hit in enumerate(matches, start=1):
            key = (hit["doc_id"], hit["ordinal"])
            if key in combined:
                # La ricerca semantica legge il testo corrente anche se nel frattempo è stato reindicizzato.
                hit = {**combined[key], **hit}
            else:
                hit = dict(hit)
            hit.pop("chunk_id", None)
            hit.setdefault("score", 0.0)
            combined[key] = hit
            weights[key] = weights.get(key, 0.0) + weight / (12 + rank)
    hits = [combined[key] for key in sorted(combined, key=weights.__getitem__, reverse=True)[:k]]
    return {"method": method, "semantic": state, "hits": hits}
