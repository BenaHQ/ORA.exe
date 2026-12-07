"""Tool integrati, registro e autorizzazioni (modalità: chiedi / automatico / accesso completo)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any, Awaitable, Callable

from . import attachment_context, audio_transcription, clarifications, db, folder_access, image_generation, media_clips, memory, rag, skills, web_tools, workspace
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


async def memory_save(ctx: Ctx, content: str, scope: str = "") -> str:
    project_id = (ctx.project or {}).get("id")
    if scope not in ("", "project", "global") or (scope == "project" and not project_id):
        raise ValueError("Scegli un ambito disponibile: progetto o globale.")
    if scope == "global":
        project_id = None
    memory.add(content, project_id, source="assistant", chat_id=ctx.chat_id)
    return "Salvato nella memoria del progetto." if project_id else "Salvato nella memoria globale."


async def memory_search(ctx: Ctx, query: str) -> str | Evidence:
    matches = await asyncio.to_thread(memory.search, query, (ctx.project or {}).get("id"))
    if not matches:
        return "Nessun ricordo pertinente."
    return Evidence("\n".join(f"- {m['content']}" for m in matches),
                    [{**memory.source(m, len(m["content"])), "via": "search"} for m in matches])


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
    return (f"Pagina: {s.get('title')}\nURL: {s.get('url')}\n\nTesto visibile:\n{text}\n\n"
            f"Elementi interattivi (usa il numero con browser_click / browser_type):\n{elements}")


async def browser_open(ctx: Ctx, url: str) -> str:
    return _snap(await browser.open(url))


async def browser_snapshot(ctx: Ctx) -> str:
    return _snap(await browser.snapshot())


async def browser_click(ctx: Ctx, ref: int) -> str:
    return _snap(await browser.click(int(ref)))


async def browser_type(ctx: Ctx, ref: int, text: str, submit: bool = False) -> str:
    return _snap(await browser.type(int(ref), text, submit))


async def browser_scroll(ctx: Ctx, direction: str = "down") -> str:
    return _snap(await browser.scroll(direction))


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
    Tool("memory_save", "memory", "write",
         "Salva un fatto duraturo. In un progetto il ricordo resta nel progetto per impostazione predefinita. "
         "Scegli global solo se l'utente vuole condividerlo tra i progetti.",
         obj({"content": S, "scope": {"type": "string", "enum": ["project", "global"]}}, ["content"]),
         memory_save, "Salva in memoria"),
    Tool("memory_search", "memory", "read", "Cerca nei ricordi salvati.",
         obj({"query": S}, ["query"]), memory_search, "Cerca in memoria"),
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
         "Legge testo, PDF e DOCX nella cartella di lavoro. Applica OCR ai PDF scansionati e trascrive i file audio in locale. "
         "Per leggere una singola pagina di un PDF usa page, contando da 1.",
         obj({"path": S, "page": I}, ["path"]), read_file, "Lettura file"),
    Tool("write_file", "files", "write", "Crea o sovrascrive un file nella cartella di lavoro.",
         obj({"path": S, "content": S}, ["path", "content"]), write_file, "Scrittura file"),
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
]}


# ---------------------------------------------------------------- autorizzazioni
PERMISSION_MODES = ("ask", "smart", "auto", "full")
PLANNING_TOOLS = frozenset({
    "list_files", "read_file", "web_search", "fetch_url", "knowledge_search", "memory_search",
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
    return name == "delete_file" or name.startswith("mcp__")


def available_specs(enabled_groups: list[str], mode: str | None = None, *, project: dict | None = None,
                    invoked_skill: str | None = None, planning: bool = False) -> list[dict]:
    groups = set(enabled_groups) | ({"plan"} if enabled_groups else set())
    specs = [t.spec() for t in TOOLS.values() if t.group in groups and decision(t.name, mode) != "deny"]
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
    if name in ("write_file", "copy_skill_file"):
        ctx.safe(args.get("destination" if name == "copy_skill_file" else "path", ""), "write")
    if name == "generate_image":
        ctx.safe(args.get("destination") or "immagini", "write")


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
