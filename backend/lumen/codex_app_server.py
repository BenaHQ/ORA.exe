"""Client stdio del protocollo Codex, con approvazioni una tantum."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import uuid
from asyncio import create_subprocess_exec
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass
from pathlib import Path

from .config import CREATE_NO_WINDOW
from .workspace import resolve_path


COMMAND_APPROVAL = "item/commandExecution/requestApproval"
FILE_APPROVAL = "item/fileChange/requestApproval"


def native_binary(binary: str) -> str:
    path = Path(binary)
    if os.name != "nt" or path.suffix.lower() == ".exe":
        return binary
    arm = platform.machine().lower() in ("arm64", "aarch64")
    arch, triple = ("arm64", "aarch64") if arm else ("x64", "x86_64")
    packages = path.parent / "node_modules" / "@openai"
    vendor = Path("vendor") / f"{triple}-pc-windows-msvc" / "bin" / "codex.exe"
    for candidate in (
        packages / "codex" / "node_modules" / "@openai" / f"codex-win32-{arch}" / vendor,
        packages / f"codex-win32-{arch}" / vendor,
        packages / "codex" / vendor,
    ):
        if candidate.is_file():
            return str(candidate)
    native = shutil.which("codex.exe")
    if native:
        return native
    raise RuntimeError("Per le approvazioni in chat serve il binario nativo di Codex. Verifica l’installazione della CLI.")


class RPCError(RuntimeError):
    pass


class Connection:
    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.sequence = 0

    async def send(self, payload: dict) -> None:
        pipe = self.process.stdin
        assert pipe is not None
        pipe.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
        await pipe.drain()

    async def receive(self) -> dict:
        pipe = self.process.stdout
        assert pipe is not None
        line = await pipe.readline()
        if not line:
            raise RPCError("Codex è terminato prima di completare l’operazione.")
        try:
            frame = json.loads(line)
        except ValueError as exc:
            raise RPCError("Codex ha restituito un messaggio del protocollo non valido.") from exc
        if not isinstance(frame, dict):
            raise RPCError("Codex ha restituito un messaggio del protocollo non valido.")
        return frame

    async def call(self, method: str, params: dict, *, early: deque[dict] | None = None, timeout: float = 25) -> dict:
        self.sequence += 1
        request = self.sequence
        await self.send({"id": request, "method": method, "params": params})
        try:
            async with asyncio.timeout(timeout):
                while True:
                    frame = await self.receive()
                    if "method" in frame:
                        if early is not None:
                            early.append(frame)
                        elif "id" in frame:
                            await deny(self, frame)
                        continue
                    if frame.get("id") != request:
                        continue
                    if "error" in frame:
                        error = frame["error"]
                        raise RPCError(str(error.get("message", method) if isinstance(error, dict) else error))
                    result = frame.get("result")
                    if isinstance(result, dict):
                        return result
                    raise RPCError(f"Risposta Codex non valida per {method}.")
        except TimeoutError as exc:
            raise RPCError(f"Codex non ha risposto a {method}.") from exc

    async def reply(self, request_id: str | int, result: dict) -> None:
        await self.send({"id": request_id, "result": result})


async def deny(conn: Connection, frame: dict) -> None:
    method = frame.get("method")
    if method in (COMMAND_APPROVAL, FILE_APPROVAL):
        result = {"decision": "decline"}
    elif method == "item/permissions/requestApproval":
        result = {"permissions": {}, "scope": "turn"}
    elif method == "mcpServer/elicitation/request":
        result = {"action": "decline"}
    else:
        await conn.send({"id": frame["id"], "error": {"code": -32601, "message": "Richiesta non supportata da Lumen"}})
        return
    await conn.reply(frame["id"], result)


@dataclass
class Approval:
    request_id: str | int
    name: str
    label: str
    args: dict
    id: str
    decision: asyncio.Future

    def event(self) -> dict:
        return {"type": "native_approval", "id": self.id, "name": self.name, "label": self.label,
                "args": self.args, "decision": self.decision}


def approval_for(frame: dict, items: dict, cwd: Path) -> Approval | None:
    method, params = frame["method"], frame.get("params") or {}
    item = items.get(params.get("itemId")) or {}
    args = {}
    if method == COMMAND_APPROVAL:
        network = params.get("networkApprovalContext")
        if network:
            if not isinstance(network, dict) or not network.get("host") or not network.get("protocol"):
                return None
            name, label = "codex_network", "Accesso alla rete"
            args = {"host": network["host"], "protocollo": network["protocol"]}
            if network.get("port"):
                args["porta"] = network["port"]
        else:
            command = params.get("command") or item.get("command")
            directory = params.get("cwd") or item.get("cwd")
            if not isinstance(command, str) or not command or not isinstance(directory, str) or not directory:
                return None
            name, label = "codex_command", "Esecuzione comando"
            args = {"cartella": directory, "code": command}
        offered = params.get("availableDecisions")
        if offered is not None and "accept" not in offered:
            return None
    elif method == FILE_APPROVAL:
        changes = item.get("changes")
        if not isinstance(changes, list) or not changes or params.get("grantRoot"):
            return None
        files, diffs = [], []
        for change in changes:
            if not isinstance(change, dict):
                return None
            path, kind = change.get("path"), change.get("kind") or {}
            if not isinstance(path, str) or not path or not isinstance(kind, dict):
                return None
            action = {"add": "Crea", "delete": "Elimina", "update": "Modifica"}.get(kind.get("type"))
            if not action:
                return None
            try:
                source = resolve_path(cwd, path)
                move = kind.get("move_path") or kind.get("movePath")
                target = resolve_path(cwd, move) if move else None
            except (OSError, ValueError, RuntimeError):
                return None
            files.append(f"{action} {source}" + (f" → {target}" if target else ""))
            if change.get("diff"):
                diffs.append(f"{source}\n{change['diff']}")
        name, label = "codex_file_change", "Modifica file"
        args = {"file": files, "code": "\n\n".join(diffs)}
    else:
        return None
    if params.get("reason"):
        args["motivo"] = params["reason"]
    return Approval(frame["id"], name, label, args, uuid.uuid4().hex, asyncio.get_running_loop().create_future())


async def turn_events(conn: Connection, tid: str, turn_id: str, early: deque[dict], cwd: Path,
                      cancel: asyncio.Event) -> AsyncIterator[dict]:
    waiting: deque[Approval] = deque()
    current: Approval | None = None
    reader: asyncio.Task | None = None
    items: dict = {}
    streamed: set[str] = set()
    try:
        while not cancel.is_set():
            if not current and waiting:
                current = waiting.popleft()
                yield current.event()
            if early:
                frame = early.popleft()
            else:
                if reader is None:
                    reader = asyncio.create_task(conn.receive())
                tasks = [reader, current.decision] if current else [reader]
                ready, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=None if current else 900)
                if cancel.is_set():
                    return
                if not ready:
                    raise RPCError("Codex non ha inviato aggiornamenti del turno.")
                if reader not in ready and current:
                    allowed = current.decision.result() == "allow"
                    await conn.reply(current.request_id, {"decision": "accept" if allowed else "decline"})
                    yield {"type": "approval_closed", "id": current.id}
                    current = None
                    continue
                frame, reader = reader.result(), None
            method, params = frame.get("method"), frame.get("params") or {}
            if params.get("threadId") not in (None, tid) or params.get("turnId") not in (None, turn_id):
                if method and "id" in frame:
                    await deny(conn, frame)
                continue
            if method and "id" in frame:
                scoped = params.get("threadId") == tid and params.get("turnId") == turn_id
                requested = approval_for(frame, items, cwd) if scoped else None
                if requested:
                    waiting.append(requested)
                else:
                    await deny(conn, frame)
            elif method == "serverRequest/resolved":
                rid = params.get("requestId")
                if current and current.request_id == rid:
                    yield {"type": "approval_closed", "id": current.id}
                    current = None
                waiting = deque(item for item in waiting if item.request_id != rid)
            elif method == "item/started":
                item = params.get("item") or {}
                if item.get("type") in ("commandExecution", "fileChange"):
                    items[item["id"]] = item
            elif method == "item/agentMessage/delta":
                if params.get("delta"):
                    streamed.add(params.get("itemId"))
                    yield {"type": "token", "text": params["delta"]}
            elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
                if params.get("delta"):
                    yield {"type": "reasoning", "text": params["delta"]}
            elif method == "turn/plan/updated":
                yield {"type": "plan", "items": params.get("plan") or []}
            elif method == "item/completed":
                item = params.get("item") or {}
                items.pop(item.get("id"), None)
                if item.get("type") == "agentMessage" and item.get("id") not in streamed and item.get("text"):
                    yield {"type": "token", "text": item["text"]}
                elif item.get("type") in ("commandExecution", "fileChange", "mcpToolCall", "webSearch"):
                    args = {key: item[key] for key in ("command", "cwd", "changes", "query", "server", "tool") if item.get(key)}
                    yield {"type": "tool", "name": item["type"], "args": args, "status": item.get("status", "completed")}
            elif method == "turn/completed":
                turn = params.get("turn") or {}
                if turn.get("id") != turn_id:
                    continue
                if current:
                    yield {"type": "approval_closed", "id": current.id}
                if turn.get("status") == "failed":
                    error = turn.get("error") or {}
                    yield {"type": "error", "text": error.get("message") or "Il turno Codex è fallito."}
                yield {"type": "done", "ok": turn.get("status") == "completed"}
                return
    finally:
        if reader:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)


async def stream(binary: str, prompt: str, model: str, session: str | None, cwd: Path,
                 effort: str, fresh_prompt: Callable[[], str], cancel: asyncio.Event,
                 extra_args: Sequence[str] = ()) -> AsyncIterator[dict]:
    process = await create_subprocess_exec(
        native_binary(binary), "app-server", "--listen", "stdio://", *extra_args, cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW, limit=8 * 1024 * 1024,
    )
    conn = Connection(process)
    tid, turn_id, finished = None, None, False
    try:
        await conn.call("initialize", {"clientInfo": {"name": "lumen_studio", "title": "Lumen Studio", "version": "0.1.0"}})
        await conn.send({"method": "initialized"})
        settings = {"cwd": str(cwd), "approvalPolicy": "untrusted", "approvalsReviewer": "user", "sandbox": "read-only"}
        if model:
            settings["model"] = model
        if session:
            try:
                thread = await conn.call("thread/resume", {**settings, "threadId": session, "excludeTurns": True})
            except RPCError:
                yield {"type": "status", "text": "Sessione Codex precedente indisponibile. Riparto dal contesto della chat."}
                prompt = fresh_prompt()
                thread = await conn.call("thread/start", settings)
        else:
            thread = await conn.call("thread/start", settings)
        if ((thread.get("sandbox") or {}).get("type") != "readOnly"
                or thread.get("approvalPolicy") != "untrusted"
                or thread.get("approvalsReviewer") not in (None, "user")):
            raise RPCError("Codex non ha applicato la sandbox in sola lettura con approvazioni dell’utente.")
        tid = thread["thread"]["id"]
        yield {"type": "session", "id": tid}
        early: deque[dict] = deque()
        params = {
            "threadId": tid, "input": [{"type": "text", "text": prompt, "text_elements": []}],
            "cwd": str(cwd), "approvalPolicy": "untrusted", "approvalsReviewer": "user",
            "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
        }
        if effort:
            params["effort"] = effort
        turn = await conn.call("turn/start", params, early=early)
        turn_id = turn["turn"]["id"]
        async with aclosing(turn_events(conn, tid, turn_id, early, cwd, cancel)) as events:
            async for event in events:
                if event["type"] == "done":
                    finished = True
                yield event
    finally:
        if tid and turn_id and not finished and process.returncode is None:
            with suppress(Exception):
                await conn.call("turn/interrupt", {"threadId": tid, "turnId": turn_id}, timeout=2)
        if process.stdin:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 2)
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
