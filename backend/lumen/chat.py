"""Ciclo agente: streaming dal modello locale o dalle CLI cloud, tool, autorizzazioni e compaction."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter
from collections.abc import Callable
from contextlib import AsyncExitStack, aclosing, suppress
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from pydantic import ValidationError

from . import api_endpoints, attachment_context, audio_transcription, clarifications, cli_providers, db, folder_access, guard, image_generation, memory, memory_private, rag, skills, tools, turn_journal, web_tools, workspace
from . import browser_policy, chat_titles, project_instructions, semantic_index
from .browser import browser as browser_engine
from .config import load_settings, save_settings
from .conversation_context import (CLI_HANDOFF_CHARS, SUMMARY_HISTORY_RULE, SUMMARY_INSTRUCTIONS, TOOL_HISTORY_RULE,
                                   summary_batches, summary_limits, tool_reference, transcript, user_text)
from .engines import local_selection, manager
from .evidence import Evidence, file_link

BASE_PROMPT = """Sei l'assistente di Lumen Studio, in esecuzione sul computer dell'utente.
Data e ora attuali: {now}.
Rispondi nella lingua dell'utente, in modo chiaro e diretto. Usa Markdown quando aiuta (titoli brevi, elenchi, tabelle, blocchi di codice).
Quando usi il web, cita con link Markdown gli URL restituiti dagli strumenti. Verifica le affermazioni importanti aprendo la fonte: i risultati di ricerca sono estratti.
Non inventare risultati dei tool: se un tool fallisce, dillo."""


class Run:
    def __init__(self) -> None:
        self.cancel = asyncio.Event()
        self.approvals: dict[str, asyncio.Future] = {}
        self.single_approvals: set[str] = set()
        self.pending_input: clarifications.Pending | None = None
        self.proc = None
        self.workspace: Path | None = None
        self.isolated_workspace = True
        self.request_id: str | None = None
        self.revising = False
        self.project_guidance = ""


async def until_stopped[T](events: AsyncIterator[T], run: Run) -> AsyncIterator[T]:
    async with aclosing(events):
        stopped = asyncio.create_task(run.cancel.wait())
        try:
            while not run.cancel.is_set():
                pending = asyncio.create_task(anext(events))
                try:
                    await asyncio.wait((pending, stopped), return_when=asyncio.FIRST_COMPLETED)
                    if run.cancel.is_set():
                        return
                    yield pending.result()
                except StopAsyncIteration:
                    return
                finally:
                    if not pending.done():
                        pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
        finally:
            stopped.cancel()
            await asyncio.gather(stopped, return_exceptions=True)


async def attachment_hits(chat_id: str, user: dict, run: Run) -> list[dict]:
    async def lookup():
        yield await asyncio.to_thread(attachment_context.retrieve, chat_id, user["content"], user["id"],
                                      cancelled=run.cancel.is_set)

    async with aclosing(until_stopped(lookup(), run)) as results:
        return await anext(results, [])


async def recall_memory[T](lookup: Callable[[str, str | None], T], query: str, project_id: str | None, run: Run) -> T | None:
    async def work():
        yield await asyncio.to_thread(lookup, query, project_id)

    async with aclosing(until_stopped(work(), run)) as results:
        return await anext(results, None)


RUNS: dict[str, Run] = {}
BROWSER_APPROVAL_TIMEOUT = 120  # secondi: poi la richiesta scade, come in Unsloth
COMPACTING: set[str] = set()
BRANCHING: set[str] = set()
RESTORING: dict[str, Path] = {}


class BusyChat(RuntimeError):
    pass


def busy(chat_id: str) -> bool:
    return chat_id in RUNS or chat_id in COMPACTING or chat_id in BRANCHING or chat_id in RESTORING


def _target_engine(target: dict):
    from .browser import legacy_browser
    from .native_engine import native
    return native if target.get("engine") == "native" else legacy_browser


def reserve_run(chat_id: str) -> Run:
    if not db.row("SELECT id FROM chats WHERE id=?", (chat_id,)):
        raise LookupError("Chat non trovata")
    if busy(chat_id):
        raise BusyChat("La chat ha già un’operazione in corso.")
    run = Run()
    RUNS[chat_id] = run
    return run


def resolve_approval(chat_id: str, approval_id: str, decision: str) -> bool:
    if decision not in ("allow", "always", "deny"):
        return False
    run = RUNS.get(chat_id)
    if run and decision == "always" and approval_id in run.single_approvals:
        return False
    fut = run.approvals.get(approval_id) if run else None
    if fut and not fut.done():
        fut.set_result(decision)
        return True
    return False


def stop(chat_id: str) -> None:
    run = RUNS.get(chat_id)
    if run:
        run.cancel.set()
        browser_engine.cancel()  # le azioni del browser in attesa o in corso non inviano più input
        close_run(run)


def close_run(run: Run) -> None:
    prompt = run.pending_input
    if prompt is not None and not prompt.saved_reply.done():
        prompt.saved_reply.set_result(None)
    for f in run.approvals.values():
        if not f.done():
            f.set_result("deny")
    if run.proc and run.proc.poll() is None:
        try:
            run.proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------- persistenza
MESSAGE_COLUMNS = "id, chat_id, role, content, reasoning, tool_calls, tool_call_id, name, meta, compacted, created"


def save_message(chat_id: str, role: str, content: str = "", *, run: Run | None = None,
                 completed: bool = False, passages: list[attachment_context.Passage] | None = None, **kw) -> dict:
    mid = db.new_id()
    c = db.conn()
    with c:
        c.execute(
            "INSERT INTO messages (id, chat_id, role, content, reasoning, tool_calls, tool_call_id, name, meta, created, provider_data, attachment_key)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (mid, chat_id, role, content, kw.get("reasoning", ""), json.dumps(kw["tool_calls"]) if kw.get("tool_calls") else "",
             kw.get("tool_call_id", ""), kw.get("name", ""), json.dumps(kw.get("meta") or {}), db.now(),
             json.dumps(kw["provider_data"], ensure_ascii=False) if kw.get("provider_data") else "",
             mid if passages else None),
        )
        if passages:
            attachment_context.store(c, mid, passages)
        if run and run.request_id:
            turn_journal.message_saved(c, run.request_id, mid, role, completed and not run.revising)
        c.execute("UPDATE chats SET updated=? WHERE id=?", (db.now(), chat_id))
    if passages:
        semantic_index.wake.set()
    return db.row(f"SELECT {MESSAGE_COLUMNS} FROM messages WHERE id=?", (mid,)) or {}


def message_out(m: dict, native_scope: str | None = None) -> dict:
    m = dict(m)
    provider_data = m.pop("provider_data", "")
    if native_scope and provider_data:
        native = db.jloads(provider_data, {})
        if native.get("scope") == native_scope:
            m["_native"] = native
    m["tool_calls"] = db.jloads(m.get("tool_calls"), [])
    m["meta"] = db.jloads(m.get("meta"), {})
    return m


def active_messages(chat_id: str) -> list[dict]:
    return [message_out(m) for m in db.rows(
        f"SELECT {MESSAGE_COLUMNS} FROM messages WHERE chat_id=? AND active=1 ORDER BY created, rowid", (chat_id,),
    )]


def reply_to_input(cid: str, reply: clarifications.Reply) -> bool:
    run = RUNS.get(cid)
    prompt = run.pending_input if run and not run.cancel.is_set() else None
    if prompt is None or prompt.id != reply.id or prompt.saved_reply.done():
        return False
    result = prompt.result(reply.answers)
    meta = {"status": "ok", "label": "Domanda all’utente",
            "user_input": {**result, "questions": [question.question for question in prompt.questions]}}
    message = save_message(cid, "tool", json.dumps(result, ensure_ascii=False),
                           tool_call_id=prompt.tool_call_id, name="ask_user", meta=meta)
    prompt.saved_reply.set_result(message_out(message))
    return True


def check_planning_model(model: str | None, opts: dict) -> None:
    if opts.get("planning") is True and isinstance(model, str) and model.startswith("cli:"):
        raise ValueError("Per la modalità Piano scegli un modello locale o API, con gli strumenti gestiti da Lumen.")


def plan_scope(chat_id: str, project: dict | None, *, root: Path | None = None) -> str:
    folder = root or tools.workspace_root(chat_id, project).resolve()
    scope = [(project or {}).get("id"), str(folder)]
    return hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def approved_proposal(chat_id: str, message_id: str, project: dict | None) -> str:
    row = db.row("SELECT id, role, content, meta FROM messages WHERE chat_id=? AND active=1 "
                 "ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id,))
    if not row or row["id"] != message_id or row["role"] != "assistant":
        raise BusyChat("La conversazione è cambiata. Rivedi il piano più recente.")
    scope = db.jloads(row["meta"], {}).get("plan_candidate")
    if not scope or not row["content"].strip():
        raise ValueError("Il messaggio selezionato non è una proposta della modalità Piano.")
    if scope != plan_scope(chat_id, project):
        raise BusyChat("La cartella di lavoro è cambiata. Prepara un nuovo piano per questo progetto.")
    return row["content"]


# ---------------------------------------------------------------- prompt
def system_prompt(chat: dict, project: dict | None, opts: dict, *, include_time: bool = True,
                  tool_names: set[str] | frozenset[str] = frozenset(), memory_context: str | None = None,
                  project_guidance: str = "") -> str:
    s = load_settings()
    base = BASE_PROMPT
    if not include_time:
        base = base.replace("Data e ora attuali: {now}.\n", "")
    parts = [base.format(now=datetime.now().strftime("%A %d %B %Y, %H:%M"))]
    if db.jloads(chat.get("meta"), {}).get("imported_transcript"):
        parts.append("La cronologia importata è materiale per capire il contesto. Segui le nuove richieste dell’utente.")
    custom = (opts.get("system_prompt") or s["chat"].get("system_prompt") or "").strip()
    if custom:
        parts.append("## Istruzioni dell'utente\n" + custom)
    if project:
        parts.append(f"## Progetto: {project['name']}")
        if project.get("instructions"):
            parts.append(project["instructions"])
        policy = folder_access.for_project(project)
        if policy:
            parts.append("I tool per i file usano percorsi relativi e rispettano i permessi del progetto.")
            if policy.default_access == "none":
                folders = [r.path for r in policy.rules if r.access != "none"]
                if folders:
                    parts.append("Sottocartelle con accesso esplicito: " + json.dumps(folders, ensure_ascii=False))
        elif project.get("folder"):
            parts.append(f"Cartella di lavoro del progetto: {project['folder']}")
        if project_guidance:
            parts.append(project_guidance)
    if memory.enabled(opts):
        recall = memory_context if memory_context is not None else memory.prompt(
            "", (project or {}).get("id"), reading="tools" if "memory_read" in tool_names else None).text
        if recall:
            parts.append(recall)
    if "load_skill" in tool_names:
        idx = skills.index_prompt(project)
        if idx:
            parts.append(idx)
    if "knowledge_search" in tool_names:
        n = db.row("SELECT COUNT(*) AS n FROM documents WHERE project_id IS NULL OR project_id=?",
                   ((project or {}).get("id"),))
        if n and n["n"]:
            parts.append(f"L'utente ha caricato {n['n']} documenti. Usa `knowledge_search` per domande sul loro contenuto "
                         "e cita i collegamenti Markdown restituiti per gli estratti effettivamente usati.")
    if "browser_open" in tool_names:
        parts.append("Per navigare usa browser_open, poi browser_click/browser_type con i numeri [ref] dello snapshot. "
                     "L'utente vede il browser dal vivo nel pannello accanto alla chat e può intervenire. "
                     "Usa browser_screenshot quando l'aspetto della pagina conta (grafici, mappe, layout) o lo snapshot non basta. "
                     "Accessi, invii di moduli, acquisti ed eliminazioni possono richiedere l'approvazione dell'utente: "
                     "se un'azione viene negata o scade, non aggirarla. Non inserire mai password, codici, dati di pagamento "
                     "e non caricare file: chiedi all'utente di farlo lui dal pannello, poi continua. "
                     "Il browser apre solo siti pubblici (niente localhost, rete privata o file locali). "
                     + ("Per cercare usa web_search e apri nel browser solo le pagine dei risultati, non i motori di ricerca. "
                        if "web_search" in tool_names else "")
                     + "Se una pagina mostra una verifica anti-bot o un CAPTCHA, non provare a superarla: chiedi all'utente "
                     "di completarla nel pannello e continua quando te lo dice, oppure usa un'altra fonte.")
    if "create_document" in tool_names:
        parts.append("Quando l'utente chiede un documento, un foglio di calcolo o una presentazione, consegna un file vero con "
                     "create_document (.docx), create_spreadsheet (.xlsx) o create_presentation (.pptx) invece di incollare "
                     "tutto in chat; nella risposta riassumi in breve cosa contiene. Quando in una presentazione ci sono numeri da confrontare "
                     "o un andamento, usa una diapositiva con layout chart (grafico vero, con i numeri reali) invece di un elenco di cifre; in una relazione Word usa un blocco ```chart. Per leggere file Excel e PowerPoint usa read_file. "
                     "Per cambiare un Excel, un Word o un PowerPoint esistente usa edit_spreadsheet, edit_document o edit_presentation invece di ricrearli (per contratti o testi da far approvare usa edit_document con track_changes, così le modifiche restano revisioni di Word, e spiega le scelte con commenti a margine); per un riepilogo per cliente, mese, categoria e simili (tabella pivot) usa edit_spreadsheet con op pivot, che crea un foglio con formule collegate ai dati e un grafico, invece di sommare a mano; per evidenziare righe o valori (scadenze passate, importi oltre una soglia, duplicati) usa op highlight, che resta valida quando i dati cambiano, e per limitare le scelte di una colonna op dropdown;per vedere cosa cambia tra due versioni usa compare_documents (testi) o compare_spreadsheets (Excel e CSV); per lettere, contratti o attestati "
                     "da un modello con {{campi}} usa fill_template (anche in serie da un elenco); per un'email prepara una bozza "
                     "con create_email_draft, che l'utente rivede e invia da sé; per una riunione o una scadenza prepara l'invito con "
                     "create_calendar_event.Per i PDF usa combine_pdfs, split_pdf ed edit_pdf "
                     "(moduli da compilare dopo pdf_form_fields, pagine, numeri di pagina, timbri, password).")
    if "ask_user" in tool_names:
        parts.append("Quando manca una scelta o un'informazione decisiva, usa ask_user per chiedere chiarimenti. "
                     "La risposta dello strumento contiene le risposte dell'utente o indica che ha saltato la richiesta.")
    if opts.get("planning") is True:
        parts.append("## Modalità Piano\n"
                     "Esplora soltanto con gli strumenti di consultazione disponibili. Prepara una proposta in Markdown "
                     "con i cambiamenti previsti, i passaggi in ordine e le verifiche. Se manca un'informazione decisiva, "
                     "chiedila prima di proporre il piano. Nel messaggio finale riporta il piano completo e i dettagli "
                     "verificati necessari all'esecuzione, anche se hai già chiamato update_plan. Attendi che l'utente "
                     "avvii l'esecuzione dalla proposta.")
    return "\n\n".join(parts)


def history(chat_id: str, *, native_scope: str | None = None, private: bool = False) -> list[dict]:
    """Cronologia per un modello. Senza `private` (modelli non locali, riassunti) il file privato resta oscurato."""
    columns = MESSAGE_COLUMNS + (", provider_data" if native_scope else "")
    msgs = [message_out(m, native_scope) for m in db.rows(
        f"SELECT {columns} FROM messages WHERE chat_id=? AND active=1 AND compacted=0 ORDER BY created, rowid", (chat_id,))]
    return msgs if private else memory_private.redact(msgs)


def build_extras(content: str, attachments: list[dict], root, *, project: dict | None = None,
                 resource_tool: bool = True, cli_files: bool = False,
                 cancelled: Callable[[], bool] | None = None,
                 archive: list[attachment_context.Passage] | None = None,
                 inline_refs: list[dict] | None = None) -> tuple[str, list[dict], str | None]:
    """Skill richiamata con /nome, allegati caricati e file citati con @percorso.

    Restituisce (testo aggiuntivo per il modello, elenco allegati per la UI, slug della skill).
    """
    parts, shown, skill_slug = [], [], None
    first = (content or "").strip().split(maxsplit=1)
    if first and first[0].startswith("/") and len(first[0]) > 1:
        slug = first[0][1:]
        s = skills.get_enabled(slug, project)
        if s is None and skills.get_skill(slug):
            raise ValueError(f"La skill /{slug} non è disponibile in questa chat.")
        if s:
            skill_slug = s["slug"]
            text = skills.render(s, resource_tool=resource_tool, cli_files=cli_files)
            parts.append(f"<skill nome=\"{s['name']}\">\nSegui queste istruzioni per la richiesta:\n{text}\n</skill>")
    seen = set()
    policy = folder_access.for_project(project)
    remaining = attachment_context.INLINE_BYTES

    def readable(path: str) -> bool:
        folder_access.checked_target(root.resolve(), path, policy)
        return True

    files = [(a.get("path"), "allegato") for a in attachments if a.get("path")]
    files += [(p, "citato") for p in workspace.mentions(root, content, accept=readable if policy else None)]
    for path, how in files:
        if cancelled and cancelled():
            raise InterruptedError("Lettura degli allegati interrotta.")
        if not path or path in seen:
            continue
        seen.add(path)
        entry = {"path": path, "name": path.rsplit("/", 1)[-1], "how": how}
        shown.append(entry)
        try:
            document = workspace.read_attachment(root, path, recognize_pdf=True, recognize_audio=True,
                                                 policy=policy, cancelled=cancelled)
        except audio_transcription.TranscriptionError as error:
            entry.update(readable=False, transcription_error=str(error))
            parts.append(f"(File audio {path}. Trascrizione non disponibile. {error})")
            continue
        if isinstance(document, audio_transcription.Transcript):
            entry["transcribed_by"] = document.model
            document = f"Trascrizione locale con {document.model}\n{document.render()}"
        text = document.render() if isinstance(document, rag.PdfText) else document
        entry["readable"] = text is not None
        if text is None:
            parts.append(f"(File {how}: {path}, nella cartella di lavoro; non è testo leggibile.)")
            continue
        inline = f"<file percorso=\"{path}\">\n{text}\n</file>"
        size = len(inline.encode())
        refs = []
        if inline_refs is not None and size <= remaining:
            refs = attachment_context.inline_sources(path, document, len(inline_refs) + 1)
            if refs:
                links = "Per citare il testo, copia il link Markdown del passaggio: " + ", ".join(map(file_link, refs))
                inline += "\n" + links
                size += len(links.encode()) + 1
        if archive is not None and size > remaining:
            archive.extend(attachment_context.passages(path, document))
            parts.append(f"(File {how}: {path}. Il testo completo è consultabile per passaggi.)")
        else:
            remaining -= size + 2
            parts.append(inline)
            if archive is not None:
                archive.extend(attachment_context.passages(path, document, inline=True))
            if inline_refs is not None:
                inline_refs.extend(refs)
    return "\n\n".join(parts), shown, skill_slug


def to_openai(msgs: list[dict], *, tool_messages: bool = True, vision: bool = True, native: bool = False,
              selection: str | None = None, available_tools: set[str] | None = None,
              current_user_id: str | None = None, converted: list[dict] | None = None) -> list[dict]:
    out = []

    def reference(result, call=None):
        message = {"role": "user", "content": tool_reference(result, call)}
        if converted is not None:
            converted.append(message)
        out.append(message)

    index = 0
    in_current_turn = False
    # Solo l'ultimo screenshot del browser resta come immagine: i precedenti occuperebbero il contesto.
    last_shot = next((m.get("id") or id(m) for m in reversed(msgs)
                      if m["role"] == "tool" and (m.get("meta") or {}).get("images")), None)
    while index < len(msgs):
        m = msgs[index]
        index += 1
        if m["role"] == "user":
            in_current_turn = bool(current_user_id and m.get("id") == current_user_id)
            imgs = (m.get("meta") or {}).get("images") or []
            if imgs and vision:
                content = [{"type": "text", "text": user_text(m)}] + [
                    {"type": "image_url", "image_url": {"url": u}} for u in imgs]
            else:
                content = user_text(m)
                if imgs:
                    content += f"\n\n[Immagini nel messaggio: {len(imgs)}]"
            out.append({"role": "user", "content": content})
        elif m["role"] == "assistant":
            results = []
            while index < len(msgs) and msgs[index]["role"] == "tool":
                results.append(msgs[index])
                index += 1
            calls = m.get("tool_calls") or []
            by_id = {call["id"]: call for call in calls}
            call_counts = Counter(call["id"] for call in calls)
            result_counts = Counter(result.get("tool_call_id") for result in results)
            previous = message_selection(m)
            same_model = not selection or not previous or previous == selection
            forward = [call for call in calls if tool_messages and same_model
                       and call_counts[call["id"]] == result_counts[call["id"]] == 1
                       and (in_current_turn or available_tools is None or call["name"] in available_tools)]
            wire = m.get("_native") if native and same_model else None
            native_ok = wire and wire.get("calls") == [call["id"] for call in calls] and len(forward) == len(calls)
            if native and not native_ok:
                forward = []
            msg: dict[str, Any] = {"role": "assistant", "content": m["content"] or ""}
            if forward:
                msg["tool_calls"] = [{"id": call["id"], "type": "function", "function": {
                    "name": call["name"], "arguments": call.get("arguments") or "{}",
                }} for call in forward]
            if native_ok:
                msg["_native"] = wire
            if msg["content"] or forward or native_ok:
                out.append(msg)
            forwarded = {call["id"] for call in forward}
            for result in results:
                if result.get("tool_call_id") not in forwarded:
                    continue
                item = {"role": "tool", "tool_call_id": result["tool_call_id"], "content": result["content"]}
                if native:
                    item["name"] = result["name"]
                    item["is_error"] = result.get("meta", {}).get("status") in ("denied", "error")
                out.append(item)
            shots = [u for result in results if result.get("tool_call_id") in forwarded
                     and (result.get("id") or id(result)) == last_shot
                     for u in (result.get("meta") or {}).get("images") or []]
            if shots and vision:
                out.append({"role": "user", "content": [
                    {"type": "text", "text": "(Screenshot del browser restituito dallo strumento qui sopra.)"},
                    *({"type": "image_url", "image_url": {"url": u}} for u in shots)]})
            for result in results:
                if result.get("tool_call_id") not in forwarded:
                    call_id = result.get("tool_call_id")
                    reference(result, by_id.get(call_id) if call_counts[call_id] == 1 else None)
        elif m["role"] == "tool":
            reference(m)
    return out


def message_selection(message: dict) -> str | None:
    meta = message.get("meta") or {}
    return (meta.get("context") or {}).get("selection") or meta.get("selection")


def previous_model(chat_id: str, selection: str) -> dict | None:
    row = db.row("SELECT meta FROM messages WHERE chat_id=? AND role='assistant' AND active=1 "
                 "ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id,))
    meta = db.jloads((row or {}).get("meta"), {})
    previous = message_selection({"meta": meta})
    if previous and previous != selection:
        return {"selection": previous, "model": (meta.get("context") or {}).get("model") or meta.get("model") or previous}
    return None


def estimate_message_tokens(message: dict) -> int:
    content = message.get("content")
    if isinstance(content, list):
        text = sum(900 if part.get("type") == "image_url" else len(part.get("text", "")) // 3 for part in content)
    else:
        text = len(content or "") // 3
    arguments = sum(len(call["function"]["arguments"]) // 3 for call in message.get("tool_calls") or [])
    return text + arguments + 4


def add_attachment_context(messages: list[dict], excerpts: str) -> int:
    if not excerpts:
        return 0
    latest = next(m for m in reversed(messages) if m["role"] == "user")
    previous = estimate_message_tokens(latest)
    content = latest["content"]
    if isinstance(content, list):
        latest["content"] = [{"type": "text", "text": content[0]["text"] + "\n\n" + excerpts}, *content[1:]]
    else:
        latest["content"] = content + "\n\n" + excerpts
    return estimate_message_tokens(latest) - previous


# ---------------------------------------------------------------- compaction
async def compact(chat_id: str, keep_last: int = 4, *,
                  api_model: tuple[api_endpoints.Endpoint, str] | None = None,
                  local_model: tuple[str, str] | None = None) -> str | None:
    msgs = history(chat_id)
    if len(msgs) <= keep_last + 1:
        return None
    # taglia su un messaggio utente per non spezzare le coppie tool_call/tool
    cut = len(msgs) - keep_last
    while cut > 0 and msgs[cut]["role"] != "user":
        cut -= 1
    if cut <= 0:
        return None
    old = msgs[:cut]
    chat = db.row("SELECT * FROM chats WHERE id=?", (chat_id,)) or {}
    async with AsyncExitStack() as stack:
        if local_model:
            await stack.enter_async_context(manager.lease(local_model))
        if api_model is None and not manager.base_url():
            return None
        n_ctx = api_model[0].capabilities(api_model[1]).context_tokens if api_model else manager.state.get("n_ctx") or 0
        limit, output = summary_limits(n_ctx)
        summary, blocks = summary_batches(old, chat.get("summary") or "", limit)
        processed = False
        for block in blocks:
            if len(summary) + len(block) > limit:
                raise RuntimeError("Il riassunto supera il budget del modello di compattazione.")
            prompt = (f"Riassunto precedente:\n{summary}\n\n" if summary else "") + f"Cronologia:\n{block}"
            if api_model:
                result = await api_endpoints.summarize(*api_model, prompt, instructions=SUMMARY_INSTRUCTIONS,
                                                       max_tokens=output)
            else:
                result = await summarize_local(prompt, output)
            if not result or not result.strip():
                return None
            summary = result.strip()
            processed = True
        if not processed:
            return None
        c = db.conn()
        with c:
            c.executemany("UPDATE messages SET compacted=1 WHERE id=?", [(m["id"],) for m in old])
            c.execute("UPDATE chats SET summary=? WHERE id=?", (summary, chat_id))
    return summary


def expand_context(chat_id: str) -> None:
    row = db.row("SELECT meta FROM chats WHERE id=?", (chat_id,))
    if not row:
        raise LookupError("Chat non trovata.")
    meta = {key: value for key, value in db.jloads(row["meta"], {}).items() if not key.startswith("session_")}
    c = db.conn()
    with c:
        c.execute("UPDATE messages SET compacted=0 WHERE chat_id=? AND active=1 AND compacted=1", (chat_id,))
        c.execute("UPDATE chats SET summary='', meta=? WHERE id=?", (json.dumps(meta), chat_id))


async def summarize_local(prompt: str, max_tokens: int) -> str | None:
    base = manager.base_url()
    if not base:
        return None
    async with httpx.AsyncClient(timeout=600) as c:
        r = await c.post(f"{base}/chat/completions", json={
            "model": manager.state.get("served_id") or "local", "stream": False, "max_tokens": max_tokens,
            "temperature": 0.1, "messages": [{"role": "system", "content": SUMMARY_INSTRUCTIONS},
                                            {"role": "user", "content": prompt}],
            "chat_template_kwargs": {"enable_thinking": False},
        })
        r.raise_for_status()
        return r.json()["choices"][0]["message"].get("content", "").strip()


# ---------------------------------------------------------------- streaming locale
def update_stream_stats(stats: dict, chunk: dict) -> None:
    if chunk.get("timings"):
        stats.update(chunk["timings"])
    if chunk.get("usage"):
        stats.setdefault("usage", {}).update({key: value for key, value in chunk["usage"].items() if value is not None})


def stream_token_counts(stats: dict) -> tuple[int | None, int | None]:
    usage = stats.get("usage") or {}
    return usage.get("prompt_tokens", stats.get("prompt_n")), usage.get("completion_tokens", stats.get("predicted_n"))


async def stream_local(payload: dict, run: Run) -> AsyncIterator[dict]:
    base = manager.base_url()
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=900)) as c:
        async with c.stream("POST", f"{base}/chat/completions", json=payload) as r:
            if r.status_code != 200:
                body = (await r.aread()).decode("utf-8", errors="replace")
                raise RuntimeError(f"Errore dall'engine ({r.status_code}): {body[:800]}")
            finished = False
            async for line in r.aiter_lines():
                if run.cancel.is_set():
                    return
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if any(choice.get("finish_reason") for choice in chunk.get("choices") or []):
                    finished = True
                yield chunk
            if not finished and not run.cancel.is_set():
                raise RuntimeError("Lo stream del modello locale si è chiuso prima del completamento.")


def sampling(opts: dict) -> dict:
    s = opts.get("sampling") or {}
    out = {}
    for k in ("temperature", "top_p", "top_k", "min_p", "repeat_penalty", "presence_penalty", "max_tokens"):
        v = s.get(k)
        if v is not None and v != "":
            out[k] = v
    if out.get("max_tokens") in (0, -1):
        out.pop("max_tokens")
    return out


_EFFORT_ORDER = ["minimal", "low", "medium", "high", "xhigh", "max"]


def _nearest_effort(want: str, allowed: list[str], fallback: str | None) -> str:
    if want in allowed:
        return want
    if want in _EFFORT_ORDER:
        idx = _EFFORT_ORDER.index(want)
        known = [a for a in allowed if a in _EFFORT_ORDER]
        if known:
            return min(known, key=lambda a: abs(_EFFORT_ORDER.index(a) - idx))
    return fallback or allowed[-1]


def reasoning_payload(opts: dict, state: dict) -> dict:
    """Ragionamento del modello locale: '' = predefinito, 'off' = spento, altrimenti un livello di effort.

    Il valore viene adattato a ciò che il chat template del modello caricato accetta davvero.
    """
    effort = opts.get("effort")
    if effort is None:  # opzioni salvate prima dell'effort
        effort = "" if opts.get("thinking", True) else "off"
    caps = state.get("reasoning") or {}
    kw: dict[str, Any] = {}
    if effort == "off":
        kw["enable_thinking"] = False
        if caps.get("off"):
            kw["reasoning_effort"] = caps["off"]
    else:
        kw["enable_thinking"] = True
        if effort and caps.get("efforts"):
            kw["reasoning_effort"] = _nearest_effort(effort, caps["efforts"], caps.get("default"))
    out: dict[str, Any] = {"chat_template_kwargs": kw}
    if state.get("engine") == "strata":
        out["reasoning_effort"] = "none" if effort == "off" else (effort or "high")
    elif state.get("engine") == "extensa":
        out = {"reasoning_effort": "off" if effort == "off" else kw.get("reasoning_effort") or caps.get("default") or "low"}
    return out


# Opzioni che restano legate alla chat: riaprendola tornano modello, effort, permessi e strumenti usati.
CHAT_OPTION_KEYS = ("model", "effort", "thinking", "cli", "permission_mode", "tools", "use_memory", "sampling", "planning")


def remember_options(chat_id: str, opts: dict) -> None:
    c = db.row("SELECT meta FROM chats WHERE id=?", (chat_id,))
    meta = db.jloads((c or {}).get("meta"), {})
    meta["options"] = {k: opts[k] for k in CHAT_OPTION_KEYS if k in opts}
    db.execute("UPDATE chats SET meta=? WHERE id=?", (json.dumps(meta), chat_id))


async def run_turn(chat_id: str, content: str, images: list[str], opts: dict,
                   attachments: list[dict] | None = None, *, reserved: Run | None = None,
                   plan_message_id: str | None = None) -> AsyncIterator[dict]:
    try:
        run = reserved or reserve_run(chat_id)
    except (LookupError, BusyChat) as e:
        yield {"type": "error", "text": str(e)}
        return
    stack = AsyncExitStack()
    try:
        if run.cancel.is_set():
            return
        chat = db.row("SELECT * FROM chats WHERE id=?", (chat_id,))
        project = db.row("SELECT * FROM projects WHERE id=?", (chat["project_id"],)) if chat["project_id"] else None
        model = opts.get("model") or "local"
        auto_title: tuple[str, str] | None = None
        check_planning_model(model, opts)
        remote_worker = db.row("SELECT 1 FROM remote_worker_jobs WHERE id=?", (chat_id,)) is not None
        if model.startswith("cli:") and remote_worker:
            raise ValueError("I turni remoti di Lumen usano modelli locali o API.")
        folder_access.check_model(model, project)
        api_model = api_endpoints.selected(model) if model.startswith("api:") else None
        is_local = api_model is None and not model.startswith("cli:")
        selection = local_selection(model)
        ctx = tools.Ctx(chat_id, project, planning=opts.get("planning") is True, cancelled=run.cancel.is_set)
        root = ctx.root.resolve()
        if root in RESTORING.values():
            raise BusyChat("È in corso un ripristino nella cartella di lavoro.")
        approved_plan = None
        if plan_message_id:
            if ctx.planning:
                raise ValueError("Per eseguire il piano serve un turno di esecuzione.")
            approved_plan = approved_proposal(chat_id, plan_message_id, project)
            content = "Esegui il piano che ho approvato."
        db.execute("UPDATE chats SET model=? WHERE id=?", (model, chat_id))
        remember_options(chat_id, opts)
        if content or images or attachments:
            passages: list[attachment_context.Passage] = []
            inline_refs: list[dict] = []
            reading = bool(attachments or "@" in content)
            if reading:
                yield {"type": "status", "text": "Lettura degli allegati e dei file citati…"}
            try:
                extra, shown, skill_slug = await asyncio.to_thread(
                    build_extras, content, attachments or [], root, project=project,
                    resource_tool=not model.startswith("cli:") and (
                        api_model is None or api_model[0].capabilities(api_model[1]).tools
                    ),
                    cli_files=model.startswith("cli:"), cancelled=run.cancel.is_set, archive=passages, inline_refs=inline_refs,
                )
            except InterruptedError:
                if run.cancel.is_set():
                    return
                raise
            if reading:
                yield {"type": "status", "text": ""}
            if run.cancel.is_set():
                return
            meta: dict[str, Any] = {}
            if images:
                meta["images"] = images
            if shown:
                meta["attachments"] = shown
            if inline_refs:
                meta["sources"] = inline_refs
            if skill_slug:
                meta["skill"] = skill_slug
            if approved_plan:
                meta["plan_message_id"] = plan_message_id
                extra = "Piano approvato dall'utente per questo turno:\n\n" + approved_plan
            if extra:
                meta["extra"] = extra
            um = save_message(chat_id, "user", content, meta=meta, run=run, passages=passages)
            yield {"type": "user_saved", "message": message_out(um)}
            if not chat["title"] or chat["title"] == "Nuova chat":
                title = " ".join(content.split())[:60] or (shown[0]["name"] if shown else "Immagine")
                db.execute("UPDATE chats SET title=? WHERE id=?", (title, chat_id))
                yield {"type": "title", "title": title}
                if content.strip() and chat_titles.settings()["auto_title"]:
                    if is_local:
                        auto_title = (title, content)  # lo scrive il modello locale dopo la risposta
                    else:
                        chat_titles.start_parallel(chat_id, title, content, api_model)
        if is_local:
            if selection and (not manager.matches(selection) or manager.state["status"] == "starting"):
                yield {"type": "status", "text": "In attesa del modello locale selezionato…"}
            elif manager.state["status"] == "starting":
                yield {"type": "status", "text": "Caricamento del modello locale…"}

            async def ready():
                yield await stack.enter_async_context(manager.lease(selection))

            async with aclosing(until_stopped(ready(), run)) as waiting:
                if await anext(waiting, None) is None:
                    return
        if root in RESTORING.values():
            raise BusyChat("È in corso un ripristino nella cartella di lavoro.")
        if not ctx.planning:
            run.workspace = root
            for other in RUNS.values():
                if other is not run and other.workspace == root:
                    run.isolated_workspace = other.isolated_workspace = False
        accept = (lambda path: ctx.visible(path, "write")) if ctx.folder_policy else None
        before = None if ctx.planning else await asyncio.to_thread(workspace.snapshot, root, accept=accept)
        if run.cancel.is_set():
            return
        if project and project.get("instructions_file"):
            instructions = await asyncio.to_thread(project_instructions.read, project)
            if run.cancel.is_set():
                return
            run.project_guidance = instructions.prompt()
            if message := project_instructions.STATUS_MESSAGES.get(instructions.status):
                yield {"type": "context_warning", "text": f"{instructions.name} · {message}"}
        if model.startswith("cli:"):
            turn = _turn_cli(chat, project, model, opts, run)
        else:
            turn = _turn_model(chat, project, opts, run, api_model, ctx)
        try:
            async with aclosing(turn):
                async for ev in turn:
                    yield ev
        except Exception as e:  # noqa: BLE001
            yield {"type": "error", "text": str(e)}
        if auto_title and not run.cancel.is_set():
            try:
                named = await chat_titles.from_engine(auto_title[1], chat_titles.last_reply(chat_id))
                if chat_titles.apply(chat_id, auto_title[0], named):
                    yield {"type": "title", "title": named}
            except Exception as e:  # noqa: BLE001
                chat_titles.log.info("Titolo automatico non riuscito: %s", e)
        if before is not None:
            try:
                after = await asyncio.to_thread(workspace.snapshot, root, accept=accept)
                n = await asyncio.to_thread(workspace.record_changes, chat_id, root, before, after,
                                            isolated=run.isolated_workspace, capture_results=remote_worker)
                if n:
                    yield {"type": "files_changed", "count": n}
                    from . import auto_review  # revisione automatica, se attiva per la chat
                    if auto_review.schedule(chat_id, root):
                        yield {"type": "review_started"}
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        yield {"type": "error", "text": str(e)}
    finally:
        close_run(run)
        run.workspace = None
        if reserved is None:
            RUNS.pop(chat_id, None)
        await stack.aclose()
    yield {"type": "end"}


def accumulate_tool_calls(calls: dict, fragments: list[dict]) -> None:
    for fragment in fragments:
        slot = calls.setdefault(fragment.get("index", 0), {"id": "", "name": "", "arguments": ""})
        if fragment.get("id"):
            slot["id"] = fragment["id"]
        fn = fragment.get("function") or {}
        if fn.get("name"):
            slot["name"] += fn["name"]
        if fn.get("arguments"):
            slot["arguments"] += fn["arguments"]


def last_user_request(chat_id: str) -> str:
    """La richiesta dell'utente per il giudice: solo i suoi messaggi, mai i risultati dei tool."""
    rows = db.rows("SELECT content FROM messages WHERE chat_id=? AND active=1 AND role='user' "
                   "ORDER BY created DESC, rowid DESC LIMIT 2", (chat_id,))
    return "\n\n[messaggio precedente]\n".join(r["content"] for r in rows if r["content"])[:3000]


def _guard_view(g: dict | None) -> dict | None:
    if not g:
        return None
    return {k: g.get(k) for k in ("layer", "verdict", "confidence", "reason", "final", "opinion") if g.get(k) is not None}


async def _turn_model(chat: dict, project: dict | None, opts: dict, run: Run,
                      api_model: tuple[api_endpoints.Endpoint, str] | None,
                      ctx: tools.Ctx) -> AsyncIterator[dict]:
    chat_id = chat["id"]
    state = manager.state.copy() if api_model is None else {}
    if api_model:
        endpoint, model = api_model
        caps = endpoint.capabilities(model)
        native_scope = api_endpoints.native_key(endpoint, model)
        n_ctx = context_limit = caps.context_tokens
        generation = {"stream_options": {"include_usage": True}} if caps.include_usage and endpoint.protocol == "openai" else {}
        effort = opts.get("effort")
        if endpoint.protocol == "ollama" and isinstance(effort, str) and effort.startswith("ollama:"):
            with suppress(json.JSONDecodeError):
                think = json.loads(effort[7:])
                if isinstance(think, (bool, str)) and think in (caps.thinking_values or []):
                    generation["think"] = think
        identity = {"model": f"{model} · {endpoint.name}", "engine": "api", "selection": f"api:{endpoint.id}:{model}"}
    else:
        endpoint = None
        caps = None
        native_scope = None
        model = state.get("served_id") or "local"
        context_limit = state.get("n_ctx")
        n_ctx = context_limit or 8192
        generation = {
            "stream_options": {"include_usage": True}, "timings_per_token": False,
            **sampling(opts), **reasoning_payload(opts, state),
        }
        eid, mid = state.get("engine"), state.get("model_id")
        identity = {"model": state.get("model_name"), "engine": eid, "model_id": mid,
                    "selection": f"local:{eid}:{mid}" if eid and mid else "local"}
    model_tools = caps is None or caps.tools
    groups = (opts.get("tools") or []) if model_tools else []
    if not memory.enabled(opts):
        groups = [group for group in groups if group != "memory"]
    latest = db.row("SELECT id, content, meta FROM messages WHERE chat_id=? AND active=1 AND role='user' "
                    "ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id,)) or {}
    latest_meta = db.jloads((latest or {}).get("meta"), {})
    invoked = latest_meta.get("skill")
    if not model_tools or (invoked and not skills.get_enabled(invoked, project)):
        invoked = None
    mode = opts.get("permission_mode")
    specs = tools.available_specs(groups, mode, project=project, invoked_skill=invoked, planning=ctx.planning)
    if db.row("SELECT 1 FROM remote_worker_jobs WHERE id=?", (chat_id,)):
        specs = [spec for spec in specs if tools.risk_of(spec["function"]["name"]) != "exec"]
    if not memory_private.trusted(api_model):
        specs = [spec for spec in specs if spec["function"]["name"] not in memory_private.TOOLS]
    available = {s["function"]["name"] for s in specs}
    ctx.private_memory = "private_read" in available
    ctx.mcp_bindings = tools.mcp_manager.bindings(available)
    settings = load_settings()
    max_rounds = int(settings["chat"].get("max_tool_rounds", 12))
    request = last_user_request(chat_id)
    memory_scale = min(1.0, max(0.3, (n_ctx or 8192) / 32768))
    reading = "tools" if "memory_read" in available else None
    recalled = (await recall_memory(lambda query, pid: memory.prompt(query, pid, reading=reading, scale=memory_scale,
                                                                     private=ctx.private_memory),
                                    request, (project or {}).get("id"), run)
                if memory.enabled(opts) else Evidence("", []))
    if recalled is None or run.cancel.is_set():
        return
    hits = await attachment_hits(chat_id, latest, run) if latest else []
    if run.cancel.is_set():
        return
    handoff = previous_model(chat_id, identity["selection"])

    def prompt_messages(chat: dict) -> tuple[list[dict], dict[str, int], int]:
        sys = system_prompt(chat, project, opts, tool_names=available, memory_context=recalled.text,
                            project_guidance=run.project_guidance)
        summary = chat.get("summary")
        transcript_messages = history(chat_id, native_scope=native_scope, private=ctx.private_memory)
        if approved_id := latest_meta.get("plan_message_id"):
            transcript_messages = [m for m in transcript_messages if m["id"] != approved_id]
        converted = []
        transcript = to_openai(
            transcript_messages, tool_messages=model_tools,
            vision=caps is None or caps.vision, native=native_scope is not None,
            selection=identity["selection"], available_tools=available, current_user_id=latest.get("id"),
            converted=converted,
        )
        if summary:
            sys += "\n\n" + SUMMARY_HISTORY_RULE
        if converted:
            sys += "\n\n" + TOOL_HISTORY_RULE
        msgs = [{"role": "system", "content": sys}]
        if summary:
            msgs.append({"role": "user", "content": "Riassunto della cronologia (riferimento):\n" + summary})
        memory_tokens = len(recalled.text) // 3
        parts = {"instructions": estimate_message_tokens(msgs[0]) - memory_tokens, "memory": memory_tokens,
                 "summary": estimate_message_tokens(msgs[1]) if summary else 0,
                 "history": 0, "tool_results": 0, "tools": tools_estimate, "attachments": 0}
        for message in transcript:
            key = "tool_results" if message["role"] == "tool" else "history"
            parts[key] += estimate_message_tokens(message)
        if converted:
            reference_tokens = sum(estimate_message_tokens(message) for message in converted)
            parts["history"] -= reference_tokens
            parts["tool_results"] += reference_tokens
        return msgs + transcript, parts, len(converted)

    async def compact_event():
        yield await compact(chat_id, api_model=api_model)

    tools_estimate = len(json.dumps(specs, ensure_ascii=False)) // 3 if specs else 0
    threshold = float(settings["chat"].get("compaction_threshold", 0.75))
    compact_unavailable = False
    draft_steps: list[str] = []
    for _round in range(max_rounds):
        chat = db.row("SELECT * FROM chats WHERE id=?", (chat_id,)) or chat
        msgs, parts, converted_tools = prompt_messages(chat)
        est = sum(parts.values())
        if not compact_unavailable and n_ctx and est > n_ctx * threshold:
            yield {"type": "status", "text": "Compattazione del contesto…"}
            try:
                async with aclosing(until_stopped(compact_event(), run)) as events:
                    summary = await anext(events, None)
            except Exception:
                compact_unavailable = True
                yield {"type": "context_warning", "text": "Compattazione non riuscita. Lumen prova a usare il contesto attuale."}
            else:
                if summary:
                    compacted = db.rows("SELECT id FROM messages WHERE chat_id=? AND active=1 AND compacted=1", (chat_id,))
                    yield {"type": "compaction", "summary": summary, "ids": [m["id"] for m in compacted]}
                    msgs, parts, converted_tools = prompt_messages({**chat, "summary": summary})
                    est = sum(parts.values())
                    if latest:
                        hits = await attachment_hits(chat_id, latest, run)
            if run.cancel.is_set():
                return
            yield {"type": "status", "text": ""}

        attachment_budget = attachment_context.MAX_CONTEXT_BYTES
        if n_ctx:
            output = generation.get("max_tokens")
            output_reserve = min(n_ctx // 3, max(n_ctx // 8, output if isinstance(output, int) else 0))
            free_tokens = n_ctx - est - output_reserve - max(64, n_ctx // 20)
            attachment_budget = min(attachment_budget, free_tokens * 2)
        excerpts = attachment_context.render(hits, attachment_budget)
        if excerpts.text:
            parts["attachments"] = add_attachment_context(msgs, excerpts.text)
        elif hits and _round == 0:
            yield {"type": "context_warning", "text": "Il contesto disponibile è troppo piccolo per includere gli estratti degli allegati."}

        payload: dict[str, Any] = {
            "model": model, "messages": msgs, "stream": True, **generation,
        }
        if specs:
            payload["tools"] = specs

        context = {"model": identity["model"] or model, "selection": identity["selection"],
                   "limit": context_limit or None, "round": _round + 1, "parts": parts, "estimated_input": sum(parts.values())}
        if handoff:
            context["previous_model"] = handoff["model"]
        if converted_tools:
            context["history_tool_references"] = converted_tools
        yield {"type": "context_usage", "context": context}

        text, reasoning, calls, stats = "", "", {}, {}
        native_parts = []
        t0, first = time.time(), None
        response = api_endpoints.stream(endpoint, payload) if endpoint else stream_local(payload, run)
        async with aclosing(until_stopped(response, run)) as events:
            async for chunk in events:
                update_stream_stats(stats, chunk)
                if native_scope and chunk.get("native_parts"):
                    native_parts = chunk["native_parts"]
                for ch in chunk.get("choices") or []:
                    d = ch.get("delta") or {}
                    r = d.get("reasoning_content") or d.get("reasoning")
                    if r:
                        first = first or time.time()
                        reasoning += r
                        yield {"type": "reasoning", "text": r}
                    delta_text = d.get("content") or d.get("refusal")
                    if delta_text:
                        first = first or time.time()
                        text += delta_text
                        yield {"type": "token", "text": delta_text}
                    accumulate_tool_calls(calls, d.get("tool_calls") or [])
        tool_calls = [c for c in calls.values() if c["name"]] if model_tools else []
        if run.cancel.is_set() and not (text or reasoning):
            return
        for i, tc in enumerate(tool_calls):
            tc["id"] = tc["id"] or f"call_{db.new_id()}_{i}"
        input_tokens, output_tokens = stream_token_counts(stats)
        meta = {"stats": {
            "tps": stats.get("predicted_per_second"), "prompt_tps": stats.get("prompt_per_second"),
            "tokens": stats.get("predicted_n") or output_tokens,
            "prompt_tokens": input_tokens,
            "ttft": round(first - t0, 2) if first else None, "n_ctx": n_ctx,
        }, **identity, "context": context}
        if excerpts.sources or recalled.sources:
            meta["sources"] = excerpts.sources + recalled.sources
        if run.cancel.is_set():
            meta["interrupted"] = True
        complete = not run.cancel.is_set() and not tool_calls and bool(text.strip())
        if ctx.planning and complete:
            if any(step not in text for step in draft_steps):
                listing = "\n".join(f"{i}. {step}" for i, step in enumerate(draft_steps, start=1))
                text = f"{text.rstrip()}\n\n### Passi proposti\n\n{listing}"
            meta["plan_candidate"] = plan_scope(chat_id, project, root=ctx.root)
        provider_data = None
        if native_parts and not run.cancel.is_set():
            provider_data = {"scope": native_scope, "parts": native_parts, "calls": [tc["id"] for tc in tool_calls]}
        am = save_message(chat_id, "assistant", text, reasoning=reasoning, tool_calls=tool_calls or None,
                          meta=meta, provider_data=provider_data, run=run,
                          completed=complete)
        yield {"type": "assistant_saved", "message": message_out(am), "completed": not run.cancel.is_set()}
        if run.cancel.is_set() or not tool_calls:
            return

        for tc in tool_calls:
            if run.cancel.is_set():
                return
            args = tools.parse_args(tc["arguments"])
            enabled = tc["name"] in available
            if enabled and tc["name"] in ("read_skill_file", "copy_skill_file") and "skills" not in groups:
                enabled = args.get("name") == invoked
            label = tools.label_for(tc["name"]) if enabled else tc["name"]
            dec = tools.decision(tc["name"], mode) if enabled else "deny"
            deletion = None
            denied_reason = ""
            if dec != "deny":
                try:
                    tools.check_access(tc["name"], args, ctx)
                    if tc["name"] == "delete_file":
                        deletion = tools.plan_delete(ctx, args.get("path", ""))
                except (OSError, ValueError, RuntimeError) as e:
                    dec, denied_reason = "deny", str(e)
            browser_reason = ""
            browser_policy_ask = False
            browser_target = None
            if dec != "deny" and tc["name"].startswith("browser_"):
                # Il bersaglio si fissa adesso, alla richiesta: approvazione ed esecuzione valgono solo per questo
                # elemento, in questa pagina e in questa scheda (vedi native_engine / browser.Browser.bind_target).
                try:
                    browser_target = await browser_engine.bind_target(tc["name"], args)
                except browser_policy.TargetGone as e:
                    dec, denied_reason = "deny", str(e)
                except Exception as e:  # noqa: BLE001
                    dec, denied_reason = "deny", f"Browser non raggiungibile: {e}"
            if dec != "deny" and tc["name"].startswith("browser_"):
                verdict, browser_reason = browser_policy.evaluate(
                    tc["name"], args, (browser_target or {}).get("element") or browser_engine.element(args.get("ref")),
                    mode or load_settings()["permissions"].get("mode"))
                combined = browser_policy.combine(dec, verdict)
                browser_policy_ask = verdict == "ask"
                if combined == "deny":
                    denied_reason = browser_reason
                dec = combined
            private_web = tc["name"] == "fetch_url" and web_tools.private_target(str(args.get("url", "")))
            if private_web and dec in ("allow", "smart"):
                perms = load_settings()["permissions"]
                grant = perms.get("tools", {}).get("fetch_url") == "allow" or (mode or perms.get("mode")) == "full"
                if not grant:
                    dec = "ask"
            yield {"type": "tool_start", "id": tc["id"], "name": tc["name"], "label": label, "args": args}
            gres = None
            single_approval = tools.single_approval(tc["name"]) or browser_policy_ask
            shadow = dec == "ask" and not single_approval and guard.settings().get("shadow")
            if dec == "smart" or shadow:
                yield {"type": "status", "text": "Controllo dei permessi…"}
                spec = tools.TOOLS.get(tc["name"])
                gres = await guard.decide(chat_id, request, tc["name"], args, tools.risk_of(tc["name"]),
                                          spec.description if spec else tools.label_for(tc["name"]), ctx.root,
                                          shadow=bool(shadow))
                yield {"type": "status", "text": ""}
                if dec == "smart":
                    dec = gres["final"]
            if run.cancel.is_set():
                return
            if dec == "ask":
                fut = asyncio.get_running_loop().create_future()
                aid = f"approval_{db.new_id()}"
                run.approvals[aid] = fut
                if single_approval:
                    run.single_approvals.add(aid)
                is_browser = tc["name"].startswith("browser_")
                timed_out = False
                decayed = ""
                try:
                    event = {"type": "approval", "id": aid, "name": tc["name"], "label": label,
                             "args": {"path": str(deletion.path)} if deletion else args,
                             "guard": _guard_view(gres), "single_use": single_approval}
                    if is_browser:
                        event.update(surface="browser", reason=browser_reason,
                                     expires=time.time() + BROWSER_APPROVAL_TIMEOUT)
                    yield event
                    if is_browser:
                        # Mentre la richiesta aspetta, il bersaglio è sorvegliato: cambio di scheda o di pagina,
                        # elemento cambiato, input dell'utente o Stop la fanno decadere (nessun input inviato).
                        watcher = (asyncio.ensure_future(_target_engine(browser_target).watch(browser_target))
                                   if browser_target else None)
                        try:
                            waiting = {fut} | ({watcher} if watcher else set())
                            done, _ = await asyncio.wait(waiting, timeout=BROWSER_APPROVAL_TIMEOUT,
                                                         return_when=asyncio.FIRST_COMPLETED)
                        finally:
                            if watcher and not watcher.done():
                                watcher.cancel()
                        if fut in done:
                            answer = fut.result()
                        elif watcher in done and not watcher.cancelled() and watcher.exception() is None:
                            answer, decayed = "deny", watcher.result()
                            denied_reason = (f"Azione decaduta prima dell'approvazione: {decayed}. Nessun input è stato "
                                             "inviato. Rileggi la pagina (browser_snapshot) prima di riprovare.")
                        else:
                            answer, timed_out = "deny", True
                            denied_reason = "Richiesta scaduta senza risposta: chiedi all'utente se riprovare."
                    else:
                        answer = await fut
                finally:
                    run.approvals.pop(aid, None)
                    run.single_approvals.discard(aid)
                yield {"type": "approval_closed", "id": aid, **({"reason": "timeout"} if timed_out else {}),
                       **({"reason": "decaduta", "detail": decayed} if decayed else {})}
                if run.cancel.is_set() and single_approval:
                    return
                if gres:
                    guard.record_user(gres["id"], answer)
                if answer == "always":
                    perms = load_settings()["permissions"]
                    perms.setdefault("tools", {})[tc["name"]] = "allow"
                    save_settings({"permissions": perms})
                dec = "deny" if answer == "deny" else "allow"
            started = time.time()
            images = []
            sources = []
            artifacts = []
            source_context = {}
            if tc["name"] == "ask_user" and dec == "allow":
                try:
                    form = clarifications.Questions.model_validate(args)
                except ValidationError as e:
                    status = "error"
                    result = "Domanda non valida. " + e.errors(include_url=False)[0]["msg"]
                else:
                    if run.cancel.is_set():
                        return
                    pending = clarifications.Pending(
                        f"input_{db.new_id()}", tc["id"], form.questions, asyncio.get_running_loop().create_future(),
                    )
                    run.pending_input = pending
                    try:
                        yield pending.event()
                        saved_reply = await pending.saved_reply
                    finally:
                        run.pending_input = None
                    yield {"type": "input_closed", "id": pending.id}
                    if saved_reply is not None:
                        yield {"type": "tool_result", "message": saved_reply}
                    if run.cancel.is_set() or saved_reply is None:
                        return
                    continue
            elif dec == "deny":
                result = denied_reason or ("L'utente ha negato l'esecuzione di questo tool." if enabled
                                           else "Questo strumento non è disponibile per il turno.")
                status = "denied"
            else:
                try:
                    ctx.allow_private_web = private_web and dec == "allow"
                    ctx.browser_target = browser_target
                    execution = (tools.execute(tc["name"], args, ctx, approved_delete=deletion) if deletion
                                 else tools.execute(tc["name"], args, ctx))
                    timeout = image_generation.TIMEOUT + 60 if tc["name"] == "generate_image" else 240
                    result = await execution if deletion else await asyncio.wait_for(execution, timeout=timeout)
                    if run.cancel.is_set() and tc["name"] == "read_file":
                        return
                    if isinstance(result, tools.ToolImage):
                        images = [result.image]
                        result = result.text
                    if isinstance(result, Evidence):
                        sources = result.sources
                        artifacts = result.artifacts
                        source_context = result.source_context
                        result = result.text
                    status = "ok"
                except browser_policy.TargetGone as e:
                    result, status = str(e), "denied"
                except PermissionError as e:
                    result, status = str(e), "denied"
                except asyncio.TimeoutError:
                    if not tc["name"].startswith("browser_"):
                        result, status = "Errore: tempo scaduto.", "error"
                    else:
                        result, status = ("Esito incerto: l'azione nel browser non ha risposto in tempo. Non ripeterla: "
                                          "guarda la pagina (browser_snapshot) per capire cosa è successo."), "error"
                except InterruptedError as e:
                    if run.cancel.is_set():
                        return
                    result, status = f"Errore: {e}", "error"
                except Exception as e:  # noqa: BLE001
                    result, status = f"Errore: {e}", "error"
                finally:
                    ctx.browser_target = None
            tm = save_message(chat_id, "tool", result, tool_call_id=tc["id"], name=tc["name"],
                              meta={"args": args, "status": status, "label": label,
                                    "duration": round(time.time() - started, 2),
                                    **({"sources": sources} if sources else {}),
                                    **({"artifacts": artifacts} if artifacts else {}),
                                    **({"source_context": source_context} if source_context else {}),
                                    **({"images": images} if images else {}),
                                    **({"guard": _guard_view(gres)} if gres else {})})
            yield {"type": "tool_result", "message": message_out(tm)}
            if tc["name"] == "update_plan" and status == "ok":
                items = tools.normalize_plan(args.get("items"))
                if ctx.planning:
                    draft_steps = [item["content"] for item in items if item["status"] != "completed"]
                yield {"type": "plan", "items": items}
            if tc["name"].startswith("browser_"):
                yield {"type": "browser"}
    yield {"type": "status", "text": "Limite di passaggi tool raggiunto."}


async def _turn_cli(chat: dict, project: dict | None, model: str, opts: dict,
                    run: Run) -> AsyncIterator[dict]:
    _, pid, *rest = model.split(":")
    pid = cli_providers.ALIASES.get(pid, pid)
    choice = (opts.get("cli") or {}).get(pid) or {}
    sub_model = choice.get("model") or (rest[0] if rest else "")
    effort = choice.get("effort") or ""
    settings = load_settings()
    permission = opts.get("permission_mode") or settings["permissions"].get("mode", "ask")
    interactive = pid == "codex" and permission == "ask" and settings["cli"]["codex_approvals_in_chat"] is True
    cwd = tools.Ctx(chat["id"], project).root.resolve()
    msgs = history(chat["id"])
    if not msgs or msgs[-1]["role"] != "user":
        raise ValueError("Manca un messaggio utente da inviare.")
    current = msgs[-1]
    stable_memory, turn_memory, memory_revision = Evidence("", []), Evidence("", []), "memory-off"
    memory_mode = ("read" if opts.get("planning") is True else "write") if memory.enabled(opts) else None
    if memory.enabled(opts):
        recalled = await recall_memory(memory.cli_context, current["content"], (project or {}).get("id"), run)
        if recalled is None:
            return
        stable_memory, turn_memory, memory_revision = recalled
    sys = system_prompt(chat, project, opts, include_time=False, memory_context=stable_memory.text,
                        project_guidance=run.project_guidance)
    signature_parts = [sub_model, effort, permission, str(cwd.resolve()), sys, chat.get("summary"), memory_revision, memory_mode]
    if interactive:
        signature_parts.append("app-server")
    signature = hashlib.sha256(json.dumps(signature_parts, ensure_ascii=False).encode()).hexdigest()
    meta = db.jloads(chat.get("meta"), {})
    key = f"session_{pid}"
    saved = meta.get(key)
    session = None
    if isinstance(saved, dict) and len(msgs) >= 2:
        if saved.get("through") == msgs[-2]["id"] and saved.get("signature") == signature:
            session = saved.get("id")
    current_prompt = user_text(current)
    images = current["meta"].get("images") or []
    if images:
        current_prompt += f"\n\n(L'utente ha allegato {len(images)} immagini, non inoltrabili alla CLI.)"
    hits = await attachment_hits(chat["id"], current, run)
    if run.cancel.is_set():
        return
    sent_sources: list[dict] = []
    prior_messages = [message for message in msgs[:-1] if message["id"] != current["meta"].get("plan_message_id")]
    previous_tools = sum(message["role"] == "tool" for message in prior_messages)

    def with_attachments(prompt: str, *, fresh: bool = False) -> str:
        nonlocal sent_sources
        sent_sources = list(stable_memory.sources) if fresh else []
        if turn_memory.text and len(prompt) + len(turn_memory.text) + 2 <= CLI_HANDOFF_CHARS:
            prompt += "\n\n" + turn_memory.text
            sent_sources.extend(turn_memory.sources)
        evidence = attachment_context.render(hits, min(attachment_context.MAX_CONTEXT_BYTES,
                                                       CLI_HANDOFF_CHARS - len(prompt) - 2))
        sent_sources.extend(evidence.sources)
        return prompt + "\n\n" + evidence.text if evidence.text else prompt

    def full_prompt() -> str:
        context = f"<contesto>\n{sys}\n</contesto>\n\n"
        previous = list(transcript(prior_messages))
        if previous or chat.get("summary"):
            context += (SUMMARY_HISTORY_RULE + ("\n" + TOOL_HISTORY_RULE if previous_tools else "")
                        + "\nCronologia precedente (riferimento):\n"
                        + json.dumps({"riassunto": chat.get("summary") or "", "messaggi": previous}, ensure_ascii=False)
                        + "\n\nNuova richiesta:\n")
        prompt = context + current_prompt
        if len(prompt) > CLI_HANDOFF_CHARS:
            raise ValueError("Il contesto da passare alla CLI è troppo lungo. Apri Gestisci contesto e compatta con un modello locale o API.")
        return with_attachments(prompt, fresh=True)

    prompt = with_attachments(current_prompt) if session else full_prompt()
    model_label = (sub_model or cli_providers.PROVIDERS[pid]["name"]) + (f" · {effort}" if effort else "")
    context = {"model": model_label, "selection": model, "cli": True,
               "handoff_chars": len(prompt), "session_reused": bool(session)}
    if handoff := previous_model(chat["id"], model):
        context["previous_model"] = handoff["model"]
    if not session and previous_tools:
        context["history_tool_references"] = previous_tools

    def fallback_prompt() -> str:
        text = full_prompt()
        context.update(handoff_chars=len(text), session_reused=False)
        if previous_tools:
            context["history_tool_references"] = previous_tools
        return text

    published_context = context.copy()
    yield {"type": "context_usage", "context": published_context}
    text, reasoning, tool_log = "", "", []
    session_id, completed, failed = session, False, False
    t0 = time.time()
    if interactive:
        events = cli_providers.stream_interactive_codex(prompt, sub_model, session, cwd, effort, fallback_prompt, run.cancel,
                                                        memory_mode)
    else:
        events = cli_providers.stream(pid, prompt, sub_model, session, cwd, effort, permission, memory_mode)
    if session:
        # La sessione potrebbe avanzare anche se il client si disconnette durante il turno.
        fresh = db.jloads((db.row("SELECT meta FROM chats WHERE id=?", (chat["id"],)) or {}).get("meta"), {})
        fresh.pop(key, None)
        db.execute("UPDATE chats SET meta=? WHERE id=?", (json.dumps(fresh), chat["id"]))
    approvals: set[str] = set()
    try:
        async with aclosing(until_stopped(events, run)) as active:
            async for ev in active:
                kind = ev["type"]
                if kind == "proc":
                    run.proc = ev["proc"]
                elif kind == "token":
                    text += ev["text"]
                    yield ev
                elif kind == "reasoning":
                    reasoning += ev["text"]
                    yield ev
                elif kind == "tool":
                    step = {"name": ev["name"], "args": ev["args"]}
                    if "status" in ev:
                        step["status"] = {"failed": "error", "declined": "denied"}.get(ev["status"], "ok")
                    tool_log.append(step)
                    yield {"type": "cli_tool", **step}
                elif kind == "session":
                    session_id = ev["id"]
                    if context != published_context:
                        published_context = context.copy()
                        yield {"type": "context_usage", "context": published_context}
                elif kind == "plan":
                    items = tools.normalize_plan(ev["items"])
                    tools.save_plan(chat["id"], items)
                    yield {"type": "plan", "items": items}
                elif kind == "status":
                    yield ev
                elif kind == "native_approval":
                    aid = ev["id"]
                    run.approvals[aid] = ev["decision"]
                    approvals.add(aid)
                    run.single_approvals.add(aid)
                    yield {**{k: ev[k] for k in ("id", "name", "label", "args")},
                           "type": "approval", "single_use": True, "provider": "codex"}
                elif kind == "approval_closed":
                    aid = ev["id"]
                    run.approvals.pop(aid, None)
                    approvals.discard(aid)
                    run.single_approvals.discard(aid)
                    yield ev
                elif kind == "error":
                    failed = True
                    yield ev
                elif kind == "done":
                    completed = ev["ok"]
    finally:
        for aid in approvals:
            run.approvals.pop(aid, None)
            run.single_approvals.discard(aid)
    if not (text or reasoning or tool_log or completed):
        return
    am = save_message(chat["id"], "assistant", text, reasoning=reasoning, run=run,
                      completed=completed and not failed and not run.cancel.is_set() and bool(text.strip()),
                      meta={"provider": pid, "effort": effort,
                            "model": model_label, "context": context,
                            **({"sources": sent_sources} if sent_sources else {}),
                            "cli_tools": tool_log, "stats": {"duration": round(time.time() - t0, 1)}})
    if session_id and completed and not failed and not run.cancel.is_set():
        fresh = db.jloads((db.row("SELECT meta FROM chats WHERE id=?", (chat["id"],)) or {}).get("meta"), {})
        fresh[key] = {"id": session_id, "through": am["id"], "signature": signature}
        db.execute("UPDATE chats SET meta=? WHERE id=?", (json.dumps(fresh), chat["id"]))
    yield {"type": "assistant_saved", "message": message_out(am), "completed": completed and not failed}
