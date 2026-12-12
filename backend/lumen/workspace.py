"""Cartella di lavoro delle chat: elenco file, anteprime, allegati e modifiche fatte dal modello.

Le modifiche si ricavano confrontando la cartella prima e dopo ogni turno: così valgono allo stesso modo
per i tool locali (write_file, run_python) e per le CLI cloud, che scrivono i file da sole.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import logging
import mimetypes
import os
import re
import stat
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from . import audio_transcription, db, folder_access, rag

IGNORE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache",
               ".idea", ".vs", "dist", "build", ".next", ".cache"}
TEXT_EXT = {".txt", ".md", ".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".csv", ".tsv", ".html", ".htm", ".css",
            ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".sh", ".ps1", ".bat", ".sql", ".r", ".java", ".c",
            ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".kt", ".lua", ".tex", ".svg", ".log",
            ".env.example", ".gitignore", ".m", ".jl", ".vue", ".svelte"}
DOC_EXT = {".pdf", ".docx", ".xlsx", ".xlsm", ".pptx"}
MAX_FILES = 3000
MAX_TEXT = 256 * 1024          # file più grandi non entrano nel confronto testuale
MAX_SNAPSHOT = 24 * 1024 * 1024
MAX_BINARY_SNAPSHOT = 8 * 1024 * 1024
MAX_RESULT_FILE = 16 * 1024 * 1024
MAX_RESULT_SNAPSHOT = 32 * 1024 * 1024
ATTACH_DIR = "allegati"
log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_changes (
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, path TEXT NOT NULL, kind TEXT NOT NULL,
  before TEXT, after TEXT, binary INTEGER DEFAULT 0, created REAL
);
CREATE INDEX IF NOT EXISTS idx_changes_chat ON file_changes(chat_id, created);
CREATE TABLE IF NOT EXISTS remote_artifacts (
  change_id TEXT PRIMARY KEY REFERENCES file_changes(id) ON DELETE CASCADE,
  data BLOB NOT NULL
);
"""


def init() -> None:
    c = db.conn()
    c.executescript(SCHEMA)
    existing = {row["name"] for row in c.execute("PRAGMA table_info(file_changes)")}
    columns = {
        "workspace_root": "TEXT", "before_bytes": "BLOB", "before_mode": "INTEGER",
        "after_digest": "TEXT", "after_mode": "INTEGER", "reversible": "INTEGER NOT NULL DEFAULT 0", "undone": "REAL",
    }
    with c:
        for name, kind in columns.items():
            if name not in existing:
                c.execute(f"ALTER TABLE file_changes ADD COLUMN {name} {kind}")
        c.execute("CREATE INDEX IF NOT EXISTS idx_changes_workspace ON file_changes(workspace_root, path, created)")


def resolve_path(root: Path, path: str | Path) -> Path:
    root = root.resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        raise PermissionError("Percorso fuori dalla cartella di lavoro")
    return target


def is_text(p: Path) -> bool:
    if p.suffix.lower() in TEXT_EXT or not p.suffix:
        try:
            with p.open("rb") as f:
                return b"\x00" not in f.read(2048)
        except OSError:
            return False
    return False


def walk(root: Path, *, limit: int | None = MAX_FILES, errors: list[Exception] | None = None,
         accept: Callable[[str], bool] | None = None) -> list[Path]:
    out: list[Path] = []
    if not root.exists():
        return out
    stack = [root]
    while stack and (limit is None or len(out) < limit):
        d = stack.pop()
        try:
            entries = sorted(d.iterdir(), key=lambda x: x.name.lower())
        except OSError as e:
            if errors is not None:
                errors.append(e)
            continue
        for e in entries:
            if e.is_symlink() or e.is_junction():
                continue
            try:
                resolve_path(root, e.relative_to(root))
            except (OSError, RuntimeError, ValueError) as e:
                if errors is not None:
                    errors.append(e)
                continue
            if e.is_dir():
                if e.name not in IGNORE_DIRS and not e.name.startswith("."):
                    stack.append(e)
            elif e.is_file() and (accept is None or accept(e.relative_to(root).as_posix())):
                out.append(e)
                if limit is not None and len(out) >= limit:
                    break
    return out


def rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def listing(root: Path, *, accept: Callable[[str], bool] | None = None) -> list[dict]:
    files = []
    for p in walk(root, accept=accept):
        try:
            st = p.stat()
        except OSError:
            continue
        files.append({"path": rel(root, p), "size": st.st_size, "mtime": st.st_mtime})
    files.sort(key=lambda f: f["path"].lower())
    return files


def read_preview(root: Path, path: str, *, page: int | None = None, expected_sha256: str | None = None,
                 policy: folder_access.Policy | None = None) -> dict:
    try:
        p = folder_access.checked_target(root.resolve(), path, policy) if policy else resolve_path(root, path)
    except PermissionError as e:
        raise FileNotFoundError(path) from e
    if not p.is_file():
        raise FileNotFoundError(path)
    ext = p.suffix.lower()
    if expected_sha256 and ext != ".pdf":
        raise rag.PdfVersionError("Il file attuale è diverso dal PDF citato.")
    size = p.stat().st_size
    mime = mimetypes.guess_type(p.name)[0] or ""
    if mime.startswith("image/") and ext != ".svg" and size < 12 * 1024 * 1024:
        return {"kind": "image", "path": path, "size": size,
                "data": f"data:{mime};base64,{base64.b64encode(p.read_bytes()).decode()}"}
    if ext in DOC_EXT:
        result = {"kind": "document", "path": path, "size": size}
        try:
            if ext == ".pdf":
                pdf = rag.read_pdf(p, page=page, snapshot=True, expected_sha256=expected_sha256)
                if page is not None:
                    return {**result, "page": page, "page_count": pdf.page_count,
                            "ocr": bool(pdf.recognized.get(page)), "text": pdf.page_text(page)[:200_000]}
                return {**result, "text": pdf.render()[:200_000]}
            return {**result, "text": rag.extract_text(p)[:200_000]}
        except (rag.PdfPageError, rag.PdfVersionError):
            raise
        except Exception as e:  # noqa: BLE001
            return {"kind": "binary", "path": path, "size": size, "error": str(e)}
    if is_text(p):
        return {"kind": "text", "path": path, "size": size, "ext": ext.lstrip("."),
                "text": p.read_text("utf-8", errors="replace")[:400_000]}
    return {"kind": "binary", "path": path, "size": size}


# ---------------------------------------------------------------- modifiche
@dataclass(frozen=True)
class FileState:
    mtime_ns: int
    size: int
    mode: int
    data: bytes | None
    text: str | None
    digest: str | None


@dataclass(frozen=True)
class Snapshot:
    files: dict[str, FileState]
    complete: bool


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot(root: Path, *, accept: Callable[[str], bool] | None = None) -> Snapshot:
    files: dict[str, FileState] = {}
    errors: list[Exception] = []
    paths = walk(root, limit=MAX_FILES + 1, errors=errors, accept=accept)
    usage = {"text": 0, "binary": 0}
    budgets = {"text": MAX_SNAPSHOT, "binary": MAX_BINARY_SNAPSHOT}
    for p in paths[:MAX_FILES]:
        try:
            st = p.stat()
        except OSError as e:
            errors.append(e)
            continue
        data, text, digest = None, None, None
        text_extension = p.suffix.lower() in TEXT_EXT or not p.suffix
        eligible = ("text", "binary") if text_extension else ("binary",)
        if st.st_size <= MAX_TEXT and any(usage[k] + st.st_size <= budgets[k] for k in eligible):
            try:
                with p.open("rb") as f:
                    raw = f.read(MAX_TEXT + 1)
                    check = os.fstat(f.fileno())
                bucket = "text" if text_extension and b"\x00" not in raw[:2048] else "binary"
                if (len(raw) == st.st_size and check.st_mtime_ns == st.st_mtime_ns
                        and len(raw) + usage[bucket] <= budgets[bucket]):
                    data = raw
                    digest = _digest(raw)
                    usage[bucket] += len(raw)
                    if bucket == "text":
                        text = raw.decode("utf-8", errors="replace")
            except OSError:
                pass
        files[rel(root, p)] = FileState(st.st_mtime_ns, st.st_size, stat.S_IMODE(st.st_mode), data, text, digest)
    return Snapshot(files, not errors and len(paths) <= MAX_FILES)


def _result_bytes(root: Path, path: str, state: FileState, available: int) -> bytes | None:
    limit = min(MAX_RESULT_FILE, available)
    if state.size > limit:
        return None
    if state.data is not None:
        return state.data
    try:
        target = folder_access.direct_target(root, folder_access.relative_path(path))
        with target.open("rb") as file:
            first = os.fstat(file.fileno())
            if not stat.S_ISREG(first.st_mode) or (first.st_size, first.st_mtime_ns) != (state.size, state.mtime_ns):
                return None
            data = file.read(state.size + 1)
            last = os.fstat(file.fileno())
        if len(data) == state.size and (last.st_size, last.st_mtime_ns) == (state.size, state.mtime_ns):
            return data
    except (OSError, ValueError):
        pass
    return None


def record_changes(chat_id: str, root: Path, before: Snapshot, after: Snapshot, *, isolated: bool,
                   capture_results: bool = False) -> int:
    rows = []
    results = []
    remaining = MAX_RESULT_SNAPSHOT
    for path in sorted(set(before.files) | set(after.files)):
        if path.startswith(ATTACH_DIR + "/"):
            continue  # gli allegati li carica l'utente, non il modello
        b, a = before.files.get(path), after.files.get(path)
        if b and a:
            if b.digest and a.digest:
                if b.digest == a.digest and b.mode == a.mode:
                    continue
            elif (b.mtime_ns, b.size, b.mode) == (a.mtime_ns, a.size, a.mode):
                continue
        if (b is None and not before.complete) or (a is None and not after.complete):
            continue
        kind = "added" if not b else "deleted" if not a else "modified"
        binary = int((b is not None and b.text is None) or (a is not None and a.text is None))
        reversible = isolated and (b is None or b.data is not None) and (a is None or a.digest is not None)
        change_id = db.new_id()
        digest = a.digest if a else None
        if a and capture_results:
            data = _result_bytes(root, path, a, remaining)
            if data is not None:
                results.append((change_id, data))
                remaining -= len(data)
                digest = digest or _digest(data)
        rows.append((change_id, chat_id, path, kind, b.text if b else None, a.text if a else None, binary, db.now(),
                     str(root), b.data if b and reversible else None, b.mode if b else None,
                     digest, a.mode if a else None, int(reversible)))
    if rows:
        with closing(db.connect()) as c, c:
            c.executemany("INSERT INTO file_changes(id, chat_id, path, kind, before, after, binary, created, "
                          "workspace_root, before_bytes, before_mode, after_digest, after_mode, reversible) "
                          "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            if results:
                c.executemany("INSERT INTO remote_artifacts(change_id, data) VALUES (?,?)", results)
    return len(rows)


def _diff(path: str, before: str | None, after: str | None) -> tuple[str, int, int]:
    lines = list(difflib.unified_diff((before or "").splitlines(), (after or "").splitlines(),
                                      f"a/{path}", f"b/{path}", lineterm="", n=3))[2:]
    added = sum(1 for line in lines if line.startswith("+"))
    removed = sum(1 for line in lines if line.startswith("-"))
    return "\n".join(lines)[:300_000], added, removed


def changes(chat_id: str, root: Path | None = None) -> list[dict]:
    """Ultimo stato di ogni file toccato nella chat, con diff rispetto alla prima versione vista."""
    with closing(db.connect()) as c:
        rows = c.execute("SELECT id, path, kind, before, after, binary, created, reversible, workspace_root "
                         "FROM file_changes WHERE chat_id=? AND undone IS NULL ORDER BY created, rowid", (chat_id,)).fetchall()
    per: dict[str, dict] = {}
    for r in rows:
        if root and r["workspace_root"] and Path(r["workspace_root"]) != root:
            continue
        cur = per.get(r["path"])
        if cur is None:
            per[r["path"]] = dict(r) | {"first_before": r["before"], "first_kind": r["kind"]}
        else:
            cur.update(dict(r) | {"binary": r["binary"] or cur["binary"], "latest_binary": r["binary"]})
    out = []
    for path, r in per.items():
        kind = r["kind"]
        if r["first_kind"] == "added" and kind != "deleted":
            kind = "added"
        diff, added, removed = ("", 0, 0) if r["binary"] else _diff(path, r["first_before"], r["after"])
        if kind == "modified" and not diff and not r["binary"] and not r["reversible"]:
            continue
        undo = None
        if r["reversible"]:
            latest_binary = r.get("latest_binary", r["binary"])
            latest_diff = "" if latest_binary else _diff(path, r["before"], r["after"])[0]
            undo = {"id": r["id"], "kind": r["kind"], "diff": latest_diff}
        out.append({"path": path, "kind": kind, "binary": bool(r["binary"]), "added": added, "removed": removed,
                    "diff": diff, "updated": r["created"], "undo": undo})
    out.sort(key=lambda x: -x["updated"])
    return out


class UndoConflict(RuntimeError):
    pass


def _undo_target(root: Path, path: str) -> Path:
    rel_path = Path(path)
    if rel_path.anchor or ".." in rel_path.parts or not rel_path.parts:
        raise UndoConflict("Percorso di ripristino non valido.")
    target = resolve_path(root, rel_path)
    if target != root / rel_path or (root / rel_path).is_symlink():
        raise UndoConflict("Il percorso è collegato a un altro file.")
    return target


def _verify_current(target: Path, digest: str | None, mode: int | None) -> None:
    if target.is_symlink() or target.is_junction():
        raise UndoConflict("Il percorso è collegato a un altro file.")
    if digest is None:
        if target.exists():
            raise UndoConflict("Il file è stato ricreato dopo la modifica registrata.")
        return
    try:
        if not target.is_file():
            raise UndoConflict("Il file è stato spostato o eliminato dopo la modifica registrata.")
        with target.open("rb") as f:
            actual_mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
            data = f.read(MAX_TEXT + 1)
    except FileNotFoundError as e:
        raise UndoConflict("Il file è stato spostato o eliminato dopo la modifica registrata.") from e
    if _digest(data) != digest or (mode is not None and actual_mode != mode):
        raise UndoConflict("Il file è cambiato dopo la modifica registrata. Riapri il confronto prima di intervenire.")


def _move_without_replacing(src: Path, target: Path) -> None:
    if os.name == "nt":
        src.rename(target)
    else:
        os.link(src, target)
        src.unlink()


def publish_new_file(target: Path, data: bytes, *, check: Callable[[], Path]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".lumen-", delete=False) as file:
        stage = Path(file.name)
    try:
        stage.write_bytes(data)
        if check() != target:
            raise PermissionError("Il percorso di destinazione è cambiato.")
        _move_without_replacing(stage, target)
    finally:
        stage.unlink(missing_ok=True)


def _cleanup_stage(stage: Path) -> None:
    try:
        for item in stage.iterdir():
            try:
                item.unlink()
            except PermissionError:
                if os.name != "nt" or item.stat().st_nlink > 1:
                    raise
                item.chmod(stat.S_IWRITE)
                item.unlink()
        stage.rmdir()
    except OSError:
        log.warning("File temporanei del ripristino conservati in %s", stage)


def undo(chat_id: str, root: Path, change_id: str) -> str:
    with closing(db.connect()) as c:
        change = c.execute("SELECT * FROM file_changes WHERE id=? AND chat_id=?", (change_id, chat_id)).fetchone()
        if change is None:
            raise LookupError("Modifica non trovata.")
        if not change["reversible"] or change["undone"] is not None:
            raise UndoConflict("Questa modifica non è più disponibile per il ripristino.")
        if Path(change["workspace_root"]) != root:
            raise UndoConflict("La modifica appartiene a un’altra cartella di lavoro.")
        latest = c.execute(
            "SELECT id FROM file_changes WHERE path=? AND workspace_root=? AND undone IS NULL "
            "ORDER BY created DESC, rowid DESC LIMIT 1", (change["path"], change["workspace_root"]),
        ).fetchone()
        if latest is None or latest["id"] != change_id:
            raise UndoConflict("È disponibile una modifica più recente per questo file.")
        target = _undo_target(root, change["path"])
        expected = change["after_digest"]
        expected_mode = change["after_mode"]
        _verify_current(target, expected, expected_mode)
        target.parent.mkdir(parents=True, exist_ok=True)
        stage = resolve_path(root, Path(tempfile.mkdtemp(dir=target.parent, prefix=".lumen-ripristino-")))
        before, backup = stage / "precedente", stage / target.name
        # Due nomi distinti anche quando il file utente si chiama "precedente".
        if before == backup:
            before = stage / "versione-precedente"
        moved = restored = retain = False
        try:
            if change["kind"] != "added":
                before.write_bytes(change["before_bytes"])
                os.chmod(before, change["before_mode"])
            if expected is not None:
                target.rename(backup)
                moved = True
                _verify_current(backup, expected, expected_mode)
            if change["kind"] != "added":
                _move_without_replacing(before, target)
                restored = True
            with c:
                cursor = c.execute("UPDATE file_changes SET undone=? WHERE id=? AND undone IS NULL", (db.now(), change_id))
                if cursor.rowcount != 1:
                    raise UndoConflict("La modifica è già stata annullata.")
        except BaseException:
            try:
                if restored:
                    _verify_current(target, _digest(change["before_bytes"]), change["before_mode"])
                    target.unlink()
                if moved:
                    _move_without_replacing(backup, target)
            except (OSError, UndoConflict) as e:
                retain = moved
                if retain:
                    raise UndoConflict(f"Il file è cambiato durante il ripristino. La copia precedente è in {backup}.") from e
                raise
            raise
        finally:
            if not retain:
                _cleanup_stage(stage)
    return change["path"]


# ---------------------------------------------------------------- allegati e menzioni
def save_upload(root: Path, name: str, data: bytes) -> str:
    safe = re.sub(r"[\\/:*?\"<>|]+", "_", Path(name).name).strip() or "file"
    d = resolve_path(root, ATTACH_DIR)
    d.mkdir(parents=True, exist_ok=True)
    target = d / safe
    stem, suf, i = target.stem, target.suffix, 1
    while True:
        resolve_path(root, target)
        try:
            with target.open("xb") as f:
                f.write(data)
            return rel(root.resolve(), target)
        except FileExistsError:
            target = d / f"{stem} ({i}){suf}"
            i += 1


def read_attachment(root: Path, path: str, *, recognize_pdf: bool = False, recognize_audio: bool = False,
                    policy: folder_access.Policy | None = None,
                    cancelled: Callable[[], bool] | None = None) -> str | rag.PdfText | audio_transcription.Transcript | None:
    try:
        p = folder_access.checked_target(root.resolve(), path, policy) if policy else resolve_path(root, path)
        if not p.is_file():
            return None
        if p.suffix.lower() == ".pdf" and recognize_pdf:
            return rag.read_pdf(p, snapshot=True, cancelled=cancelled, fingerprint=True)
        if recognize_audio and p.suffix.lower() in audio_transcription.AUDIO_EXT:
            return audio_transcription.transcribe_file(p, cancelled=cancelled)
        if p.suffix.lower() in DOC_EXT:
            return rag.extract_text(p)
        if is_text(p):
            return p.read_text("utf-8", errors="replace")
        return None
    except (InterruptedError, audio_transcription.TranscriptionError):
        raise
    except PermissionError:
        if policy:
            raise
        return None
    except Exception:  # noqa: BLE001
        return None


def attachment_text(root: Path, path: str, limit: int = 40_000) -> str | None:
    """Testo di un file da passare al modello (None se non leggibile come testo)."""
    text = read_attachment(root, path)
    if not isinstance(text, str):
        return None
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…[troncato, {len(text) - limit} caratteri omessi]"


MENTION_RE = re.compile(r"(?:^|\s)@([^\s`]+)")


def mentions(root: Path, content: str, *, accept: Callable[[str], bool] | None = None) -> list[str]:
    out = []
    for m in MENTION_RE.finditer(content or ""):
        cand = m.group(1).rstrip(".,;:!?)")
        try:
            if accept is not None and not accept(cand):
                continue
            if resolve_path(root, cand).is_file() and cand not in out:
                out.append(cand)
        except (OSError, RuntimeError, ValueError):
            continue
    return out
