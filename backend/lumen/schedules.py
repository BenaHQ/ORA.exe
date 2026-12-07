"""Attività pianificate: un prompt che parte da solo in una nuova chat a orari stabiliti."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from . import chat, db, turns

log = logging.getLogger(__name__)

TICK_SECONDS = 20
MIN_INTERVAL_MINUTES = 5
MAX_RUNS_KEPT = 30
MONTHS = ("gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic")

SCHEMA = """
CREATE TABLE IF NOT EXISTS scheduled_tasks (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, prompt TEXT NOT NULL, project_id TEXT,
  options TEXT NOT NULL DEFAULT '{}', schedule TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  next_run REAL, last_run REAL, created REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scheduled_runs (
  id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES scheduled_tasks(id) ON DELETE CASCADE,
  chat_id TEXT, started REAL NOT NULL, trigger TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_scheduled_runs_task ON scheduled_runs(task_id, started);
"""


class Schedule(BaseModel):
    kind: Literal["once", "daily", "interval"]
    at: str | None = None            # once: "YYYY-MM-DDTHH:MM" ora locale
    time: str | None = None          # daily: "HH:MM"
    days: list[int] = Field(default_factory=list)  # daily: 0=lunedì … 6=domenica, vuoto = ogni giorno
    minutes: int | None = None       # interval

    @field_validator("days")
    @classmethod
    def _days(cls, value: list[int]) -> list[int]:
        if any(d < 0 or d > 6 for d in value):
            raise ValueError("I giorni vanno da 0 (lunedì) a 6 (domenica).")
        return sorted(set(value))

    @model_validator(mode="after")
    def _complete(self) -> "Schedule":
        if self.kind == "once":
            if not self.at:
                raise ValueError("Indica data e ora dell’esecuzione.")
            _parse_local(self.at)
        elif self.kind == "daily":
            if not self.time:
                raise ValueError("Indica l’orario.")
            _parse_time(self.time)
        elif not self.minutes or self.minutes < MIN_INTERVAL_MINUTES:
            raise ValueError(f"L’intervallo minimo è di {MIN_INTERVAL_MINUTES} minuti.")
        elif self.minutes > 60 * 24 * 31:
            raise ValueError("L’intervallo massimo è di 31 giorni.")
        return self


class TaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=20_000)
    project_id: str | None = None
    options: dict = Field(default_factory=dict)
    schedule: Schedule
    enabled: bool = True

    @field_validator("name", "prompt")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Il campo non può essere vuoto.")
        return value


class TaskPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    prompt: str | None = Field(default=None, min_length=1, max_length=20_000)
    project_id: str | None = None
    options: dict | None = None
    schedule: Schedule | None = None
    enabled: bool | None = None
    clear_project: bool = False


def _parse_local(value: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M").astimezone()
    except ValueError as e:
        raise ValueError("Data non valida: usa il formato AAAA-MM-GGTHH:MM.") from e


def _parse_time(value: str) -> tuple[int, int]:
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError as e:
        raise ValueError("Orario non valido: usa il formato HH:MM.") from e
    return parsed.hour, parsed.minute


def next_after(schedule: Schedule, after: float) -> float | None:
    """Primo istante strettamente successivo ad `after` (ora locale, gestisce l’ora legale)."""
    if schedule.kind == "once":
        at = _parse_local(schedule.at or "").timestamp()
        return at if at > after else None
    if schedule.kind == "interval":
        return after + (schedule.minutes or MIN_INTERVAL_MINUTES) * 60
    hour, minute = _parse_time(schedule.time or "")
    base = datetime.fromtimestamp(after).astimezone()
    for offset in range(0, 8):
        day = (base + timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        # replace() conserva il fuso del giorno di partenza: lo ricalcolo per i cambi di ora legale
        day = day.replace(tzinfo=None).astimezone()
        if day.timestamp() > after and (not schedule.days or day.weekday() in schedule.days):
            return day.timestamp()
    return None


def init(c=None) -> None:
    (c or db.conn()).executescript(SCHEMA)


def _out(row: dict) -> dict:
    row = dict(row)
    row["options"] = db.jloads(row["options"], {})
    row["schedule"] = db.jloads(row["schedule"], {})
    row["enabled"] = bool(row["enabled"])
    row["runs"] = db.rows("SELECT r.id, r.chat_id, r.started, r.trigger, r.status, r.error, c.title AS chat_title "
                          "FROM scheduled_runs r LEFT JOIN chats c ON c.id=r.chat_id "
                          "WHERE r.task_id=? ORDER BY r.started DESC LIMIT 10", (row["id"],))
    project = db.row("SELECT name FROM projects WHERE id=?", (row["project_id"],)) if row["project_id"] else None
    row["project_name"] = project["name"] if project else None
    return row


def _check_project(project_id: str | None) -> None:
    if project_id and not db.row("SELECT id FROM projects WHERE id=?", (project_id,)):
        raise LookupError("Progetto non trovato.")


def _check_options(options: dict) -> dict:
    options = {k: v for k, v in options.items() if k not in ("planning",)}
    model = options.get("model")
    if not isinstance(model, str) or not model or model == "local":
        raise ValueError("Scegli un modello preciso dal selettore prima di salvare l’attività.")
    return options


def list_tasks() -> list[dict]:
    return [_out(r) for r in db.rows("SELECT * FROM scheduled_tasks ORDER BY enabled DESC, next_run IS NULL, next_run, created")]


def get(task_id: str) -> dict:
    row = db.row("SELECT * FROM scheduled_tasks WHERE id=?", (task_id,))
    if row is None:
        raise LookupError("Attività non trovata.")
    return _out(row)


def create(body: TaskIn) -> dict:
    _check_project(body.project_id)
    options = _check_options(body.options)
    now = db.now()
    next_run = next_after(body.schedule, now) if body.enabled else None
    if body.enabled and next_run is None:
        raise ValueError("La data scelta è già passata.")
    tid = db.new_id()
    db.execute("INSERT INTO scheduled_tasks(id,name,prompt,project_id,options,schedule,enabled,next_run,created,updated) "
               "VALUES (?,?,?,?,?,?,?,?,?,?)",
               (tid, body.name, body.prompt, body.project_id, json.dumps(options), body.schedule.model_dump_json(),
                int(body.enabled), next_run, now, now))
    wake.set()
    return get(tid)


def update(task_id: str, body: TaskPatch) -> dict:
    current = get(task_id)
    fields: dict = {}
    if body.name is not None:
        fields["name"] = body.name.strip() or current["name"]
    if body.prompt is not None:
        if not body.prompt.strip():
            raise ValueError("Il prompt non può essere vuoto.")
        fields["prompt"] = body.prompt.strip()
    if body.clear_project:
        fields["project_id"] = None
    elif body.project_id is not None:
        _check_project(body.project_id)
        fields["project_id"] = body.project_id
    if body.options is not None:
        fields["options"] = json.dumps(_check_options(body.options))
    schedule = body.schedule or Schedule.model_validate(current["schedule"])
    if body.schedule is not None:
        fields["schedule"] = body.schedule.model_dump_json()
    enabled = current["enabled"] if body.enabled is None else body.enabled
    fields["enabled"] = int(enabled)
    if body.schedule is not None or body.enabled is not None:
        fields["next_run"] = next_after(schedule, db.now()) if enabled else None
        if enabled and fields["next_run"] is None:
            raise ValueError("La data scelta è già passata.")
    fields["updated"] = db.now()
    db.execute(f"UPDATE scheduled_tasks SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), task_id))
    wake.set()
    return get(task_id)


def delete(task_id: str) -> None:
    get(task_id)
    c = db.conn()
    with c:
        c.execute("DELETE FROM scheduled_runs WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM scheduled_tasks WHERE id=?", (task_id,))


def _stamp(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d.day} {MONTHS[d.month - 1]} {d:%H:%M}"


def _record(task_id: str, chat_id: str | None, started: float, trigger: str, status: str, error: str = "") -> None:
    c = db.conn()
    with c:
        c.execute("INSERT INTO scheduled_runs(id,task_id,chat_id,started,trigger,status,error) VALUES (?,?,?,?,?,?,?)",
                  (db.new_id(), task_id, chat_id, started, trigger, status, error))
        c.execute("DELETE FROM scheduled_runs WHERE task_id=? AND id NOT IN "
                  "(SELECT id FROM scheduled_runs WHERE task_id=? ORDER BY started DESC LIMIT ?)",
                  (task_id, task_id, MAX_RUNS_KEPT))


def fire(task_id: str, trigger: Literal["schedule", "manual", "missed"] = "manual") -> dict:
    """Crea la chat e avvia il turno in background. Restituisce {chat_id} oppure solleva l’errore."""
    task = get(task_id)
    started = db.now()
    cid = db.new_id()
    meta = {"scheduled_task": {"id": task["id"], "name": task["name"], "trigger": trigger}}
    db.execute("INSERT INTO chats (id, project_id, title, model, meta, created, updated) VALUES (?,?,?,?,?,?,?)",
               (cid, task["project_id"], f"{task['name']} · {_stamp(started)}", task["options"].get("model", ""),
                json.dumps(meta), started, started))
    try:
        turns.submit(cid, turns.TurnRequest(content=task["prompt"], options=task["options"]), allow_queue=False)
    except (LookupError, ValueError, chat.BusyChat) as e:
        _record(task_id, cid, started, trigger, "error", str(e))
        db.execute("UPDATE scheduled_tasks SET last_run=? WHERE id=?", (started, task_id))
        raise
    _record(task_id, cid, started, trigger, "started")
    db.execute("UPDATE scheduled_tasks SET last_run=? WHERE id=?", (started, task_id))
    return {"chat_id": cid}


def run_due(now: float | None = None) -> list[str]:
    """Avvia le attività scadute; un’esecuzione persa (app chiusa) parte una sola volta."""
    now = db.now() if now is None else now
    fired = []
    for row in db.rows("SELECT * FROM scheduled_tasks WHERE enabled=1 AND next_run IS NOT NULL AND next_run<=?", (now,)):
        schedule = Schedule.model_validate(db.jloads(row["schedule"], {}))
        missed = now - row["next_run"] > TICK_SECONDS * 3
        upcoming = None if schedule.kind == "once" else next_after(schedule, now)
        db.execute("UPDATE scheduled_tasks SET next_run=?, enabled=? WHERE id=?",
                   (upcoming, int(upcoming is not None), row["id"]))
        try:
            fire(row["id"], "missed" if missed else "schedule")
            fired.append(row["id"])
        except Exception:  # l’errore è già registrato nello storico dell’attività
            log.warning("Attività pianificata %s non avviata", row["id"], exc_info=True)
    return fired


wake = asyncio.Event()


async def loop() -> None:
    global wake
    wake = asyncio.Event()  # legato al loop del server
    while True:
        try:
            run_due()
        except Exception:
            log.exception("Errore nel pianificatore")
        wake.clear()
        try:
            await asyncio.wait_for(wake.wait(), TICK_SECONDS)
        except TimeoutError:
            pass
