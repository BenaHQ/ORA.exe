"""Collega le chat a turni persistenti eseguiti da un'altra istanza Lumen."""
from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import time
import uuid
from contextlib import contextmanager
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from . import api_endpoints, chat, clarifications, db, engines, turn_journal, turns
from .config import CREATE_NO_WINDOW

WORKER_PATH = "/api/remote-worker"
PROTOCOL = 1
ID_PATTERN = r"[0-9a-f]{32}"
TOOLS = ["files", "web", "knowledge", "skills", "memory"]
TARGET_PATTERN = r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*"


class RemoteError(ValueError):
    pass


class Target(BaseModel):
    host: str = Field(max_length=180, pattern=f"^{TARGET_PATTERN}$")
    port: int = Field(default=8890, ge=1, le=65535)


class Work(BaseModel):
    project_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{16}$")
    model: str = Field(default="local", min_length=1, max_length=400)
    prompt: str = Field(min_length=1, max_length=80_000)


class Submission(BaseModel):
    target: Target
    instance_id: str = Field(pattern=f"^{ID_PATTERN}$")
    work: Work


class Interaction(BaseModel):
    action: Literal["stop", "resume", "allow", "deny", "reply"]
    approval_id: str | None = Field(default=None, max_length=80)
    reply: clarifications.Reply | None = None


def instance_id() -> str:
    row = db.row("SELECT instance_id FROM remote_identity WHERE slot=1")
    if row:
        return row["instance_id"]
    db.execute("INSERT OR IGNORE INTO remote_identity(slot, instance_id) VALUES (1,?)", (uuid.uuid4().hex,))
    return db.row("SELECT instance_id FROM remote_identity WHERE slot=1")["instance_id"]


def describe() -> dict:
    return {"protocol": PROTOCOL, "instance_id": instance_id()}


def catalog(local: list[dict], strata: list[dict], extensa: list[dict] | None = None) -> dict:
    state = engines.manager.state
    available = [{"id": "local", "label": state.get("model_name") or "Modello già caricato sul remoto"}] if state.get("status") == "ready" else []
    for engine, rows in (("llamacpp", local), ("strata", strata), ("extensa", extensa or [])):
        for model in rows:
            if model.get("kind") == "chat" and not model.get("load_error") and model.get("id"):
                available.append({"id": f"local:{engine}:{model['id']}",
                                  "label": f"{model.get('name') or model['id']} · {engines.ENGINES[engine]['name']}"})
    for endpoint in api_endpoints.list_endpoints():
        available.extend({"id": f"api:{endpoint.id}:{name}", "label": f"{name} · {endpoint.name}"} for name in endpoint.models)
    return {
        **describe(),
        "projects": db.rows("SELECT id, name FROM projects ORDER BY name, id"),
        "models": available,
    }


def validate_id(job_id: str) -> None:
    if not re.fullmatch(ID_PATTERN, job_id):
        raise RemoteError("Identificativo attività non valido.")


def _validate_work(work: Work) -> None:
    if not work.prompt.strip():
        raise RemoteError("Scrivi la richiesta da eseguire.")
    if work.project_id and not db.row("SELECT 1 FROM projects WHERE id=?", (work.project_id,)):
        raise LookupError("Progetto remoto non trovato.")
    if work.model == "local":
        return
    if work.model.startswith("api:"):
        api_endpoints.selected(work.model)
        return
    if work.model.startswith("local:"):
        engines.local_selection(work.model)
        return
    raise RemoteError("Scegli un modello locale o API configurato sull’istanza remota.")


def _worker_job(job_id: str) -> dict:
    validate_id(job_id)
    row = db.row("SELECT request, started FROM remote_worker_jobs WHERE id=?", (job_id,))
    if row is None:
        raise LookupError("Attività remota non trovata.")
    return row


def worker_submit(job_id: str, work: Work) -> dict:
    validate_id(job_id)
    request = work.model_dump_json()
    existing = db.row("SELECT request, started FROM remote_worker_jobs WHERE id=?", (job_id,))
    if existing is None:
        _validate_work(work)
        if db.row("SELECT 1 FROM chats WHERE id=?", (job_id,)):
            raise RemoteError("Identificativo attività già in uso.")
        now = db.now()
        title = "Remoto · " + " ".join(work.prompt.split())[:70]
        with db.conn() as connection:
            connection.execute("INSERT INTO chats(id, project_id, title, model, created, updated) VALUES (?,?,?,?,?,?)",
                               (job_id, work.project_id, title, work.model, now, now))
            connection.execute("INSERT INTO remote_worker_jobs(id, request) VALUES (?,?)", (job_id, request))
    elif existing["request"] != request:
        raise RemoteError("L’attività è già associata a una richiesta diversa.")
    recorded = job_id in turns.JOBS or turn_journal.entries(job_id) or turn_journal.latest_user(job_id)
    if not (existing and existing["started"]) and not recorded:
        payload = turns.TurnRequest(content=work.prompt, options={
            "model": work.model, "permission_mode": "ask", "tools": TOOLS, "planning": False,
        })
        turns.submit(job_id, payload, allow_queue=False)
        db.execute("UPDATE remote_worker_jobs SET started=1 WHERE id=?", (job_id,))
    return worker_status(job_id)


def worker_status(job_id: str) -> dict:
    row = _worker_job(job_id)
    job = turns.JOBS.get(job_id)
    current = db.row("SELECT meta FROM chats WHERE id=?", (job_id,))
    meta = db.jloads(current["meta"], {})
    reply = db.row("SELECT content, meta FROM messages WHERE chat_id=? AND role='assistant' "
                   "AND active=1 AND content<>'' AND coalesce(tool_calls,'') IN ('','[]') "
                   "ORDER BY created DESC, rowid DESC LIMIT 1", (job_id,))
    latest = db.jloads(reply["meta"], {}) if reply else {}
    recovered = turn_journal.entries(job_id)
    task = {"id": job_id, "status": "waiting", "observed": db.now(), "text": reply["content"] if reply else "",
            "files": [item["path"] for item in db.rows("SELECT DISTINCT path FROM file_changes "
                      "WHERE chat_id=? AND undone IS NULL ORDER BY path LIMIT 50", (job_id,))]}
    if job is not None:
        live = job.live
        task.update(status="running", text=live["text"] or task["text"], message=live["status"],
                    approval=live["approval"], input=live["input"])
    elif recovered:
        task.update(status="interrupted", text=recovered[-1]["partial"] or task["text"])
        if meta.get("turn_error"):
            task["error"] = meta["turn_error"]
    elif meta.get("turn_error"):
        task.update(status="error", error=meta["turn_error"])
    elif latest.get("interrupted") or (row["started"] and not reply):
        task["status"] = "stopped"
    elif reply:
        task["status"] = "done"
    return task


def worker_action(job_id: str, interaction: Interaction) -> dict:
    _worker_job(job_id)
    if interaction.action == "stop" and job_id in turns.JOBS:
        chat.stop(job_id)
    elif interaction.action == "resume":
        recovered = turn_journal.entries(job_id)
        if not recovered:
            raise RemoteError("Non ci sono richieste remote da riprendere.")
        turns.resume(job_id, recovered[-1]["id"], turns.ResumeRequest())
    elif interaction.action in ("allow", "deny") and interaction.approval_id:
        if not chat.resolve_approval(job_id, interaction.approval_id, interaction.action):
            raise RemoteError("La richiesta di approvazione non è più attiva.")
    elif interaction.action == "reply" and interaction.reply:
        if not chat.reply_to_input(job_id, interaction.reply):
            raise RemoteError("La domanda del modello non è più attiva.")
    else:
        raise RemoteError("L’azione non è disponibile per questo turno.")
    return worker_status(job_id)


def _ssh_args(host: str, remote: int, local: int) -> list[str]:
    binary = shutil.which("ssh")
    if not binary:
        raise RemoteError("OpenSSH non è installato su questo computer.")
    options = [
        "BatchMode=yes", "StrictHostKeyChecking=yes", "ExitOnForwardFailure=yes",
        "ConnectTimeout=5", "ForwardAgent=no", "ForwardX11=no", "ControlMaster=no", "ControlPath=none",
    ]
    return [binary, "-N", "-T", *(part for option in options for part in ("-o", option)),
            "-L", f"127.0.0.1:{local}:127.0.0.1:{remote}", "--", host]


def _json(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
    try:
        response = client.request(method, path, **kwargs)
        result = response.json()
    except (httpx.HTTPError, ValueError) as e:
        raise RemoteError("L’istanza Lumen remota non ha risposto correttamente.") from e
    if not isinstance(result, dict):
        raise RemoteError("Risposta dell’istanza remota non valida.")
    if not response.is_success:
        detail = result.get("detail")
        raise RemoteError(detail if isinstance(detail, str) else f"Errore dell’istanza remota (HTTP {response.status_code}).")
    return result


@contextmanager
def tunnel(target: Target):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        local = reservation.getsockname()[1]
    with subprocess.Popen(_ssh_args(target.host, target.port, local), stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW) as proc:
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{local}", timeout=10, trust_env=False) as client:
                deadline = time.monotonic() + 8
                while True:
                    if proc.poll() is not None:
                        raise RemoteError("Connessione SSH non riuscita. Controlla host, chiave e known_hosts.")
                    try:
                        with socket.create_connection(("127.0.0.1", local), timeout=0.25):
                            break
                    except OSError as e:
                        if time.monotonic() >= deadline:
                            raise RemoteError("Il tunnel SSH non si è aperto in tempo.") from e
                        time.sleep(0.1)
                yield client
        finally:
            if proc.poll() is None:
                proc.kill()


def _verify(client: httpx.Client, local_id: str, expected: str | None = None) -> dict:
    info = _json(client, "GET", WORKER_PATH)
    identifier = info.get("instance_id")
    if info.get("protocol") != PROTOCOL or not isinstance(identifier, str) or not re.fullmatch(ID_PATTERN, identifier):
        raise RemoteError("Aggiorna l’istanza Lumen remota a una versione compatibile.")
    if identifier == local_id:
        raise RemoteError("Il tunnel punta all’istanza Lumen locale.")
    if expected and identifier != expected:
        raise RemoteError("Il tunnel punta a un’istanza diversa da quella salvata con il turno.")
    return info


def discover(target: Target) -> dict:
    local_id = instance_id()
    with tunnel(target) as client:
        info = _verify(client, local_id)
        catalog = _json(client, "GET", f"{WORKER_PATH}/catalog", timeout=35)
        if catalog.get("instance_id") != info["instance_id"]:
            raise RemoteError("L’istanza Lumen è cambiata durante la connessione.")
        return catalog


def local_jobs(chat_id: str) -> list[dict]:
    return [_present(row) for row in db.rows("SELECT * FROM remote_chat_jobs WHERE chat_id=? "
              "ORDER BY created DESC, id DESC LIMIT 50", (chat_id,))]


def _present(row: dict) -> dict:
    return {"id": row["id"], "target": json.loads(row["target"]), "work": json.loads(row["request"])["work"],
            "created": row["created"], **(db.jloads(row["snapshot"], {}) or {"status": "unconfirmed"})}


def local_save(chat_id: str, job_id: str, submission: Submission) -> None:
    validate_id(job_id)
    request = submission.model_dump_json()
    db.execute("INSERT OR IGNORE INTO remote_chat_jobs(id, chat_id, target, request, created) VALUES (?,?,?,?,?)",
               (job_id, chat_id, submission.target.model_dump_json(), request, db.now()))
    row = _local_job(chat_id, job_id)
    if row["request"] != request:
        raise RemoteError("L’attività è già associata a una richiesta diversa.")


def _local_job(chat_id: str, job_id: str) -> dict:
    validate_id(job_id)
    row = db.row("SELECT * FROM remote_chat_jobs WHERE chat_id=? AND id=?", (chat_id, job_id))
    if row is None:
        raise LookupError("Attività non trovata in questa chat.")
    return row


def needs_submission(chat_id: str, job_id: str) -> bool:
    snapshot = db.jloads(_local_job(chat_id, job_id)["snapshot"], {})
    return snapshot.get("status") in (None, "waiting")


@contextmanager
def worker_connection(chat_id: str, job_id: str):
    row = _local_job(chat_id, job_id)
    saved = Submission.model_validate_json(row["request"])
    local_id = instance_id()
    with tunnel(saved.target) as client:
        _verify(client, local_id, saved.instance_id)
        yield client, saved


def remote_call(chat_id: str, job_id: str, mode: Literal["submit", "refresh", "action"],
                interaction: Interaction | None = None) -> dict:
    with worker_connection(chat_id, job_id) as (client, saved):
        endpoint = f"{WORKER_PATH}/jobs/{job_id}"
        if mode == "submit":
            result = _json(client, "PUT", endpoint, json=saved.work.model_dump())
        elif mode == "action" and interaction:
            result = _json(client, "POST", endpoint, json=interaction.model_dump())
        else:
            result = _json(client, "GET", endpoint)
    if result.get("id") != job_id or result.get("status") not in (
        "waiting", "running", "done", "stopped", "interrupted", "error"
    ):
        raise RemoteError("Lo stato dell’attività remota non è leggibile.")
    if type(result.get("observed")) not in (int, float):
        raise RemoteError("Lo stato dell’attività remota non ha una data valida.")
    snapshot = {key: result[key] for key in ("status", "text", "files", "message", "approval", "input", "error", "observed")
                if key in result}
    db.execute("UPDATE remote_chat_jobs SET snapshot=? WHERE chat_id=? AND id=? "
               "AND (snapshot IS NULL OR json_extract(snapshot,'$.observed') <= ?)",
               (json.dumps(snapshot), chat_id, job_id, result["observed"]))
    return _present(_local_job(chat_id, job_id))
