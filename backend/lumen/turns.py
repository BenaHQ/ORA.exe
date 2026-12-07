"""Turni in background e sottoscrizioni SSE scollegabili."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing

from pydantic import BaseModel, Field

from . import chat, db, folder_access, turn_journal, versions


MAX_EVENTS = 128
MAX_QUEUE = 16
QUEUE_PREVIEW_LIMIT = 400
PREVIEW_LIMIT = 12_000
ACTIVITY_EVENTS = {"approval", "approval_closed", "input_requested", "input_closed", "queue", "title", "turn_started"}
log = logging.getLogger(__name__)


class TurnRequest(BaseModel):
    content: str = ""
    images: list[str] = Field(default_factory=list)
    options: dict = Field(default_factory=dict)
    attachments: list[dict] = Field(default_factory=list)
    enqueue: bool = False
    revision: versions.RevisionRequest | None = None
    plan_message_id: str | None = Field(default=None, min_length=1, max_length=80)


class ResumeRequest(BaseModel):
    options: dict | None = None


class QueueEdit(BaseModel):
    content: str
    version: str = Field(pattern=r"^[0-9a-f]{64}$")


def new_live() -> dict:
    return {"text": "", "reasoning": "", "tools": [], "cliTools": [], "approval": None, "input": None, "status": "", "context": None}


class Job:
    def __init__(self, cid: str, *, revising: bool = False, planning: bool = False) -> None:
        self.cid = cid
        self.queue: deque[tuple[str, TurnRequest]] = deque()
        self.events: deque[dict] = deque(maxlen=MAX_EVENTS)
        self.revision = 0
        self.changed = asyncio.Event()
        self.finished = False
        self.live = new_live()
        self.error = ""
        self.revising = revising
        self.planning = planning
        self.revision_failed = ""
        self.task: asyncio.Task | None = None
        self.suspending = False

    def queue_state(self) -> dict:
        items = []
        if not self.finished:
            for request_id, payload in self.queue:
                text = payload.content.strip()
                items.append({
                    "id": request_id, "preview": text[:QUEUE_PREVIEW_LIMIT].rstrip() + "…" if len(text) > QUEUE_PREVIEW_LIMIT else text,
                    "attachments": len(payload.attachments) + len(payload.images),
                    "planning": payload.options.get("planning") is True,
                })
        return {"queued": len(items), "queue_items": items}

    def publish(self, event: dict) -> None:
        kind = event["type"]
        if kind == "token":
            self.live["text"] += event["text"]
            self.live["status"] = ""
        elif kind == "reasoning":
            self.live["reasoning"] += event["text"]
        elif kind == "assistant_saved":
            self.live.update(text="", reasoning="", cliTools=[], context=None)
        elif kind == "context_usage":
            self.live["context"] = event["context"]
        elif kind == "tool_start":
            self.live["tools"] = [*self.live["tools"], {k: event[k] for k in ("id", "name", "label", "args")}]
        elif kind == "approval":
            self.live["approval"] = event
        elif kind == "approval_closed":
            self.live["approval"] = None
        elif kind == "input_requested":
            self.live["input"] = event
            self.live["status"] = ""
        elif kind == "input_closed":
            self.live["input"] = None
        elif kind == "tool_result":
            self.live["tools"] = [item for item in self.live["tools"] if item["id"] != event["message"]["tool_call_id"]]
        elif kind == "cli_tool":
            self.live["cliTools"] = [*self.live["cliTools"],
                                     {"name": event["name"], "args": event["args"], "status": event.get("status", "ok")}]
        elif kind == "status":
            self.live["status"] = event["text"]
        elif kind == "error":
            self.error = event["text"]
            self.live["status"] = ""
        elif kind == "turn_started":
            self.live = new_live()
            self.error = ""
        self.events.append(event)
        self.revision += 1
        self.changed.set()
        self.changed = asyncio.Event()
        if kind in ACTIVITY_EVENTS:
            activity_changed()

    def save_error(self) -> None:
        row = db.row("SELECT meta FROM chats WHERE id=?", (self.cid,))
        if row is None:
            return
        meta = db.jloads(row["meta"], {})
        previous = (meta.pop("turn_error", ""), meta.pop("turn_revision_failed", ""))
        if self.error:
            meta["turn_error"] = self.error
        if self.revision_failed:
            meta["turn_revision_failed"] = self.revision_failed
        if previous != (self.error, self.revision_failed):
            db.execute("UPDATE chats SET meta=? WHERE id=?", (json.dumps(meta), self.cid))

    def publish_history(self) -> None:
        row = db.row("SELECT meta FROM chats WHERE id=?", (self.cid,))
        self.publish({
            "type": "history_changed", "messages": chat.active_messages(self.cid),
            "plan": db.jloads(row["meta"], {}).get("plan", []),
            "revision_failed": self.revision_failed,
        })

    async def run_one(self, run: chat.Run, payload: TurnRequest) -> None:
        vid = None
        complete = False
        next_checkpoint = 0.0
        preview_full = False
        try:
            if payload.revision:
                vid = versions.stage(self.cid, payload.revision)
                self.publish_history()
            async with aclosing(chat.run_turn(self.cid, payload.content, payload.images, payload.options,
                                              payload.attachments, reserved=run,
                                              plan_message_id=payload.plan_message_id)) as events:
                async for event in events:
                    if event["type"] != "end":
                        self.publish(event)
                    if run.request_id and event["type"] == "token" and not preview_full and time.monotonic() >= next_checkpoint:
                        text = self.live["text"]
                        turn_journal.preview(run.request_id, text[:PREVIEW_LIMIT])
                        preview_full = len(text) >= PREVIEW_LIMIT
                        next_checkpoint = time.monotonic() + 1
                    if event["type"] == "assistant_saved":
                        next_checkpoint = 0.0
                        preview_full = False
                        message = event["message"]
                        complete = event.get("completed", True) and not message["tool_calls"] and bool(message["content"].strip())
            complete = complete and not run.cancel.is_set() and not self.error
        except BaseException:
            complete = False
            raise
        finally:
            if vid:
                versions.finish(vid, success=complete, request_id=run.request_id)
                if not complete:
                    self.revision_failed = payload.revision.kind
                    if not self.error:
                        reason = "Tentativo interrotto." if run.cancel.is_set() else "Il modello non ha completato una risposta."
                        self.publish({"type": "error", "text": reason})
                    self.publish_history()

    async def work(self, run: chat.Run, request_id: str, payload: TurnRequest) -> None:
        try:
            while not self.suspending:
                run.request_id, run.revising = request_id, bool(payload.revision)
                self.planning = payload.options.get("planning") is True
                turn_journal.start(request_id)
                self.publish({"type": "turn_started", **self.queue_state()})
                self.save_error()
                await self.run_one(run, payload)
                self.save_error()
                if self.suspending:
                    break
                keep_draft = bool(self.error and not payload.revision
                                  and (payload.content or payload.images or payload.attachments or payload.plan_message_id))
                turn_journal.finished(request_id, keep_draft=keep_draft)
                if not self.queue:
                    break
                request_id, payload = self.queue.popleft()
                run = chat.Run()
                chat.RUNS[self.cid] = run
        except Exception:
            log.exception("Errore nel turno in background della chat %s", self.cid)
            self.publish({"type": "error", "text": "Il turno in background è terminato con un errore interno."})
            self.save_error()
        finally:
            chat.stop(self.cid)
            chat.RUNS.pop(self.cid, None)
            JOBS.pop(self.cid, None)
            activity_changed()
            self.finished = True
            try:
                if not self.suspending:
                    turn_journal.recover(self.cid)
                self.publish({"type": "recovery_changed", "recovered": turn_journal.entries(self.cid)})
            finally:
                self.publish({"type": "end"})

    async def listen(self, load_state: Callable[[], dict], *, snapshot: bool) -> AsyncIterator[dict]:
        cursor = 0
        while True:
            oldest = self.revision - len(self.events)
            if snapshot or cursor < oldest:
                cursor = self.revision
                snapshot = False
                yield {
                    "type": "snapshot", **load_state(), "running": not self.finished,
                    "live": self.live.copy() if not self.finished else None,
                    "error": self.error, **self.queue_state(),
                    "revising": self.revising and not self.finished, "revision_failed": self.revision_failed,
                }
                if self.finished and cursor == self.revision:
                    yield {"type": "end"}
                    return
            elif cursor < self.revision:
                event = self.events[cursor - oldest]
                cursor += 1
                yield event
            elif self.finished:
                return
            else:
                await self.changed.wait()


JOBS: dict[str, Job] = {}
_activity_listeners: set[asyncio.Event] = set()


def activity_changed() -> None:
    for changed in _activity_listeners:
        changed.set()


def active_activity() -> list[dict]:
    if not JOBS:
        return []
    ids = tuple(JOBS)
    placeholders = ",".join("?" for _ in ids)
    rows = db.rows(f"""SELECT c.id, c.title, p.name AS project
                      FROM chats c LEFT JOIN projects p ON p.id=c.project_id
                      WHERE c.id IN ({placeholders}) ORDER BY c.updated DESC, c.id""", ids)
    for row in rows:
        job = JOBS[row["id"]]
        row["status"] = "approval" if job.live["approval"] else "input" if job.live["input"] else "running"
        row["queued"] = len(job.queue)
    return rows


async def listen_activity() -> AsyncIterator[list[dict]]:
    changed = asyncio.Event()
    _activity_listeners.add(changed)
    previous = None
    try:
        while True:
            changed.clear()
            current = active_activity()
            if current != previous:
                previous = current
                yield current
            await changed.wait()
    finally:
        _activity_listeners.discard(changed)


def _queued_request(cid: str, request_id: str) -> tuple[Job, int, TurnRequest]:
    job = JOBS.get(cid)
    if job is not None and not job.suspending:
        for index, (pending_id, payload) in enumerate(job.queue):
            if pending_id == request_id:
                return job, index, payload
    raise LookupError("Il messaggio non è più in coda.")


def _content_version(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def read_queued(cid: str, request_id: str) -> dict:
    _, _, payload = _queued_request(cid, request_id)
    return {"content": payload.content, "version": _content_version(payload.content)}


def edit_queued(cid: str, request_id: str, body: QueueEdit) -> None:
    job, index, payload = _queued_request(cid, request_id)
    if body.version != _content_version(payload.content):
        raise chat.BusyChat("Il testo è stato modificato in un’altra finestra. Ricaricalo prima di salvare.")
    if not (body.content.strip() or payload.attachments or payload.images):
        raise ValueError("Il messaggio è vuoto.")
    turn_journal.edit_queued(cid, request_id, body.content)
    job.queue[index] = (request_id, payload.model_copy(update={"content": body.content}))
    job.publish({"type": "queue", **job.queue_state()})


def discard_queued(cid: str, request_id: str) -> None:
    job, index, _ = _queued_request(cid, request_id)
    turn_journal.discard(cid, request_id, queued=True)
    del job.queue[index]
    job.publish({"type": "queue", **job.queue_state()})


def submit(cid: str, payload: TurnRequest, *, allow_queue: bool, replaces: str | None = None) -> tuple[Job, bool]:
    model = payload.options.get("model")
    planning = payload.options.get("planning", False)
    if type(planning) is not bool:
        raise ValueError("Il valore della modalità Piano deve essere booleano.")
    chat.check_planning_model(model, payload.options)
    if isinstance(model, str) and model.startswith("cli:"):
        project = db.row("SELECT p.folder_policy FROM projects p JOIN chats c ON c.project_id=p.id WHERE c.id=?", (cid,))
        folder_access.check_model(model, project)
    job = JOBS.get(cid)
    if payload.plan_message_id:
        if payload.enqueue or payload.revision or planning or payload.content or payload.images or payload.attachments:
            raise ValueError("Conferma il piano in un turno di esecuzione separato.")
        if chat.busy(cid):
            raise chat.BusyChat("Attendi la fine del turno in corso prima di eseguire il piano.")
        row = db.row("SELECT project_id FROM chats WHERE id=?", (cid,))
        if row is None:
            raise LookupError("Chat non trovata")
        project = db.row("SELECT * FROM projects WHERE id=?", (row["project_id"],)) if row["project_id"] else None
        chat.approved_proposal(cid, payload.plan_message_id, project)
        if any(item["plan_message_id"] == payload.plan_message_id and not item["user_message_id"]
               and item["id"] != replaces for item in turn_journal.entries(cid)):
            raise chat.BusyChat("Per eseguire il piano usa la voce corrispondente in Richieste recuperate.")
    if job is not None and allow_queue and payload.enqueue and not job.revising and not payload.revision:
        if len(job.queue) >= MAX_QUEUE:
            raise chat.BusyChat("La coda della chat è piena.")
        last_planning = job.queue[-1][1].options.get("planning") is True if job.queue else job.planning
        if last_planning and not planning:
            raise chat.BusyChat("Attendi la fine della pianificazione prima di inviare un turno di esecuzione.")
        request_id = turn_journal.accept(cid, payload.model_dump_json())
        job.queue.append((request_id, payload))
        job.publish({"type": "queue", **job.queue_state()})
        return job, True
    if payload.revision and not chat.busy(cid):
        anchor = versions.target(cid, payload.revision)
        if payload.revision.kind == "edit":
            meta = db.jloads(anchor["meta"], {})
            payload.images = meta.get("images") or []
            payload.attachments = [a for a in meta.get("attachments") or [] if a.get("how") == "allegato"]
            if not (payload.content.strip() or payload.images or payload.attachments):
                raise ValueError("Il messaggio modificato è vuoto.")
        else:
            payload.content, payload.images, payload.attachments = "", [], []
    run = chat.reserve_run(cid)
    try:
        request_id = turn_journal.accept(cid, payload.model_dump_json(), replaces=replaces, revision=bool(payload.revision))
    except Exception:
        chat.RUNS.pop(cid, None)
        raise
    job = Job(cid, revising=bool(payload.revision), planning=planning)
    JOBS[cid] = job
    activity_changed()
    job.task = asyncio.create_task(job.work(run, request_id, payload))
    return job, False


def resume(cid: str, request_id: str, body: ResumeRequest) -> None:
    saved = turn_journal.entry(cid, request_id)
    payload = TurnRequest.model_validate_json(saved["payload"])
    planning = payload.options.get("planning") is True
    if payload.revision and saved["context_tail"] != turn_journal.active_tail(cid):
        raise chat.BusyChat("La cronologia è cambiata. Puoi consultare o rimuovere questa richiesta.")
    if saved["user_message_id"] and not payload.revision:
        if saved["user_message_id"] != turn_journal.latest_user(cid):
            raise chat.BusyChat("La cronologia è cambiata. Puoi consultare o rimuovere questa richiesta.")
        payload = TurnRequest(
            content="Riprendi la richiesta interrotta. Usa i risultati già salvati e verifica lo stato prima "
                    "di ripetere operazioni che potrebbero aver modificato file o servizi.",
            options=payload.options,
        )
    if body.options is not None:
        payload.options = {**body.options, "planning": planning or (
            body.options.get("planning") is True and not payload.plan_message_id
        )}
    submit(cid, payload, allow_queue=False, replaces=request_id)


async def shutdown() -> None:
    tasks = []
    for cid, job in list(JOBS.items()):
        job.suspending = True
        chat.stop(cid)
        if job.task is not None:
            tasks.append(job.task)
    if tasks:
        _, pending = await asyncio.wait(tasks, timeout=3)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    turn_journal.recover()
