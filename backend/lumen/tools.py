"""Tool integrati, registro e autorizzazioni (modalità: chiedi / automatico / accesso completo)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event
from typing import Any, Awaitable, Callable

from . import memory_guide as memory_rules
from . import attachment_context, audio_transcription, browser_policy, calendar_invite, clarifications, db, folder_access, image_generation, media_clips, memory_files, memory_private, office, pdf_tools, rag, sheet_compare, skills, web_tools, workspace
from .browser import browser
from .config import DATA_DIR, load_settings
from .engines import CREATE_NO_WINDOW
from .evidence import Evidence, file_link
from .mcp_client import Server, mcp_manager, project_servers

# Gruppi mostrati nella UI (toggle nel composer)
GROUPS = {
    "web": "Ricerca web",
    "knowledge": "Conoscenza",
    "memory": "Memoria",
    "files": "File e codice",
    "images": "Immagini locali",
    "browser": "Browser",
    "skills": "Skill",
    "mcp": "MCP",
    "plan": "Piano",
}


class Tool:
    def __init__(self, name: str, group: str, risk: str, description: str, params: dict,
                 fn: Callable[..., Awaitable[str | Evidence]] | None, label: str) -> None:
        self.name, self.group, self.risk, self.description = name, group, risk, description
        self.params, self.fn, self.label = params, fn, label

    def spec(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.params}}


def obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


S = {"type": "string"}
I = {"type": "integer"}
B = {"type": "boolean"}


WORKTREES_DIR = DATA_DIR / "worktrees"


def worktree_record(chat_id: str) -> Path | None:
    return WORKTREES_DIR / f"{chat_id}.json" if chat_id and chat_id.replace("-", "").isalnum() else None


def chat_worktree(chat_id: str) -> dict | None:
    """Worktree Git dedicato alla chat (data/worktrees/<chat>.json), se esiste ancora su disco."""
    record = worktree_record(chat_id)
    if record is None or not record.is_file():
        return None
    try:
        info = json.loads(record.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(info, dict) and isinstance(info.get("root"), str) and Path(info["root"]).is_dir():
        return info
    return None


def workspace_root(chat_id: str, project: dict | None) -> Path:
    if project:
        tree = chat_worktree(chat_id)
        if tree:
            return Path(tree["root"])
    project = project or {}
    folder = project.get("folder")
    return Path(folder) if folder else DATA_DIR / "workspace" / (project.get("id") or chat_id)


class Ctx:
    """Contesto di esecuzione di un tool (chat, progetto, cartella di lavoro)."""

    def __init__(self, chat_id: str, project: dict | None, *, planning: bool = False,
                 cancelled: Callable[[], bool] | None = None) -> None:
        self.chat_id = chat_id
        self.project = project
        self.planning = planning
        self.cancelled = cancelled
        self.folder_policy = folder_access.for_project(project)
        self.mcp_bindings: dict[str, Server] | None = None
        self.allow_private_web = False
        # Il file privato della memoria: solo per i modelli locali (chat._turn_model).
        self.private_memory = False
        # Bersaglio del browser fissato alla richiesta (chat._turn_model): l'azione decade se non vale più.
        self.browser_target: dict | None = None
        self.root = workspace_root(chat_id, project)
        self.root.mkdir(parents=True, exist_ok=True)
        if self.folder_policy or planning:
            self.root = self.root.resolve()

    def safe(self, rel: str, access: folder_access.Access = "read") -> Path:
        if self.folder_policy:
            return folder_access.checked_target(self.root, rel, self.folder_policy, access)
        return workspace.resolve_path(self.root, rel)

    def visible(self, path: str, access: folder_access.Access = "read") -> bool:
        try:
            self.safe(path, access)
        except (OSError, ValueError, RuntimeError):
            return False
        return True


def _clip(s: str, n: int = 12000) -> str:
    return s if len(s) <= n else s[:n] + f"\n…[troncato, {len(s) - n} caratteri omessi]"


# ---------------------------------------------------------------- implementazioni
async def web_search(ctx: Ctx, query: str, max_results: int | None = None, period: str = "") -> web_tools.Evidence:
    return await web_tools.search(query, max_results, period)


async def fetch_url(ctx: Ctx, url: str) -> web_tools.Evidence:
    return await web_tools.fetch(url, allow_private=ctx.allow_private_web and not (ctx.folder_policy or ctx.planning))


async def knowledge_search(ctx: Ctx, query: str) -> str | Evidence:
    hits = await asyncio.to_thread(rag.search, query, (ctx.project or {}).get("id"), k=6)
    if not hits:
        return "Nessun documento pertinente nella knowledge base."
    blocks, sources = [], []
    for i, hit in enumerate(hits, start=1):
        digest = hashlib.sha256(hit["text"].encode("utf-8")).hexdigest()[:12]
        ref = f"#doc-{hit['doc_id']}-{hit['ordinal']}-{digest}"
        mime = hit.get("media_type") or ""
        start, end = hit.get("start_ms"), hit.get("end_ms")
        track = hit.get("matched_track")
        if start is not None and end is not None:
            medium = {"soundtrack": "audio del video", "visual": "scena"}.get(track, mime.split("/")[0])
            location = f"{medium} {media_clips.clock(start)}–{media_clips.clock(end)}"
            snippet = "Segmento multimediale dalla raccolta. La fonte apre l’originale al punto indicato."
        elif mime.startswith("image/"):
            location, snippet = "immagine", "Immagine dalla raccolta. La fonte apre l’originale."
        else:
            location = f"pagina {hit['page']}" if hit["page"] else f"estratto {hit['ordinal']}"
            snippet = hit["text"]
        origin = " · testo riconosciuto con OCR" if hit["ocr"] else ""
        blocks.append(f"Documento: {hit['name']} · {location}{origin}\n"
                      f"Citazione: [Documento {i}, {location}]({ref})\n\n{snippet}")
        sources.append({"kind": "document", "ref": ref, "title": hit["name"], "doc_id": hit["doc_id"],
                        "page": hit["page"], "ordinal": hit["ordinal"], "snippet": snippet,
                        "has_original": bool(hit["has_original"]), "ocr": bool(hit["ocr"]),
                        "media_type": hit.get("media_type"), "start_ms": start, "end_ms": end,
                        "matched_track": track})
    return Evidence("\n\n---\n\n".join(blocks), sources)


async def memory_read(ctx: Ctx, path: str = "") -> str | Evidence:
    text, sources = await asyncio.to_thread(memory_files.read_text, path)
    return Evidence(text, sources) if sources else text


async def memory_search(ctx: Ctx, query: str) -> str | Evidence:
    text, sources = await asyncio.to_thread(memory_files.search_text, query)
    return Evidence(text, sources) if sources else text


async def memory_guide(ctx: Ctx) -> str:
    return await asyncio.to_thread(memory_rules.text)


async def _memory_change(change: dict) -> str:
    out = await asyncio.to_thread(memory_files.apply, change)
    if not out["changed"]:
        return f"Nessuna modifica: {out['path']} era già così."
    verb = {"write": "Salvato", "append": "Aggiornato", "replace": "Aggiornato", "delete": "Eliminato"}[change["op"]]
    return f"{verb} il file di memoria {out['path']}."


async def memory_write(ctx: Ctx, path: str, content: str, description: str = "", name: str = "") -> str:
    return await _memory_change({"op": "write", "path": path, "text": content, "description": description, "name": name})


async def memory_append(ctx: Ctx, path: str, text: str, after: str = "") -> str:
    return await _memory_change({"op": "append", "path": path, "text": text, "after": after})


async def memory_replace(ctx: Ctx, path: str, old: str, new: str = "") -> str:
    return await _memory_change({"op": "replace", "path": path, "old": old, "new": new})


async def memory_delete(ctx: Ctx, path: str) -> str:
    return await _memory_change({"op": "delete", "path": path})


def _private_allowed(ctx: Ctx) -> None:
    if not ctx.private_memory:
        raise PermissionError("Il file privato della memoria è disponibile solo ai modelli locali.")


async def private_read(ctx: Ctx) -> str:
    _private_allowed(ctx)
    return await asyncio.to_thread(memory_private.read_text)


async def _private_change(ctx: Ctx, change: dict) -> str:
    _private_allowed(ctx)
    out = await asyncio.to_thread(memory_private.apply, change)
    return "File privato aggiornato." if out["changed"] else "Nessuna modifica: il file privato era già così."


async def private_append(ctx: Ctx, text: str, after: str = "") -> str:
    return await _private_change(ctx, {"op": "append", "text": text, "after": after})


async def private_replace(ctx: Ctx, old: str, new: str = "") -> str:
    return await _private_change(ctx, {"op": "replace", "old": old, "new": new})


async def load_skill(ctx: Ctx, name: str) -> str:
    s = skills.get_enabled(name, ctx.project)
    if not s:
        raise LookupError("Skill non disponibile in questa chat.")
    return skills.render(s)


async def read_skill_file(ctx: Ctx, name: str, path: str) -> str:
    if not skills.get_enabled(name, ctx.project):
        raise LookupError("Skill non disponibile in questa chat.")
    file = skills.resource_path(name, path)
    result = workspace.attachment_text(file.parent, file.name, limit=12000)
    if result is None:
        raise ValueError("La risorsa non è leggibile come testo. Puoi copiarla nella cartella di lavoro.")
    return result


async def copy_skill_file(ctx: Ctx, name: str, path: str, destination: str) -> str:
    if not skills.get_enabled(name, ctx.project):
        raise LookupError("Skill non disponibile in questa chat.")
    src = skills.resource_path(name, path)
    dest = ctx.safe(destination, "write")
    if src.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("La risorsa supera il limite di 32 MB.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as source, dest.open("xb") as target:
        shutil.copyfileobj(source, target)
    return f"Risorsa copiata in {dest.relative_to(ctx.root.resolve()).as_posix()}."


async def list_files(ctx: Ctx, path: str = ".") -> str:
    p = ctx.safe(path)
    if not p.exists():
        return "La cartella non esiste."
    items = sorted((i for i in p.iterdir() if not i.is_symlink() and not i.is_junction()
                    and (not ctx.folder_policy or ctx.visible(i.relative_to(ctx.root).as_posix()))),
                   key=lambda x: (x.is_file(), x.name.lower()))[:300]
    return "\n".join(f"{'📄' if i.is_file() else '📁'} {i.name}" + (f"  ({i.stat().st_size} B)" if i.is_file() else "")
                     for i in items) or "(vuota)"


async def read_file(ctx: Ctx, path: str, page: int | None = None) -> str | Evidence:
    abandoned = Event()

    def cancelled() -> bool:
        return abandoned.is_set() or bool(ctx.cancelled and ctx.cancelled())

    def read() -> str | Evidence:
        p = ctx.safe(path)
        if p.suffix.lower() == ".pdf":
            pdf = rag.read_pdf(p, page=page, snapshot=True, cancelled=cancelled, fingerprint=True)
            evidence = attachment_context.render_file(p.relative_to(ctx.root.resolve()).as_posix(), pdf, 12_000)
            return evidence if evidence.sources else _clip(evidence.text)
        if page is not None:
            raise ValueError("Il numero di pagina è disponibile per i file PDF.")
        if p.suffix.lower() in audio_transcription.AUDIO_EXT:
            transcript = audio_transcription.transcribe_file(p, cancelled=cancelled)
            text = _clip(f"Trascrizione locale con {transcript.model}\n{transcript.render()}")
            sources = attachment_context.inline_sources(p.relative_to(ctx.root.resolve()).as_posix(), text, 1)
            return Evidence(text + "\n" + file_link(sources[0]), sources)
        if p.suffix.lower() == ".docx":
            return _clip(rag.extract_text(p))
        if p.suffix.lower() in office.OFFICE_EXT:
            return _clip(office.extract_text(p), 24000)
        return _clip(p.read_text("utf-8", errors="replace"))

    try:
        return await asyncio.to_thread(read)
    finally:
        abandoned.set()


async def write_file(ctx: Ctx, path: str, content: str) -> str:
    p = ctx.safe(path, "write")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, "utf-8")
    return f"Scritto {p.name} ({len(content)} caratteri) in {p.parent}"


async def move_file(ctx: Ctx, source: str, destination: str) -> str:
    """Sposta o rinomina un file dentro la cartella di lavoro, senza mai sovrascrivere."""
    def run() -> str:
        src = ctx.safe(source, "write")
        dest = ctx.safe(destination, "write")
        info = src.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Puoi spostare soltanto file regolari, uno alla volta.")
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(f"Esiste già {destination}: scegli un altro nome.")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if ctx.safe(destination, "write") != dest:
            raise PermissionError("Il percorso di destinazione è cambiato.")
        src.rename(dest)
        base = ctx.root.resolve()
        return f"Spostato {src.relative_to(base).as_posix()} → {dest.relative_to(base).as_posix()}."
    return await asyncio.to_thread(run)


def _office_target(ctx: Ctx, path: str, suffixes: tuple[str, ...]) -> Path:
    if not path or Path(path).is_absolute():
        raise ValueError("Indica un percorso relativo alla cartella di lavoro.")
    if Path(path).suffix.lower() not in suffixes:
        raise ValueError(f"Il percorso deve terminare con {' o '.join(suffixes)}.")
    return ctx.safe(path, "write")


async def _save_office(ctx: Ctx, target: Path, build: Callable[[], bytes], label: str) -> Evidence:
    def run() -> Evidence:
        data = build()
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{db.new_id()}.tmp")
        try:
            temp.write_bytes(data)
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)
        relative = target.relative_to(ctx.root.resolve()).as_posix()
        detail = office.summary(target)
        return Evidence(f"{label} salvato in {relative}" + (f" ({detail})." if detail else ".") +
                        " L'utente lo vede nel pannello Anteprima e può aprirlo con Office.", [],
                        [{"kind": "document", "path": relative, "name": target.name}])

    try:
        return await asyncio.to_thread(run)
    except office.OfficeError as e:
        raise ValueError(str(e)) from e


def _brand() -> office.Brand | None:
    return office.brand_from(load_settings().get("office"))


def _image_resolver(ctx: Ctx) -> Callable[[str], Path]:
    return lambda rel: ctx.safe(rel)


async def create_document(ctx: Ctx, path: str, content: str, title: str | None = None,
                          subtitle: str | None = None) -> Evidence:
    target = _office_target(ctx, path, (".docx",))
    return await _save_office(ctx, target, lambda: office.build_docx(
        content, title=title, subtitle=subtitle, resolve_image=_image_resolver(ctx), brand=_brand()), "Documento Word")


async def create_spreadsheet(ctx: Ctx, path: str, sheets: list) -> Evidence:
    target = _office_target(ctx, path, (".xlsx",))
    return await _save_office(ctx, target, lambda: office.build_xlsx(sheets, brand=_brand()), "Foglio Excel")


async def create_presentation(ctx: Ctx, path: str, slides: list, title: str | None = None,
                              theme: str | None = None) -> Evidence:
    target = _office_target(ctx, path, (".pptx",))
    return await _save_office(ctx, target, lambda: office.build_pptx(
        slides, title=title, theme=theme, resolve_image=_image_resolver(ctx), brand=_brand()), "Presentazione PowerPoint")


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(2, 1000):
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"Troppi file con il nome {path.name}.")


async def edit_spreadsheet(ctx: Ctx, path: str, operations: list, destination: str | None = None) -> Evidence:
    source = ctx.safe(path)
    if source.suffix.lower() not in (".xlsx", ".xlsm") or not source.is_file():
        raise ValueError("Indica un file Excel .xlsx o .xlsm esistente nella cartella di lavoro.")
    target = _office_target(ctx, destination, (source.suffix.lower(),)) if destination else ctx.safe(path, "write")
    log: list[str] = []

    def build() -> bytes:
        data, notes = office.edit_xlsx(source, operations, brand=_brand())
        log.extend(notes)
        return data

    evidence = await _save_office(ctx, target, build, "Foglio Excel")
    return replace(evidence, text="Modifiche: " + "; ".join(log) + ".\n" + evidence.text)


async def edit_document(ctx: Ctx, path: str, operations: list, destination: str | None = None,
                        track_changes: bool = False) -> Evidence:
    source = ctx.safe(path)
    if source.suffix.lower() != ".docx" or not source.is_file():
        raise ValueError("Indica un documento Word .docx esistente nella cartella di lavoro.")
    target = _office_target(ctx, destination, (".docx",)) if destination else ctx.safe(path, "write")
    log: list[str] = []

    def build() -> bytes:
        data, notes = office.edit_docx(source, operations, brand=_brand(), track_changes=bool(track_changes),
                                       author=((_brand() or office.Brand()).company or "Lumen"))
        log.extend(notes)
        return data

    evidence = await _save_office(ctx, target, build, "Documento Word")
    return replace(evidence, text="Modifiche: " + "; ".join(log) + ".\n" + evidence.text)


async def edit_presentation(ctx: Ctx, path: str, operations: list, destination: str | None = None) -> Evidence:
    source = ctx.safe(path)
    if source.suffix.lower() != ".pptx" or not source.is_file():
        raise ValueError("Indica una presentazione PowerPoint .pptx esistente nella cartella di lavoro.")
    target = _office_target(ctx, destination, (".pptx",)) if destination else ctx.safe(path, "write")
    log: list[str] = []

    def build() -> bytes:
        data, notes = office.edit_pptx(source, operations, brand=_brand(), resolve_image=_image_resolver(ctx))
        log.extend(notes)
        return data

    evidence = await _save_office(ctx, target, build, "Presentazione PowerPoint")
    return replace(evidence, text="Modifiche: " + "; ".join(log) + ".\n" + evidence.text)


async def document_outline(ctx: Ctx, path: str) -> str:
    source = ctx.safe(path)
    if source.suffix.lower() != ".docx" or not source.is_file():
        raise ValueError("Indica un documento Word .docx esistente nella cartella di lavoro.")
    return await asyncio.to_thread(office.docx_outline, source)


def _compare_text(path: Path) -> list[str]:
    if path.suffix.lower() == ".docx":
        return office.docx_paragraphs(path)
    text = rag.extract_text(path)
    return [" ".join(chunk.split()) for chunk in re.split(r"\n\s*\n", text) if chunk.strip()]


async def compare_documents(ctx: Ctx, original: str, revised: str, destination: str | None = None,
                            only_changes: bool = False) -> Evidence:
    old_path, new_path = ctx.safe(original), ctx.safe(revised)
    for p in (old_path, new_path):
        if not p.is_file():
            raise FileNotFoundError(f"Il file {p.name} non esiste.")
    target = _office_target(ctx, destination or f"confronto-{new_path.stem}.docx", (".docx",))
    summary: list[str] = []

    def build() -> bytes:
        diff = office.compare_paragraphs(_compare_text(old_path), _compare_text(new_path))
        stats = office.compare_stats(diff)
        summary.append(f"{stats['changed']} paragrafi modificati, {stats['added']} aggiunti, {stats['deleted']} eliminati.\n"
                       + office.diff_summary(diff))
        return office.build_redline(diff, old_name=old_path.name, new_name=new_path.name,
                                    only_changes=bool(only_changes), brand=_brand())

    evidence = await _save_office(ctx, target, build, "Confronto con revisioni")
    return replace(evidence, text=evidence.text + "\n" + summary[0])


async def compare_spreadsheets(ctx: Ctx, original: str, revised: str, destination: str | None = None,
                               key: str | None = None, sheet: str | None = None, original_sheet: str | None = None,
                               ignore: list | None = None) -> Evidence:
    old_path, new_path = ctx.safe(original), ctx.safe(revised)
    for p in (old_path, new_path):
        if p.suffix.lower() not in (".xlsx", ".xlsm", ".csv", ".tsv") or not p.is_file():
            raise ValueError(f"{p.name}: indica un file Excel (.xlsx) o CSV esistente nella cartella di lavoro.")
    target = _office_target(ctx, destination or f"confronto-{new_path.stem}.xlsx", (".xlsx",))
    if target in (old_path.resolve(), new_path.resolve()):
        raise ValueError("Scegli una destinazione diversa dai file da confrontare.")
    summary: list[str] = []

    def build() -> bytes:
        result, rows = sheet_compare.compare_files(old_path, new_path, key=key, sheet=sheet, old_sheet=original_sheet,
                                                   ignore=ignore)
        summary.append(sheet_compare.summary_text(result, old_path.name, new_path.name))
        return sheet_compare.build_report(result, rows, old_path.name, new_path.name, brand=_brand())

    evidence = await _save_office(ctx, target, build, "Confronto tra fogli")
    return replace(evidence, text=evidence.text + "\n" + summary[0])


def _template_source(ctx: Ctx, template: str) -> Path:
    source = ctx.safe(template)
    if source.suffix.lower() not in office.TEMPLATE_EXT or not source.is_file():
        raise ValueError("Il modello deve essere un file .docx, .pptx o .xlsx esistente nella cartella di lavoro.")
    return source


async def template_fields(ctx: Ctx, template: str) -> str:
    source = _template_source(ctx, template)
    try:
        fields = await asyncio.to_thread(office.template_fields, source)
    except office.OfficeError as e:
        raise ValueError(str(e)) from e
    if not fields:
        return f"{source.name} non contiene segnaposto {{{{campo}}}}."
    return f"Segnaposto in {source.name}: " + ", ".join(fields)


async def fill_template(ctx: Ctx, template: str, destination: str, values: dict | None = None,
                        rows: list | None = None, data: str | None = None, sheet: str | None = None,
                        file_name: str | None = None) -> Evidence:
    source = _template_source(ctx, template)
    common = values if isinstance(values, dict) else {}
    if values is not None and not isinstance(values, dict):
        raise ValueError("values deve essere un oggetto {campo: valore}.")
    if not rows and not data:
        target = _office_target(ctx, destination, (source.suffix.lower(),))
        if target == source.resolve():
            raise ValueError("Scegli una destinazione diversa dal modello, così il modello resta intatto.")
        missing: list[str] = []

        def build() -> bytes:
            out, _, empty = office.fill_template(source, common)
            missing.extend(empty)
            return out

        evidence = await _save_office(ctx, target, build, "Documento compilato")
        if missing:
            evidence = replace(evidence, text=evidence.text + " Campi senza valore, rimasti come segnaposto: "
                               + ", ".join(missing) + ".")
        return evidence

    def run() -> Evidence:
        records = rows
        if data:
            records = office.read_table(ctx.safe(data), sheet)
        if not isinstance(records, list) or not records or any(not isinstance(r, dict) for r in records):
            raise ValueError("rows deve essere una lista di oggetti {campo: valore} (oppure indica data: file .xlsx o .csv).")
        if len(records) > office.MAX_SERIES:
            raise ValueError(f"Al massimo {office.MAX_SERIES} documenti per volta.")
        folder = ctx.safe(destination or source.stem, "write")
        if folder.suffix.lower() in office.TEMPLATE_EXT:
            raise ValueError("Per la compilazione in serie destination è una cartella.")
        folder.mkdir(parents=True, exist_ok=True)
        pattern = file_name or f"{source.stem} {{{{n}}}}"
        base = ctx.root.resolve()
        created, missing = [], set()
        for index, record in enumerate(records, start=1):
            merged = {**common, **record}
            name = office.fill_name(pattern, merged, index)
            if not name.lower().endswith(source.suffix.lower()):
                name += source.suffix.lower()
            target = _unique(folder / name)
            ctx.safe(target.relative_to(base).as_posix(), "write")
            out, _, empty = office.fill_template(source, merged)
            missing.update(empty)
            target.write_bytes(out)
            created.append(target.relative_to(base).as_posix())
        text = (f"Creati {len(created)} documenti da {source.name} in {folder.relative_to(base).as_posix()}: "
                + ", ".join(Path(p).name for p in created[:20]) + (" …" if len(created) > 20 else "") + ".")
        if missing:
            text += " Campi senza valore in almeno un documento: " + ", ".join(sorted(missing)) + "."
        artifacts = [{"kind": "document", "path": p, "name": Path(p).name} for p in created[:12]]
        return Evidence(text, [], artifacts)

    try:
        return await asyncio.to_thread(run)
    except office.OfficeError as e:
        raise ValueError(str(e)) from e


def _file_slug(text, default: str, limit: int = 60) -> str:
    """Nome di file leggibile da un oggetto o un titolo: niente simboli, spazi singoli, taglio a fine parola."""
    slug = " ".join(re.sub(r"[^\w\- ]+", " ", str(text or ""), flags=re.UNICODE).split())
    if len(slug) > limit:
        slug = slug[:limit].rsplit(" ", 1)[0] if " " in slug[:limit] else slug[:limit]
    return slug.strip(" -") or default


async def create_email_draft(ctx: Ctx, subject: str, body: str, to: str | list | None = None,
                             cc: str | list | None = None, bcc: str | list | None = None,
                             attachments: list | None = None, path: str | None = None) -> Evidence:
    slug = _file_slug(subject, "bozza")
    target = _office_target(ctx, path or f"email/{slug}.eml", (".eml",))
    files = [ctx.safe(str(a)) for a in (attachments or [])]
    if not path:
        target = _unique(target)

    def build() -> bytes:
        return office.build_eml(to=to, subject=subject, body=body, cc=cc, bcc=bcc, attachments=files, brand=_brand())

    evidence = await _save_office(ctx, target, build, "Bozza email")
    return replace(evidence, text=evidence.text.replace(
        "può aprirlo con Office", "può aprirla nella sua app di posta per rivederla e inviarla"))


async def create_calendar_event(ctx: Ctx, events: list | None = None, path: str | None = None, **event) -> Evidence:
    specs = events if events else [event]
    first = specs[0] if specs and isinstance(specs[0], dict) else {}
    slug = _file_slug(first.get("title"), "evento")
    target = _office_target(ctx, path or f"inviti/{slug}.ics", (".ics",))
    if not path:
        target = _unique(target)
    try:
        calendar_invite.build_ics(specs)  # controlla i dati prima di scrivere
    except (calendar_invite.InviteError, TypeError) as e:
        raise ValueError(str(e)) from e
    evidence = await _save_office(ctx, target, lambda: calendar_invite.build_ics(specs), "Invito di calendario")
    return replace(evidence, text=evidence.text.replace(
        "può aprirlo con Office", "può aprirlo in Outlook o nel calendario per salvarlo o inviarlo ai partecipanti"))


async def export_pdf(ctx: Ctx, path: str, destination: str | None = None) -> Evidence:
    source = ctx.safe(path)
    if not source.is_file():
        raise FileNotFoundError("Il file da esportare non esiste.")
    dest_rel = destination or Path(path).with_suffix(".pdf").as_posix()
    target = _office_target(ctx, dest_rel, (".pdf",))

    def run() -> Evidence:
        try:
            office.export_pdf(source, target)
        except office.OfficeError as e:
            raise ValueError(str(e)) from e
        relative = target.relative_to(ctx.root.resolve()).as_posix()
        return Evidence(f"PDF esportato in {relative}.", [], [{"kind": "document", "path": relative, "name": target.name}])

    return await asyncio.to_thread(run)


def _pdf_source(ctx: Ctx, path: str) -> Path:
    source = ctx.safe(path)
    if source.suffix.lower() != ".pdf" or not source.is_file():
        raise ValueError("Indica un file PDF esistente nella cartella di lavoro.")
    return source


async def _save_pdf(ctx: Ctx, target: Path, build: Callable[[], bytes], label: str, log: list[str]) -> Evidence:
    try:
        evidence = await _save_office(ctx, target, build, label)
    except pdf_tools.PdfError as e:
        raise ValueError(str(e)) from e
    text = evidence.text.replace("può aprirlo con Office", "può aprirlo con il lettore PDF")
    return replace(evidence, text=("Modifiche: " + "; ".join(log) + ".\n" if log else "") + text)


async def pdf_form_fields(ctx: Ctx, path: str, password: str | None = None) -> str:
    source = _pdf_source(ctx, path)
    try:
        fields = await asyncio.to_thread(pdf_tools.form_fields, source, password)
    except pdf_tools.PdfError as e:
        raise ValueError(str(e)) from e
    if not fields:
        return f"{source.name} non contiene campi modulo compilabili: per scriverci sopra usa edit_pdf con stamp."
    lines = []
    for field in fields:
        line = f"- «{field['name']}» ({field['type']})"
        if field.get("description"):
            line += f": {field['description']}"
        if field.get("options"):
            line += " · valori: " + ", ".join(field["options"])
        if field.get("value"):
            line += f" · ora: {field['value']}"
        lines.append(line)
    return f"Campi del modulo {source.name}:\n" + "\n".join(lines)


async def edit_pdf(ctx: Ctx, path: str, operations: list, destination: str | None = None,
                   password: str | None = None) -> Evidence:
    source = _pdf_source(ctx, path)
    target = _office_target(ctx, destination, (".pdf",)) if destination else ctx.safe(path, "write")
    log: list[str] = []

    def build() -> bytes:
        data, notes, _ = pdf_tools.edit_pdf(source, operations, resolve=ctx.safe, password=password)
        log.extend(notes)
        return data

    return await _save_pdf(ctx, target, build, "PDF", log)


async def combine_pdfs(ctx: Ctx, sources: list, destination: str) -> Evidence:
    if not isinstance(sources, list) or len(sources) < 2:
        raise ValueError("sources deve elencare almeno due PDF.")
    items: list[tuple[Path, object]] = []
    for item in sources:
        if isinstance(item, dict):
            items.append((_pdf_source(ctx, str(item.get("path", ""))), item.get("pages")))
        else:
            items.append((_pdf_source(ctx, str(item)), None))
    target = _office_target(ctx, destination, (".pdf",))
    if any(target == p.resolve() for p, _ in items):
        raise ValueError("Scegli una destinazione diversa dai file da unire.")
    log = [f"uniti {len(items)} file: " + ", ".join(p.name for p, _ in items)]
    return await _save_pdf(ctx, target, lambda: pdf_tools.merge_pdfs(items)[0], "PDF unito", log)


async def split_pdf(ctx: Ctx, path: str, destination: str | None = None, ranges: list | None = None,
                    every: int | None = None, password: str | None = None) -> Evidence:
    source = _pdf_source(ctx, path)
    folder = ctx.safe(destination or source.stem, "write")
    if folder.suffix.lower() == ".pdf":
        raise ValueError("destination è una cartella.")
    base = ctx.root.resolve()

    def run() -> Evidence:
        parts = pdf_tools.split_pdf(source, ranges=ranges, every=every, password=password)
        folder.mkdir(parents=True, exist_ok=True)
        created = []
        for label, data, _ in parts:
            name = re.sub(r"[^\w\- ]+", "_", f"{source.stem} - {label}", flags=re.UNICODE).strip() + ".pdf"
            target = _unique(folder / name)
            ctx.safe(target.relative_to(base).as_posix(), "write")
            target.write_bytes(data)
            created.append(target.relative_to(base).as_posix())
        text = (f"Diviso {source.name} in {len(created)} file in {folder.relative_to(base).as_posix()}: "
                + ", ".join(Path(p).name for p in created[:20]) + (" …" if len(created) > 20 else "") + ".")
        return Evidence(text, [], [{"kind": "document", "path": p, "name": Path(p).name} for p in created[:12]])

    try:
        return await asyncio.to_thread(run)
    except pdf_tools.PdfError as e:
        raise ValueError(str(e)) from e


async def generate_image(ctx: Ctx, prompt: str, destination: str | None = None, width: int = 256,
                         height: int = 256, steps: int = image_generation.DEFAULT_STEPS,
                         seed: int | None = None) -> Evidence:
    name = destination or f"immagini/immagine-{db.new_id()}.png"
    if Path(name).suffix.lower() != ".png":
        raise ValueError("Indica un percorso relativo con estensione .png.")
    if Path(name).is_absolute():
        raise ValueError("Usa un percorso relativo alla cartella di lavoro.")
    target = ctx.safe(name, "write")
    if target.exists():
        raise FileExistsError("Esiste già un file a quel percorso.")
    request = image_generation.ImageRequest(prompt=prompt, width=width, height=height, steps=steps, seed=seed)
    abandoned = Event()

    def cancelled() -> bool:
        return abandoned.is_set() or bool(ctx.cancelled and ctx.cancelled())

    def recheck() -> Path:
        if cancelled():
            raise InterruptedError("Generazione interrotta.")
        if ctx.safe(name, "write") != target:
            raise PermissionError("Il percorso di destinazione è cambiato.")
        return target

    def run() -> Evidence:
        result = image_generation.generate(request, cancelled=cancelled)
        workspace.publish_new_file(recheck(), result.data, check=recheck)
        relative = target.relative_to(ctx.root.resolve()).as_posix()
        return Evidence(f"Immagine generata con {result.model} in {relative}. "
                        f"Dimensioni {result.width}×{result.height}. Seed {result.seed}.", [],
                        [{"kind": "image", "path": relative, "name": target.name}])

    try:
        return await asyncio.to_thread(run)
    finally:
        abandoned.set()


@dataclass(frozen=True)
class Deletion:
    path: Path
    identity: tuple[int, ...]


def plan_delete(ctx: Ctx, path: str) -> Deletion:
    rel = folder_access.relative_path(path)
    target = (ctx.safe(path, "write") if ctx.folder_policy
              else folder_access.direct_target(ctx.root.resolve(), rel))
    st = target.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("Puoi richiedere la cancellazione di un singolo file regolare.")
    return Deletion(target, (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns))


async def delete_file(ctx: Ctx, path: str, *, approved: Deletion | None = None) -> str:
    if approved is None:
        raise PermissionError("Serve l'approvazione per questa cancellazione.")
    if plan_delete(ctx, path) != approved:
        raise PermissionError("Il file è cambiato mentre era in attesa di conferma. Richiedi una nuova approvazione.")
    approved.path.unlink()
    return f"File eliminato: {path}."


async def run_python(ctx: Ctx, code: str) -> str:
    def run():
        return subprocess.run([sys.executable, "-I", "-c", code], cwd=str(ctx.root), capture_output=True, text=True,
                              timeout=90, creationflags=CREATE_NO_WINDOW)
    try:
        r = await asyncio.to_thread(run)
    except subprocess.TimeoutExpired:
        return "Timeout (90 s)."
    out = (r.stdout or "") + (("\n[stderr]\n" + r.stderr) if r.stderr else "")
    return _clip(out.strip() or f"(nessun output, codice {r.returncode})", 8000)


PLAN_STATUSES = ("pending", "in_progress", "completed")


def normalize_plan(items: Any) -> list[dict]:
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, str):
            it = {"content": it}
        if not isinstance(it, dict):
            continue
        text = str(it.get("content") or it.get("step") or it.get("text") or it.get("title") or "").strip()
        if not text:
            continue
        st = str(it.get("status") or ("completed" if it.get("completed") else "pending")).lower()
        st = {"done": "completed", "complete": "completed", "in-progress": "in_progress", "inprogress": "in_progress", "active": "in_progress",
              "todo": "pending"}.get(st, st)
        out.append({"content": text[:200], "status": st if st in PLAN_STATUSES else "pending"})
    return out[:30]


def save_plan(chat_id: str, items: list[dict]) -> None:
    c = db.row("SELECT meta FROM chats WHERE id=?", (chat_id,))
    meta = db.jloads((c or {}).get("meta"), {})
    meta["plan"] = items
    db.execute("UPDATE chats SET meta=? WHERE id=?", (json.dumps(meta), chat_id))


async def update_plan(ctx: Ctx, items: list) -> str:
    plan = normalize_plan(items)
    save_plan(ctx.chat_id, plan)
    done = sum(1 for i in plan if i["status"] == "completed")
    return f"Piano aggiornato ({done}/{len(plan)} completati)."


def _snap(s: dict) -> str:
    # Prima il testo visibile (serve per rispondere), poi gli elementi cliccabili.
    text = (s.get("text") or "")[:5000]
    elements = str(s.get("elements") or "")[:4500]
    notes = ""
    challenge = s.get("challenge") if isinstance(s.get("challenge"), dict) else {}
    if challenge.get("state") in ("interstitial", "blocking"):
        notes += ("\nATTENZIONE: la pagina mostra una verifica anti-bot. Non provare a superarla: chiedi all'utente "
                  "di completarla nel pannello del browser e aspetta la sua risposta, oppure usa un'altra fonte "
                  "(web_search, fetch_url).\n")
    if s.get("blocked"):
        notes += f"\nNavigazione bloccata: {s['blocked']}\n"
    if s.get("note"):
        notes += f"\n{s['note']}\n"
    return (f"Pagina: {s.get('title')}\nURL: {s.get('url')}\n{notes}\nTesto visibile:\n{text}\n\n"
            f"Elementi interattivi (usa il numero con browser_click / browser_type):\n{elements}")


def _engine(ctx: Ctx):
    """Il motore che ha fissato il bersaglio esegue l'azione (nativo o Playwright)."""
    t = ctx.browser_target
    if t:
        from .browser import legacy_browser
        from .native_engine import native
        return native if t.get("engine") == "native" else legacy_browser
    return browser


async def browser_open(ctx: Ctx, url: str) -> str:
    return _snap(await _engine(ctx).open(url))


async def browser_snapshot(ctx: Ctx) -> str:
    return _snap(await _engine(ctx).snapshot())


async def browser_click(ctx: Ctx, ref: int) -> str:
    return _snap(await _engine(ctx).click(int(ref), target=ctx.browser_target))


async def browser_type(ctx: Ctx, ref: int, text: str, submit: bool = False) -> str:
    return _snap(await _engine(ctx).type(int(ref), text, submit, target=ctx.browser_target))


async def browser_scroll(ctx: Ctx, direction: str = "down") -> str:
    return _snap(await _engine(ctx).scroll(direction, target=ctx.browser_target))


@dataclass
class ToolImage:
    """Risultato con immagine (screenshot del browser): il testo va al modello, l'immagine solo se ha la visione."""
    text: str
    image: str


async def browser_screenshot(ctx: Ctx) -> ToolImage:
    snap = await _engine(ctx).screenshot()
    w, h = snap.get("size") or (1280, 800)
    return ToolImage(f"Screenshot della pagina ({w}×{h}, coordinate per browser_click_xy).\n\n{_snap(snap)}",
                     snap["image"])


async def browser_back(ctx: Ctx) -> str:
    return _snap(await _engine(ctx).back(target=ctx.browser_target))


async def browser_press_key(ctx: Ctx, key: str) -> str:
    return _snap(await _engine(ctx).press_key(str(key), target=ctx.browser_target))


async def browser_select(ctx: Ctx, ref: int, value: str) -> str:
    return _snap(await _engine(ctx).select(int(ref), str(value), target=ctx.browser_target))


async def browser_wait(ctx: Ctx, seconds: float = 2) -> str:
    return _snap(await _engine(ctx).wait(seconds))


async def browser_click_xy(ctx: Ctx, x: float, y: float) -> str:
    return _snap(await _engine(ctx).click_xy(x, y, target=ctx.browser_target))


async def browser_run_script(ctx: Ctx, code: str) -> str:
    return _clip(await _engine(ctx).run_script(str(code), target=ctx.browser_target), 8000)


async def browser_history(ctx: Ctx, query: str = "", limit: int = 20) -> str:
    from .browser import history
    rows = await asyncio.to_thread(history, query, limit)
    if not rows:
        return "Nessuna pagina nella cronologia del browser."
    import time as _t
    return "\n".join(f"{_t.strftime('%Y-%m-%d %H:%M', _t.localtime(r['ts']))}  {r['title'] or '(senza titolo)'}\n  {r['url']}"
                     for r in rows)


PLAN_ITEM = obj({"content": S, "status": {"type": "string", "enum": list(PLAN_STATUSES)}}, ["content", "status"])

TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("ask_user", "plan", "read",
         "Chiedi all'utente da una a tre informazioni decisive prima di proseguire. Fornisci opzioni brevi e distinte "
         "quando aiutano; l'utente può scrivere una risposta libera o saltare la richiesta. Usa le sue risposte "
         "per proseguire il turno. Non chiedere credenziali, segreti o autorizzazioni per eseguire altri strumenti.",
         clarifications.SCHEMA, None, "Domanda all’utente"),
    Tool("update_plan", "plan", "read",
         "Per compiti con più passaggi: scrivi o aggiorna la lista dei passi (stato pending, in_progress, completed). "
         "Mostrala all'inizio, poi aggiornala man mano; un solo passo in_progress alla volta. Non usarla per domande semplici.",
         obj({"items": {"type": "array", "items": PLAN_ITEM}}, ["items"]), update_plan, "Piano"),
    Tool("web_search", "web", "read", "Cerca sul web. I risultati contengono estratti e collegamenti. "
         "Period: d = ultimo giorno, w = ultima settimana, m = ultimo mese, y = ultimo anno.",
         obj({"query": S, "max_results": I, "period": {"type": "string", "enum": ["d", "w", "m", "y"]}}, ["query"]),
         web_search, "Ricerca web"),
    Tool("fetch_url", "web", "read", "Legge una pagina HTML, un testo o un PDF online. Restituisce la fonte effettivamente aperta.",
         obj({"url": S}, ["url"]), fetch_url, "Lettura pagina"),
    Tool("knowledge_search", "knowledge", "read",
         "Cerca nei documenti caricati dall'utente. Riporta i collegamenti di citazione esatti degli estratti che usi.",
         obj({"query": S}, ["query"]), knowledge_search, "Ricerca documenti"),
    Tool("memory_read", "memory", "read",
         "Legge un file della memoria dell'utente (percorso .md dall'indice) oppure, con una cartella o un percorso "
         "vuoto, ne elenca i file con le descrizioni.",
         obj({"path": S}), memory_read, "Leggi memoria"),
    Tool("memory_guide", "memory", "read",
         "Regole della memoria (skill «memoria»): cosa salvare, in quale file e come scriverlo. "
         "Chiamalo prima di modificare la memoria.",
         obj({}), memory_guide, "Regole della memoria"),
    Tool("memory_search", "memory", "read", "Cerca nella memoria dell'utente; restituisce gli estratti con il percorso del file.",
         obj({"query": S}, ["query"]), memory_search, "Cerca in memoria"),
    Tool("memory_write", "memory", "write",
         "Crea o riscrive per intero un file della memoria (.md): un file per argomento, con description di una riga. "
         "Usalo solo quando l'utente chiede esplicitamente di ricordare o modificare qualcosa.",
         obj({"path": S, "content": S, "description": S, "name": S}, ["path", "content"]),
         memory_write, "Scrivi in memoria"),
    Tool("memory_append", "memory", "write",
         "Aggiunge testo in fondo a un file della memoria, o subito dopo il testo `after`. "
         "Solo su richiesta esplicita dell'utente.",
         obj({"path": S, "text": S, "after": S}, ["path", "text"]), memory_append, "Aggiungi alla memoria"),
    Tool("memory_replace", "memory", "write",
         "Sostituisce in un file della memoria il testo `old` (deve comparire una sola volta) con `new`; new vuoto lo cancella. "
         "Solo su richiesta esplicita dell'utente.",
         obj({"path": S, "old": S, "new": S}, ["path", "old"]), memory_replace, "Modifica memoria"),
    Tool("memory_delete", "memory", "delete",
         "Elimina un file della memoria (resta nella cronologia). Solo su richiesta esplicita dell'utente.",
         obj({"path": S}, ["path"]), memory_delete, "Elimina dalla memoria"),
    Tool("private_read", "memory", "read",
         "Legge il file privato della memoria (credenziali e dati riservati dell'utente). Solo per i modelli locali; "
         "usalo quando la richiesta ne ha bisogno.",
         obj({}), private_read, "Leggi file privato"),
    Tool("private_append", "memory", "write",
         "Aggiunge testo al file privato della memoria, in fondo o dopo il testo `after`. Solo su richiesta esplicita; "
         "l'utente approva ogni modifica. Mai carte di pagamento, CVV o PIN.",
         obj({"text": S, "after": S}, ["text"]), private_append, "Aggiungi al file privato"),
    Tool("private_replace", "memory", "write",
         "Sostituisce nel file privato il testo `old` (una sola occorrenza) con `new`; new vuoto lo cancella. "
         "Solo su richiesta esplicita; l'utente approva ogni modifica.",
         obj({"old": S, "new": S}, ["old"]), private_replace, "Modifica file privato"),
    Tool("load_skill", "skills", "read", "Carica le istruzioni complete di una skill.",
         obj({"name": S}, ["name"]), load_skill, "Carica skill"),
    Tool("read_skill_file", "skills", "read", "Legge una risorsa testuale della skill usando il suo percorso relativo.",
         obj({"name": S, "path": S}, ["name", "path"]), read_skill_file, "Leggi risorsa skill"),
    Tool("copy_skill_file", "skills", "write", "Copia una risorsa della skill nella cartella di lavoro, creando un nuovo file.",
         obj({"name": S, "path": S, "destination": S}, ["name", "path", "destination"]),
         copy_skill_file, "Copia risorsa skill"),
    Tool("list_files", "files", "read", "Elenca i file nella cartella di lavoro del progetto.",
         obj({"path": S}), list_files, "Elenco file"),
    Tool("read_file", "files", "read",
         "Legge testo, PDF, Word, Excel (celle e formule) e PowerPoint (testo e note) nella cartella di lavoro. Applica OCR ai PDF scansionati e trascrive i file audio in locale. "
         "Per leggere una singola pagina di un PDF usa page, contando da 1.",
         obj({"path": S, "page": I}, ["path"]), read_file, "Lettura file"),
    Tool("write_file", "files", "write", "Crea o sovrascrive un file nella cartella di lavoro.",
         obj({"path": S, "content": S}, ["path", "content"]), write_file, "Scrittura file"),
    Tool("move_file", "files", "write",
         "Sposta o rinomina un file nella cartella di lavoro; crea le sottocartelle che mancano e non sovrascrive mai. "
         "Per riordinare molti file mostra prima il piano all'utente, poi chiama lo strumento una volta per file.",
         obj({"source": S, "destination": S}, ["source", "destination"]), move_file, "Sposta file"),
    Tool("create_document", "files", "write",
         "Crea un documento Word (.docx) curato a partire da Markdown: titoli #, paragrafi, **grassetto**, *corsivo*, "
         "elenchi puntati e numerati (anche annidati), tabelle con |, citazioni >, separatori --- e immagini "
         "![didascalia](percorso.png) della cartella di lavoro. <!-- pagebreak --> va a pagina nuova. "
         "Un blocco ```chart con JSON {type: column|bar|line|area|pie|doughnut, title, categories, series: [{name, values}] "
         "oppure values, number_format?} inserisce un grafico vero di Word, modificabile. "
         "Usalo per relazioni, lettere, verbali, offerte e report. Sovrascrive un file esistente con lo stesso nome.",
         obj({"path": S, "content": S, "title": S, "subtitle": S}, ["path", "content"]),
         create_document, "Crea documento Word"),
    Tool("create_spreadsheet", "files", "write",
         "Crea un foglio Excel (.xlsx) formattato. sheets è una lista di fogli: {name, title?, columns: [intestazioni], "
         "rows: [[valori]], totals?: true per la riga Totale con SOMMA, number_formats?: {colonna: formato Excel}, "
         "column_widths?, chart?: {type: column|bar|line|pie, title, categories: colonna, values: [colonne]}}. "
         "Le stringhe che iniziano con = sono formule (in inglese, es. =SUM(B2:B9)); numeri, date ISO, percentuali "
         "e importi in euro scritti come testo diventano valori veri. Usa i numeri, non il testo, quando puoi.",
         obj({"path": S, "sheets": {"type": "array", "items": {"type": "object"}}}, ["path", "sheets"]),
         create_spreadsheet, "Crea foglio Excel"),
    Tool("create_presentation", "files", "write",
         "Crea una presentazione PowerPoint (.pptx) 16:9 con un tema coerente (chiaro, scuro, aziendale, caldo, verde). "
         "slides è una lista: {layout, title, ...}. Layout: title {subtitle}, section, content {bullets: [testo; due spazi "
         "iniziali = sottopunto]}, two_columns {left/right: {title, bullets}}, table {table: {columns, rows}, caption}, "
         "image {image: percorso, bullets?, caption?}, chart {chart: {type: column|bar|line|pie|doughnut|area|stacked, "
         "categories: [etichette], series: [{name, values: [numeri]}] oppure values: [numeri], number_format?: '#,##0 \"€\"' o '0%'}, "
         "bullets?, caption?} (grafico vero di PowerPoint, modificabile; usa numeri reali), "
         "quote {quote, author}, stats {stats: [{value, label, detail?}] max 4}, closing {subtitle}. Ogni diapositiva può avere notes per il relatore. Massimo 6 punti brevi per diapositiva.",
         obj({"path": S, "title": S, "theme": {"type": "string", "enum": list(office.THEMES)},
              "slides": {"type": "array", "items": {"type": "object"}}}, ["path", "slides"]),
         create_presentation, "Crea presentazione"),
    Tool("edit_spreadsheet", "files", "write",
         "Modifica un foglio Excel esistente conservando stili, formule e grafici. operations è una lista di modifiche: "
         "{op: set, sheet?, cell: B4, value} oppure {op: set, cells: {B4: 10, C5: '=B4*2'}}; "
         "{op: append_rows, sheet?, rows: [[valori]] o [{intestazione: valore}]} (le righe vanno sopra la riga Totale, "
         "che si allarga; {row} in una formula diventa il numero di riga); "
         "{op: update_rows, match: {colonna: valore}, set: {colonna: nuovo valore}}; "
         "{op: delete_rows, match: {...}} oppure {op: delete_rows, row, count}; {op: insert_rows, row, count}; "
         "{op: add_sheet, name, columns, rows, ...come create_spreadsheet}; {op: rename_sheet, sheet, name}; "
         "{op: format, range: C2:C20, number_format?, bold?, fill?: '#FFF2CC', color?}; {op: column_width, widths: {B: 18}}; "
         "{op: pivot, sheet?, group_by: colonna, values?: [colonne o {column, function}], function?: somma|conteggio|media|max|min, "
         "percent?: true, sort?: valore|nome|dati, top?: N, chart?: bar|column|pie, name?, title?} crea un foglio di riepilogo "
         "(tabella pivot) con formule SOMMA.PIÙ.SE/CONTA.PIÙ.SE che restano collegate ai dati; se il foglio name esiste viene sostituito; "
         "{op: highlight, sheet?, column (o range), when: >|<|>=|<=|=|<>|between|contains|not_contains|empty|not_empty|"
         "past (date scadute)|due_within (value = giorni)|today|duplicates|top|bottom|above_average|below_average|scale|bars|formula, "
         "value?, where?: {altra colonna: valore, '<>valore', '>100' o [valori]}, style?: rosso|giallo|verde|arancione|blu|grigio, "
         "whole_row?: true, bold?} aggiunge una formattazione condizionale che si aggiorna da sola (per evidenziare scadenze, "
         "importi, duplicati; non colorare a mano con format); il risultato elenca le righe evidenziate oggi; "
         "{op: clear_highlights, sheet?, column?} toglie le regole che toccano la colonna (o tutte) per rifarle; "
         "{op: dropdown, column, options: [scelte]} aggiunge un elenco a discesa, oppure {op: dropdown, column, type: number|date, min?, max?}. "
         "Leggi prima il file con read_file. Con destination salva una copia e lascia intatto l'originale.",
         obj({"path": S, "operations": {"type": "array", "items": {"type": "object"}}, "destination": S},
             ["path", "operations"]), edit_spreadsheet, "Modifica foglio Excel"),
    Tool("document_outline", "files", "read",
         "Mostra i titoli di sezione di un documento Word con il numero di paragrafi, prima di modificarlo.",
         obj({"path": S}, ["path"]), document_outline, "Struttura documento"),
    Tool("edit_document", "files", "write",
         "Modifica un documento Word esistente conservando stili, intestazioni e impaginazione. operations è una lista: "
         "{op: replace, find, replace, all?: true, match_case?}; "
         "{op: insert, after: testo di un paragrafo, content: Markdown} oppure {op: insert, section: titolo, content} "
         "per aggiungere in fondo a quella sezione; {op: replace_section, section: titolo, content} per riscriverla; "
         "{op: append, content}; {op: delete, contains: testo}. content accetta titoli, paragrafi, elenchi, tabelle Markdown "
         "e blocchi ```chart (grafici). "
         "{op: comment, on: frase del documento, text: commento} aggiunge un commento a margine come in Word "
         "(per osservazioni, domande o motivazioni di una revisione); read_file mostra anche i commenti esistenti. "
         "Con destination salva una copia e lascia intatto l'originale. track_changes: true registra ogni modifica come "
         "revisione di Word (testo tolto barrato, testo nuovo sottolineato) che l'utente accetta o rifiuta in Word: usalo "
         "per contratti, documenti da far approvare o quando l'utente chiede revisioni o «modifiche tracciate».",
         obj({"path": S, "operations": {"type": "array", "items": {"type": "object"}}, "destination": S,
              "track_changes": {"type": "boolean"}}, ["path", "operations"]), edit_document, "Modifica documento Word"),
    Tool("edit_presentation", "files", "write",
         "Modifica una presentazione PowerPoint esistente mantenendo il suo modello. Diapositive numerate da 1. operations: "
         "{op: replace, find, replace, slide?}; {op: add_slide, title, bullets: [testo; due spazi = sottopunto], notes?, position?} "
         "(nelle presentazioni create da Lumen add_slide accetta anche gli altri layout di create_presentation, con lo stesso tema); "
         "{op: set_text, slide, title?, bullets?}; {op: notes, slide, notes}; {op: delete_slide, slide}; {op: move_slide, slide, to}. "
         "Leggi prima la presentazione con read_file. Con destination salva una copia.",
         obj({"path": S, "operations": {"type": "array", "items": {"type": "object"}}, "destination": S},
             ["path", "operations"]), edit_presentation, "Modifica presentazione"),
    Tool("compare_documents", "files", "write",
         "Confronta due versioni di un documento (Word, PDF o testo) e crea un Word con le revisioni evidenziate: "
         "aggiunte sottolineate in blu, eliminazioni barrate in rosso. Restituisce anche l'elenco delle modifiche. "
         "only_changes: true mostra solo i paragrafi cambiati.",
         obj({"original": S, "revised": S, "destination": S, "only_changes": {"type": "boolean"}}, ["original", "revised"]),
         compare_documents, "Confronta documenti"),
    Tool("compare_spreadsheets", "files", "write",
         "Confronta due versioni di un foglio Excel o CSV (listini, elenchi clienti, budget, inventari): righe aggiunte, "
         "eliminate e celle cambiate con la differenza numerica. Crea un Excel con riepilogo, elenco delle modifiche "
         "e la nuova versione con le celle cambiate evidenziate (il commento mostra il valore precedente). "
         "Le righe si abbinano per key (colonna con valori unici, come Codice); senza key la sceglie da sé, "
         "altrimenti confronta per posizione. sheet sceglie il foglio (original_sheet se nel primo file ha un altro nome); "
         "ignore elenca colonne da non confrontare.",
         obj({"original": S, "revised": S, "destination": S, "key": S, "sheet": S, "original_sheet": S,
              "ignore": {"type": "array", "items": S}}, ["original", "revised"]),
         compare_spreadsheets, "Confronta fogli Excel"),
    Tool("template_fields", "files", "read",
         "Elenca i segnaposto {{campo}} presenti in un modello Word, PowerPoint o Excel.",
         obj({"template": S}, ["template"]), template_fields, "Campi del modello"),
    Tool("fill_template", "files", "write",
         "Compila un modello Word, PowerPoint o Excel sostituendo i segnaposto {{campo}} e mantenendo l'impaginazione. "
         "Un documento: values {campo: valore} e destination con la stessa estensione del modello. "
         "In serie (stampa unione): rows [{campo: valore}] oppure data (file .xlsx o .csv con le intestazioni, sheet facoltativo), "
         "destination è una cartella e file_name un nome come «Lettera {{Cliente}}.docx» ({{n}} è il numero progressivo). "
         "values si aggiunge a ogni riga. Il modello non viene mai modificato.",
         obj({"template": S, "destination": S, "values": {"type": "object"}, "rows": {"type": "array", "items": {"type": "object"}},
              "data": S, "sheet": S, "file_name": S}, ["template", "destination"]), fill_template, "Compila modello"),
    Tool("create_email_draft", "files", "write",
         "Prepara una bozza email (.eml) che l'utente apre in Outlook o nella sua app di posta, rivede e invia: Lumen non invia nulla. "
         "body è in Markdown semplice (paragrafi, **grassetto**, elenchi, tabelle). to, cc e bcc sono indirizzi separati da virgola "
         "o liste (to può restare vuoto). attachments sono percorsi della cartella di lavoro. Senza path la bozza va in email/. "
         "Per correggere una bozza già creata richiama lo strumento con lo stesso path: la sostituisce.",
         obj({"subject": S, "body": S, "to": S, "cc": S, "bcc": S, "attachments": {"type": "array", "items": S}, "path": S},
             ["subject", "body"]), create_email_draft, "Bozza email"),
    Tool("create_calendar_event", "files", "write",
         "Prepara un invito di calendario (.ics) che l'utente apre in Outlook o nel calendario, rivede, salva o invia: "
         "Lumen non invia nulla. Orari in ora italiana: start «2026-12-15 10:30», end oppure duration_minutes "
         "(predefinito 60); solo la data per un evento di tutto il giorno (days per più giorni). Facoltativi: location, "
         "description, url (link della videochiamata), attendees (indirizzi email), organizer, reminder_minutes "
         "(predefinito 15), show_as (libero/occupato). Riunioni ricorrenti: repeat (giornaliera, settimanale, mensile, "
         "annuale) con count (numero di incontri) o until; non basta scriverlo nella descrizione, altrimenti il calendario "
         "crea un solo incontro. Per più eventi nello stesso file usa events: [{title, start, …}]. Senza path l'invito va "
         "in inviti/; per correggerlo richiama lo strumento con lo stesso path.",
         obj({"title": S, "start": S, "end": S, "duration_minutes": I, "all_day": {"type": "boolean"}, "days": I,
              "location": S, "description": S, "url": S, "attendees": {"type": "array", "items": S}, "organizer": S,
              "reminder_minutes": I, "repeat": S, "count": I, "until": S, "show_as": S,
              "events": {"type": "array", "items": {"type": "object"}}, "path": S}, []),
         create_calendar_event, "Invito di calendario"),
    Tool("export_pdf", "files", "write",
         "Esporta in PDF un documento Word, Excel o PowerPoint della cartella di lavoro usando Office installato sul PC. "
         "Senza destination il PDF ha lo stesso nome accanto all'originale.",
         obj({"path": S, "destination": S}, ["path"]), export_pdf, "Esporta in PDF"),
    Tool("pdf_form_fields", "files", "read",
         "Elenca i campi compilabili di un modulo PDF (nome, tipo, valori ammessi, valore attuale).",
         obj({"path": S, "password": S}, ["path"]), pdf_form_fields, "Campi del modulo PDF"),
    Tool("edit_pdf", "files", "write",
         "Modifica un PDF senza programmi esterni. Pagine numerate da 1, intervalli come «1-3, 5, 8-fine». operations: "
         "{op: fill, fields: {nome campo: valore; caselle true/false}, flatten?: true per renderlo non modificabile} "
         "(nomi da pdf_form_fields); {op: append, path, pages?} o {op: insert, path, position, pages?} per aggiungere pagine "
         "di un altro PDF; {op: delete, pages}; {op: keep, pages} per estrarre o riordinare; {op: rotate, pages?, degrees}; "
         "{op: page_numbers, format?: «{n} / {totale}», position?: «in basso al centro», start?}; "
         "{op: watermark, text} (diagonale, trasparente); {op: stamp, text, position?: «in alto a destra», pages?, color?}; "
         "{op: metadata, title?, author?, subject?}; {op: password, password} (ultima operazione). "
         "password apre un PDF protetto. Con destination salva una copia e lascia intatto l'originale.",
         obj({"path": S, "operations": {"type": "array", "items": {"type": "object"}}, "destination": S, "password": S},
             ["path", "operations"]), edit_pdf, "Modifica PDF"),
    Tool("combine_pdfs", "files", "write",
         "Unisce più PDF in uno, nell'ordine indicato. sources: percorsi oppure {path, pages: «1-3»} per prendere solo "
         "alcune pagine. Per unire documenti Word, Excel o PowerPoint esportali prima con export_pdf.",
         obj({"sources": {"type": "array", "items": {}}, "destination": S}, ["sources", "destination"]),
         combine_pdfs, "Unisci PDF"),
    Tool("split_pdf", "files", "write",
         "Divide un PDF in più file dentro la cartella destination (predefinita: il nome del PDF). "
         "ranges [«1-3», «4-fine»] crea un file per intervallo; altrimenti every: N pagine per file (1 = una per pagina).",
         obj({"path": S, "destination": S, "ranges": {"type": "array", "items": S}, "every": I, "password": S}, ["path"]),
         split_pdf, "Dividi PDF"),
    Tool("generate_image", "images", "write",
         "Genera un PNG in locale dal prompt, senza sovrascrivere file. Specifica destination per scegliere un percorso relativo "
         "nella cartella di lavoro. La dimensione predefinita è 256×256. Width e height vanno da 256 a 1024, in multipli di 64. "
         "Steps va da 4 a 50.",
         obj({"prompt": S, "destination": S, "width": I, "height": I, "steps": I, "seed": I}, ["prompt"]),
         generate_image, "Generazione immagine"),
    Tool("delete_file", "files", "delete", "Elimina un singolo file nella cartella di lavoro, dopo conferma dell'utente.",
         obj({"path": S}, ["path"]), delete_file, "Eliminazione file"),
    Tool("run_python", "files", "exec",
         "Esegue codice Python nella cartella di lavoro e restituisce l'output. Utile per calcoli e analisi dati.",
         obj({"code": S}, ["code"]), run_python, "Esecuzione Python"),
    Tool("browser_open", "browser", "read",
         "Apre un URL nel browser integrato e restituisce testo ed elementi numerati.",
         obj({"url": S}, ["url"]), browser_open, "Apri pagina"),
    Tool("browser_snapshot", "browser", "read", "Rilegge la pagina corrente del browser.",
         obj({}), browser_snapshot, "Leggi pagina"),
    Tool("browser_click", "browser", "write", "Clicca l'elemento con il numero [ref] indicato nello snapshot.",
         obj({"ref": I}, ["ref"]), browser_click, "Clic"),
    Tool("browser_type", "browser", "write",
         "Scrive testo nel campo [ref]; submit=true preme Invio. Mai password o dati di pagamento.",
         obj({"ref": I, "text": S, "submit": B}, ["ref", "text"]), browser_type, "Digitazione"),
    Tool("browser_scroll", "browser", "read", "Scorre la pagina (direction: down/up).",
         obj({"direction": S}), browser_scroll, "Scorri"),
    Tool("browser_screenshot", "browser", "read",
         "Cattura la pagina come immagine (1280×800) insieme al testo. Usala quando l'aspetto conta: grafici, "
         "mappe, canvas, layout, o quando lo snapshot non basta.",
         obj({}), browser_screenshot, "Screenshot"),
    Tool("browser_back", "browser", "read", "Torna alla pagina precedente.", obj({}), browser_back, "Indietro"),
    Tool("browser_press_key", "browser", "write",
         "Preme un tasto nella pagina (es. Enter, Escape, Tab, ArrowDown, PageDown).",
         obj({"key": S}, ["key"]), browser_press_key, "Tasto"),
    Tool("browser_select", "browser", "write", "Sceglie un'opzione (per testo o valore) nel menu a tendina [ref].",
         obj({"ref": I, "value": S}, ["ref", "value"]), browser_select, "Selezione"),
    Tool("browser_wait", "browser", "read", "Aspetta fino a 10 secondi che la pagina finisca di caricare.",
         obj({"seconds": {"type": "number"}}), browser_wait, "Attesa"),
    Tool("browser_click_xy", "browser", "write",
         "Clicca un punto (x, y) della pagina, per aree senza un controllo numerato (canvas, mappe). "
         "Coordinate dello screenshot 1280×800.",
         obj({"x": {"type": "number"}, "y": {"type": "number"}}, ["x", "y"]), browser_click_xy, "Clic su un punto"),
    Tool("browser_run_script", "browser", "exec",
         "Esegue JavaScript nella pagina e restituisce il valore di ritorno (usa return). Ogni script va approvato "
         "dall'utente: usalo solo quando gli altri strumenti non bastano.",
         obj({"code": S}, ["code"]), browser_run_script, "Script nella pagina"),
    Tool("browser_history", "browser", "read", "Cerca nella cronologia del browser integrato (titolo o indirizzo).",
         obj({"query": S, "limit": I}), browser_history, "Cronologia browser"),
]}


# ---------------------------------------------------------------- autorizzazioni
PERMISSION_MODES = ("ask", "smart", "auto", "full")
PLANNING_TOOLS = frozenset({
    "list_files", "read_file", "web_search", "fetch_url", "knowledge_search", "memory_read", "memory_search", "memory_guide", "private_read",
    "load_skill", "read_skill_file", "update_plan", "ask_user",
})


def risk_of(name: str) -> str:
    return TOOLS[name].risk if name in TOOLS else ("exec" if name.startswith("mcp__") else "write")


def decision(name: str, mode: str | None = None) -> str:
    """allow | ask | deny | smart. `mode` (dalla chat) prevale sulla modalità predefinita delle impostazioni.
    smart = decide guard.decide (regole fisse, poi il modello locale come giudice, poi l'utente)."""
    perms = load_settings()["permissions"]
    override = perms.get("tools", {}).get(name)
    if single_approval(name):
        return "deny" if override == "deny" else "ask"
    if override in ("allow", "ask", "deny"):
        return override
    mode = mode if mode in PERMISSION_MODES else perms.get("mode", "ask")
    risk = TOOLS[name].risk if name in TOOLS else ("exec" if name.startswith("mcp__") else "write")
    if mode == "full":
        return "allow"
    if mode == "smart":
        return "smart"
    if mode == "auto":
        return "ask" if risk == "exec" else "allow"
    return "allow" if risk == "read" else "ask"


def single_approval(name: str) -> bool:
    # Le modifiche al file privato chiedono sempre il consenso, in ogni modalità e senza «consenti sempre».
    return name in ("delete_file", "private_append", "private_replace") or name.startswith("mcp__")


def available_specs(enabled_groups: list[str], mode: str | None = None, *, project: dict | None = None,
                    invoked_skill: str | None = None, planning: bool = False) -> list[dict]:
    groups = set(enabled_groups) | ({"plan"} if enabled_groups else set())
    hidden = browser_policy.hidden_tools() if "browser" in groups else set()
    specs = [t.spec() for t in TOOLS.values()
             if t.group in groups and t.name not in hidden and decision(t.name, mode) != "deny"]
    if planning and "plan" not in groups and decision("ask_user", mode) != "deny":
        specs.append(TOOLS["ask_user"].spec())
    skill_tools = ("load_skill", "read_skill_file", "copy_skill_file")
    if "skills" in groups and not skills.list_skills(project=project, enabled_only=True):
        specs = [s for s in specs if s["function"]["name"] not in skill_tools]
    if "skills" not in groups and invoked_skill:
        specs += [TOOLS[name].spec() for name in skill_tools[1:] if decision(name, mode) != "deny"]
    folder_policy = folder_access.for_project(project)
    if "mcp" in enabled_groups and not (folder_policy or planning):
        specs += [s for s in mcp_manager.tool_specs(project_servers(project))
                  if decision(s["function"]["name"], mode) != "deny"]
    if folder_policy:
        specs = [s for s in specs if not unmanaged(s["function"]["name"])]
    if planning:
        specs = [s for s in specs if s["function"]["name"] in PLANNING_TOOLS]
    return specs


def unmanaged(name: str) -> bool:
    return name == "run_python" or name.startswith(("mcp__", "browser_"))


def check_access(name: str, args: dict, ctx: Ctx) -> None:
    if ctx.planning and name not in PLANNING_TOOLS:
        raise PermissionError("Questo strumento richiede un turno di esecuzione.")
    if ctx.planning and name == "fetch_url" and web_tools.private_target(str(args.get("url", ""))):
        raise PermissionError("In modalità Piano sono disponibili soltanto indirizzi web pubblici.")
    if ctx.folder_policy and unmanaged(name):
        raise PermissionError("Questo strumento non è disponibile con i permessi cartella attivi.")
    if name.startswith("browser_"):
        verdict, reason = browser_policy.evaluate(name, args, browser.element(args.get("ref")))
        if verdict == "deny":
            raise PermissionError(reason)
    if name.startswith("mcp__"):
        route = mcp_manager.resolve(name)
        if route is None or (ctx.mcp_bindings is not None and ctx.mcp_bindings.get(name) is not route[0]):
            raise PermissionError("La connessione MCP è cambiata. Avvia un nuovo turno per usare lo strumento.")
        selected = project_servers(ctx.project)
        if selected is not None and route[0].name not in selected:
            raise PermissionError("Il server MCP non è abilitato per questo progetto.")
    if not ctx.folder_policy:
        return
    if name == "fetch_url" and web_tools.private_target(str(args.get("url", ""))):
        raise PermissionError("Con i permessi cartella attivi sono disponibili soltanto indirizzi web pubblici.")
    if name in ("list_files", "read_file"):
        ctx.safe(args.get("path", "." if name == "list_files" else ""))
    if name in ("write_file", "copy_skill_file", "create_document", "create_spreadsheet", "create_presentation"):
        ctx.safe(args.get("destination" if name == "copy_skill_file" else "path", ""), "write")
    if name in ("edit_spreadsheet", "edit_document", "edit_presentation"):
        ctx.safe(args.get("path", ""))
        ctx.safe(args.get("destination") or args.get("path", ""), "write")
    if name == "document_outline":
        ctx.safe(args.get("path", ""))
    if name == "compare_documents":
        ctx.safe(args.get("original", ""))
        ctx.safe(args.get("revised", ""))
        ctx.safe(args.get("destination") or f"confronto-{Path(str(args.get('revised', ''))).stem}.docx", "write")
    if name == "compare_spreadsheets":
        ctx.safe(args.get("original", ""))
        ctx.safe(args.get("revised", ""))
        ctx.safe(args.get("destination") or f"confronto-{Path(str(args.get('revised', ''))).stem}.xlsx", "write")
    if name == "template_fields":
        ctx.safe(args.get("template", ""))
    if name == "fill_template":
        ctx.safe(args.get("template", ""))
        ctx.safe(args.get("destination", ""), "write")
        if args.get("data"):
            ctx.safe(str(args.get("data")))
    if name == "create_email_draft":
        ctx.safe(args.get("path") or "email", "write")
        for item in args.get("attachments") or []:
            ctx.safe(str(item))
    if name == "move_file":
        ctx.safe(args.get("source", ""), "write")
        ctx.safe(args.get("destination", ""), "write")
    if name == "export_pdf":
        ctx.safe(args.get("path", ""))
        ctx.safe(args.get("destination") or Path(str(args.get("path", ""))).with_suffix(".pdf").as_posix(), "write")
    if name == "generate_image":
        ctx.safe(args.get("destination") or "immagini", "write")
    if name == "create_calendar_event":
        ctx.safe(args.get("path") or "inviti", "write")
    if name == "pdf_form_fields":
        ctx.safe(args.get("path", ""))
    if name == "edit_pdf":
        ctx.safe(args.get("path", ""))
        ctx.safe(args.get("destination") or args.get("path", ""), "write")
        for op in args.get("operations") or []:
            if isinstance(op, dict) and (op.get("path") or op.get("file")):
                ctx.safe(str(op.get("path") or op.get("file")))
    if name == "combine_pdfs":
        for item in args.get("sources") or []:
            ctx.safe(str(item.get("path", "") if isinstance(item, dict) else item))
        ctx.safe(args.get("destination", ""), "write")
    if name == "split_pdf":
        ctx.safe(args.get("path", ""))
        ctx.safe(args.get("destination") or Path(str(args.get("path", ""))).stem, "write")


def label_for(name: str) -> str:
    if name in TOOLS:
        return TOOLS[name].label
    if name.startswith("mcp__"):
        route = mcp_manager.resolve(name)
        if route:
            return f"{route[0].name} · {route[1]}"
    return name


async def execute(name: str, args: dict[str, Any], ctx: Ctx, *,
                  approved_delete: Deletion | None = None) -> str | Evidence:
    check_access(name, args, ctx)
    if name == "delete_file":
        return await delete_file(ctx, args.get("path", ""), approved=approved_delete)
    if name.startswith("mcp__"):
        if decision(name) == "deny":
            raise PermissionError("Lo strumento MCP è stato disabilitato nelle autorizzazioni.")
        return _clip(await mcp_manager.call(name, args))
    tool = TOOLS.get(name)
    if not tool:
        return f"Tool sconosciuto: {name}"
    if tool.fn is None:
        raise RuntimeError("Lo strumento richiede un turno di conversazione attivo.")
    return await tool.fn(ctx, **args)


def catalog() -> list[dict]:
    out = [{"name": t.name, "label": t.label, "group": t.group, "risk": t.risk, "description": t.description,
            "decision": decision(t.name)} for t in TOOLS.values()]
    for s in mcp_manager.tool_specs():
        n = s["function"]["name"]
        out.append({"name": n, "label": label_for(n), "group": "mcp", "risk": "exec",
                    "description": s["function"]["description"], "decision": decision(n), "single_approval": True})
    return out


def parse_args(raw: str) -> dict:
    if not raw:
        return {}
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {"value": v}
    except json.JSONDecodeError:
        # alcuni modelli chiudono male il JSON: tentativo di riparazione minima
        try:
            return json.loads(raw.strip().rstrip(",") + "}")
        except Exception:
            return {"_raw": raw}
