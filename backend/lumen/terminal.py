"""Terminale integrato per chat: comandi PowerShell lanciati dall’utente nella cartella di lavoro, con output in streaming."""
from __future__ import annotations

import asyncio
import base64
import re
import shutil
import subprocess
import threading
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path

from .config import CREATE_NO_WINDOW

MAX_LINES = 4000
MAX_COMMAND = 8000
CWD_MARK = "__LUMEN_CWD__"
EXIT_MARK = "__LUMEN_EXIT__"
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")


def _shell() -> list[str]:
    binary = shutil.which("pwsh.exe") or shutil.which("powershell.exe") or "powershell.exe"
    return [binary, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]


def _script(cwd: Path, command: str) -> str:
    quoted = str(cwd).replace("'", "''")
    return "\n".join([
        "$ProgressPreference = 'SilentlyContinue'",
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $OutputEncoding = [Text.Encoding]::UTF8",
        f"Set-Location -LiteralPath '{quoted}'",
        "$global:LASTEXITCODE = 0",
        "try {",
        command,
        "} catch { Write-Output $_ ; $global:LASTEXITCODE = 1 }",
        "$__ok = $?",
        f"Write-Output ('{EXIT_MARK}' + $(if ($LASTEXITCODE) {{ $LASTEXITCODE }} elseif ($__ok) {{ 0 }} else {{ 1 }}))",
        f"Write-Output ('{CWD_MARK}' + (Get-Location).ProviderPath)",
        "",
    ])


class Session:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.cwd = root
        self.lines: deque[dict] = deque(maxlen=MAX_LINES)
        self.seq = 0
        self.proc: subprocess.Popen | None = None
        self.command = ""
        self.loop: asyncio.AbstractEventLoop | None = None
        self.loop_thread: int | None = None
        self.changed = asyncio.Event()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def state(self) -> dict:
        return {"cwd": str(self.cwd), "root": str(self.root), "running": self.running, "command": self.command if self.running else "", "seq": self.seq}

    def _push(self, kind: str, text: str) -> None:
        self.seq += 1
        self.lines.append({"seq": self.seq, "kind": kind, "text": text})
        self.changed.set()
        self.changed = asyncio.Event()

    def push(self, kind: str, text: str) -> None:
        if self.loop and threading.get_ident() != self.loop_thread:
            self.loop.call_soon_threadsafe(self._push, kind, text)
        else:
            self._push(kind, text)

    def start(self, command: str) -> None:
        command = command.strip()
        if not command:
            raise ValueError("Scrivi un comando.")
        if len(command) > MAX_COMMAND:
            raise ValueError("Il comando è troppo lungo.")
        if self.running:
            raise RuntimeError("Un comando è già in esecuzione. Interrompilo o attendi che termini.")
        if not self.cwd.is_dir():
            self.cwd = self.root
        self.root.mkdir(parents=True, exist_ok=True)
        self.loop = asyncio.get_running_loop()
        self.loop_thread = threading.get_ident()
        self.command = command
        self._push("command", command)
        encoded = base64.b64encode(_script(self.cwd, command).encode("utf-16-le")).decode("ascii")
        self.proc = subprocess.Popen([*_shell(), "-EncodedCommand", encoded], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, cwd=str(self.cwd), creationflags=CREATE_NO_WINDOW)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        code = None
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = ANSI.sub("", raw.decode("utf-8", "replace").rstrip("\r\n"))
            if line.startswith(EXIT_MARK):
                try:
                    code = int(line[len(EXIT_MARK):].strip() or 0)
                except ValueError:
                    code = 1
                continue
            if line.startswith(CWD_MARK):
                path = Path(line[len(CWD_MARK):].strip())
                if path.is_dir():
                    self.cwd = path
                continue
            self.push("out", line)
        proc.stdout.close()
        returned = proc.wait()
        if code is None:
            code = returned
        self.push("exit", str(code))

    def stop(self) -> bool:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return False
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
        self.push("info", "Comando interrotto.")
        return True

    def clear(self) -> None:
        self.lines.clear()
        self._push("clear", "")

    async def events(self, after: int) -> AsyncIterator[dict]:
        yield {"type": "state", **self.state()}
        cursor = after
        while True:
            pending = [line for line in self.lines if line["seq"] > cursor]
            if pending:
                for line in pending:
                    cursor = line["seq"]
                    yield {"type": "line", **line}
                    if line["kind"] == "exit":
                        yield {"type": "state", **self.state()}
                continue
            await self.changed.wait()


SESSIONS: dict[str, Session] = {}


def session(cid: str, root: Path) -> Session:
    current = SESSIONS.get(cid)
    if current is None or current.root != root:
        if current is not None:
            current.stop()
        current = SESSIONS[cid] = Session(root)
    return current


def shutdown() -> None:
    for current in SESSIONS.values():
        current.stop()
