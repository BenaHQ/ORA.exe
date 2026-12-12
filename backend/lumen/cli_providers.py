"""Abbonamenti cloud tramite le CLI ufficiali (Claude Code, Codex, Antigravity CLI) in modalità non interattiva.

La Gemini CLI non accetta più il login Google per gli account personali: al suo posto si usa
Antigravity CLI (`agy`), in modalità headless con input/output stream-json.

Si pilota sempre il programma ufficiale con il suo login: Lumen non legge né riusa token.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import aclosing
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from . import codex_app_server

from .config import HOME
from .engines import CREATE_NO_WINDOW

PROVIDERS = {
    "claude": {"name": "Claude", "vendor": "Anthropic", "bin": "claude",
               "install": "irm https://claude.ai/install.ps1 | iex", "login": "claude  (poi /login)",
               "color": "#d97757"},
    "codex": {"name": "ChatGPT · Codex", "vendor": "OpenAI", "bin": "codex",
              "install": "npm.cmd install -g @openai/codex", "login": "codex.cmd login",
              "color": "#10a37f"},
    "antigravity": {"name": "Gemini · Antigravity", "vendor": "Google", "bin": "agy",
                    "install": "winget install Google.AntigravityCLI",
                    "login": "agy  (al primo avvio accedi con Google)",
                    "color": "#4285f4"},
}

# Chat create quando il provider Google era la Gemini CLI
ALIASES = {"gemini": "antigravity"}

EFFORTS = ["minimal", "low", "medium", "high", "xhigh", "max", "ultra"]


def find_bin(pid: str) -> str | None:
    b = PROVIDERS[pid]["bin"]
    local = Path(os.environ.get("LOCALAPPDATA") or HOME / "AppData" / "Local")
    cands = [shutil.which(b), shutil.which(b + ".cmd"),
             str(Path(os.environ.get("APPDATA", "")) / "npm" / f"{b}.cmd"),
             str(HOME / ".local" / "bin" / f"{b}.exe"), str(HOME / ".local" / "bin" / b),
             str(local / b / "bin" / f"{b}.exe"),
             str(local / "Microsoft" / "WinGet" / "Links" / f"{b}.exe")]
    # winget senza link: ...\WinGet\Packages\<Pacchetto>\agy.exe (PATH aggiornato solo nei nuovi processi)
    cands += [str(p) for p in (local / "Microsoft" / "WinGet" / "Packages").glob(f"*/{b}.exe")]
    for c in cands:
        if c and Path(c).is_file():
            return c
    return None


# ---------------------------------------------------------------- modelli ed effort
_CLAUDE_MODELS = [("fable", "Fable"), ("opus", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku")]
_CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
_catalog_cache: dict[str, tuple[float, dict]] = {}


def _sort_efforts(levels: list[str]) -> list[str]:
    return sorted(dict.fromkeys(levels), key=lambda x: EFFORTS.index(x) if x in EFFORTS else 99)


def _codex_catalog() -> list[dict]:
    home = Path(os.environ.get("CODEX_HOME") or HOME / ".codex")
    try:
        data = json.loads((home / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for m in sorted(data.get("models") or [], key=lambda m: m.get("priority") or 99):
        if m.get("visibility") != "list" or not m.get("slug"):
            continue
        levels = [r.get("effort") if isinstance(r, dict) else r for r in m.get("supported_reasoning_levels") or []]
        out.append({"id": m["slug"], "label": m.get("display_name") or m["slug"],
                    "efforts": _sort_efforts([lv for lv in levels if lv]),
                    "default_effort": m.get("default_reasoning_level")})
    return out


def _agy_catalog(binary: str) -> list[dict]:
    """`agy models` elenca uno slug per livello (gemini-4-hydrogen-high): si raggruppano per modello."""
    try:
        r = subprocess.run([binary, "models"], capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return []
    groups: dict[str, dict] = {}
    for line in r.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.strip().split("\t")
        slug = parts[0].strip()
        if not slug or " " in slug:
            continue
        label = parts[1].strip() if len(parts) > 1 else slug
        base, effort = slug, ""
        for lv in EFFORTS:
            if slug.endswith("-" + lv):
                base, effort = slug[: -len(lv) - 1], lv
                label = label.rsplit(" (", 1)[0]
                break
        g = groups.setdefault(base, {"id": base, "label": label, "efforts": [], "default_effort": None})
        if effort:
            g["efforts"].append(effort)
    for g in groups.values():
        g["efforts"] = _sort_efforts(g["efforts"])
        g["default_effort"] = "high" if "high" in g["efforts"] else (g["efforts"][-1] if g["efforts"] else None)
    return list(groups.values())


def catalog(pid: str, binary: str | None) -> list[dict]:
    """Modelli selezionabili, ciascuno con i suoi livelli di effort (id vuoto = modello predefinito della CLI)."""
    if pid == "claude":
        return [{"id": i, "label": lab, "efforts": _CLAUDE_EFFORTS, "default_effort": None}
                for i, lab in _CLAUDE_MODELS]
    hit = _catalog_cache.get(pid)
    if hit and time.time() - hit[0] < 600 and hit[1]["models"]:
        return hit[1]["models"]
    models = _codex_catalog() if pid == "codex" else (_agy_catalog(binary) if binary else [])
    _catalog_cache[pid] = (time.time(), {"models": models})
    return models


def status() -> list[dict]:
    out = []
    for pid, p in PROVIDERS.items():
        path = find_bin(pid)
        out.append({"id": pid, **p, "path": path, "installed": bool(path),
                    "models": catalog(pid, path) if path else []})
    return out


# Modalità permessi di Lumen tradotte nei flag di ciascuna CLI.
# ask: comportamento predefinito della CLI (in modalità non interattiva le azioni rischiose vengono rifiutate)
# auto: può modificare i file nella cartella di lavoro
# full: nessuna conferma (solo se l'utente lo sceglie esplicitamente)
PERMISSION_FLAGS = {
    "claude": {"auto": ["--permission-mode", "acceptEdits"], "full": ["--dangerously-skip-permissions"]},
    "codex": {"auto": ["-c", "sandbox_mode=workspace-write"], "full": ["--dangerously-bypass-approvals-and-sandbox"]},
    "antigravity": {"auto": ["--mode", "accept-edits"], "full": ["--dangerously-skip-permissions"]},
}


async def stream_interactive_codex(prompt: str, model: str, session: str | None, cwd: Path,
                                   effort: str, fresh_prompt: Callable[[], str], cancel: asyncio.Event,
                                   memory: str | None = None) -> AsyncIterator[dict]:
    binary = find_bin("codex")
    if not binary:
        yield {"type": "error", "text": "Codex: CLI non installata."}
        return
    available = catalog("codex", binary)
    if not model and available:
        model = available[0]["id"]
    entry = next((item for item in available if item["id"] == model), None)
    if entry and effort not in entry["efforts"]:
        effort = ""
    async with aclosing(codex_app_server.stream(binary, prompt, model, session, cwd, effort, fresh_prompt, cancel,
                                                        memory_args("codex", memory))) as events:
        async for event in events:
            yield event


# Memoria: tutte le CLI usano i file di Lumen tramite il server MCP «lumen-memoria» e non la propria memoria
# (auto-memory di Claude Code, memories di Codex). memory: "write" (chat), "read" (proposte in background) o None.
MEMORY_SERVER = "lumen-memoria"


def memory_server(mode: str) -> dict:
    import sys
    from .config import DATA_DIR
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")  # niente finestra di console per il processo figlio
    if os.name == "nt" and quiet.is_file():
        python = quiet
    backend = Path(__file__).resolve().parent.parent
    args = ["-m", "lumen.memory_mcp"] + (["--read-only"] if mode == "read" else [])
    env = {"LUMEN_DATA": str(DATA_DIR), "PYTHONPATH": str(backend), "PYTHONIOENCODING": "utf-8"}
    return {"command": str(python), "args": args, "env": env}


def _toml(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k} = {_toml(v)}" for k, v in value.items()) + "}"
    return json.dumps(value, ensure_ascii=False)


def memory_args(pid: str, memory: str | None) -> list[str]:
    server = memory_server(memory) if memory else None
    if pid == "claude":
        out = ["--settings", json.dumps({"autoMemoryEnabled": False})]
        if server:
            config = {"mcpServers": {MEMORY_SERVER: {"type": "stdio", **server}}}
            out += ["--mcp-config", json.dumps(config, ensure_ascii=False), f"--allowedTools=mcp__{MEMORY_SERVER}"]
        return out
    if pid == "codex":
        out = ["-c", "features.memories=false"]
        if server:
            key = "mcp_servers." + MEMORY_SERVER.replace("-", "_")
            out += ["-c", f"{key}.command={_toml(server['command'])}", "-c", f"{key}.args={_toml(server['args'])}",
                    "-c", f"{key}.env={_toml(server['env'])}", "-c", f'{key}.default_tools_approval_mode="approve"']
        return out
    if server:  # antigravity: impostazioni della sola sessione
        return ["--settings", json.dumps({"mcpServers": {MEMORY_SERVER: server}}, ensure_ascii=False)]
    return []


def _cmd(pid: str, binary: str, model: str, effort: str, session: str | None, perm: str = "ask",
         memory: str | None = None) -> list[str]:
    flags = PERMISSION_FLAGS.get(pid, {}).get("auto" if perm == "smart" else perm, [])
    if pid == "claude":
        cmd = [binary, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages", *flags,
               *memory_args(pid, memory)]
        if session:
            cmd += ["--resume", session]
        if model:
            cmd += ["--model", model]
        if effort:
            cmd += ["--effort", effort]
    elif pid == "codex":
        cmd = [binary, "exec"]
        if session:
            cmd += ["resume", session]
        cmd += ["--json", "--skip-git-repo-check", *flags, *memory_args(pid, memory)]
        if model:
            cmd += ["-m", model]
        if effort:
            # valore senza virgolette: codex lo legge come stringa se non è TOML valido
            cmd += ["-c", f"model_reasoning_effort={effort}"]
        cmd.append("-")
    else:  # antigravity: il prompt arriva da stdin come evento stream-json (niente -p, verrebbe ignorato)
        cmd = [binary, "--input-format", "stream-json", "--output-format", "stream-json", *flags, *memory_args(pid, memory)]
        if session:
            cmd += ["--conversation", session]
        if model:
            # in agy l'effort fa parte dello slug del modello
            cmd += ["--model", f"{model}-{effort}" if effort else model]
        elif effort:
            cmd += ["--effort", effort]
    return cmd


async def stream(pid: str, prompt: str, model: str, session: str | None, cwd: Path,
                 effort: str = "", perm: str = "ask", memory: str | None = None) -> AsyncIterator[dict[str, Any]]:
    """Eventi: {type: token|reasoning|tool|session|error|done, ...}"""
    pid = ALIASES.get(pid, pid)
    binary = find_bin(pid)
    if not binary:
        yield {"type": "error", "text": f"{PROVIDERS[pid]['name']}: CLI non installata. Installa con: "
                                        f"{PROVIDERS[pid]['install']}"}
        return
    if pid != "claude":
        models = catalog(pid, binary)
        if not model and models:
            model = models[0]["id"]  # lo stesso che l'interfaccia mostra come selezionato
        entry = next((m for m in models if m["id"] == model), None)
        if entry and effort and effort not in entry["efforts"]:
            effort = ""
        if pid == "antigravity" and entry and entry["efforts"] and not effort:
            effort = entry["default_effort"] or entry["efforts"][-1]  # in agy lo slug include sempre il livello
    cmd = _cmd(pid, binary, model, effort, session, perm, memory)
    if pid == "antigravity":
        # Chiudere stdin dopo l'unico messaggio fa terminare agy a fine turno
        payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    else:
        payload = prompt
    state: dict[str, Any] = {}
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()
    process_lock = threading.Lock()
    proc = None
    closed = False

    def worker():
        nonlocal proc
        try:
            with tempfile.TemporaryFile() as stderr:
                child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                                         cwd=str(cwd), creationflags=CREATE_NO_WINDOW)
                try:
                    with process_lock:
                        if closed:
                            return
                        proc = child
                    loop.call_soon_threadsafe(q.put_nowait, ("proc", child))
                    assert child.stdin and child.stdout
                    child.stdin.write(payload.encode("utf-8"))
                    child.stdin.close()
                    for raw in iter(child.stdout.readline, b""):
                        loop.call_soon_threadsafe(q.put_nowait, ("line", raw.decode("utf-8", errors="replace")))
                    code = child.wait()
                    pos = stderr.seek(0, os.SEEK_END)
                    stderr.seek(max(0, pos - 4096))
                    err = stderr.read().decode("utf-8", errors="replace")
                    loop.call_soon_threadsafe(q.put_nowait, ("end", (code, err)))
                finally:
                    if child.poll() is None:
                        child.kill()
                    child.wait()
                    child.stdin.close()
                    child.stdout.close()
        except Exception as e:  # noqa: BLE001
            loop.call_soon_threadsafe(q.put_nowait, ("end", (-1, str(e))))

    threading.Thread(target=worker, daemon=True).start()
    got_text = False
    try:
        while True:
            kind, val = await q.get()
            if kind == "proc":
                yield {"type": "proc", "proc": val}
                continue
            if kind == "end":
                code, err = val
                if code != 0:
                    yield {"type": "error", "text": (err or f"La CLI è terminata con codice {code}").strip()[-1500:]}
                yield {"type": "done", "ok": code == 0}
                return
            line = val.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                got_text = True
                yield {"type": "token", "text": val}
                continue
            if not isinstance(ev, dict):
                continue
            state["got_text"] = got_text
            for out in _parse(pid, ev, state):
                if out["type"] == "token":
                    got_text = True
                yield out
    finally:
        with process_lock:
            closed = True
            if proc and proc.poll() is None:
                proc.kill()


def _plan(items: Any) -> list[dict]:
    from .tools import normalize_plan
    return normalize_plan(items)


def _parse(pid: str, ev: dict, state: dict | None = None) -> list[dict]:
    if pid == "antigravity":
        return _parse_agy(ev, state if state is not None else {})
    t = ev.get("type")
    out: list[dict] = []
    if pid == "claude":
        if t == "system" and ev.get("session_id"):
            out.append({"type": "session", "id": ev["session_id"]})
        elif t == "stream_event":
            e = ev.get("event", {})
            if e.get("type") == "content_block_delta":
                d = e.get("delta", {})
                if d.get("type") == "text_delta":
                    out.append({"type": "token", "text": d.get("text", "")})
                elif d.get("type") == "thinking_delta":
                    out.append({"type": "reasoning", "text": d.get("thinking", "")})
        elif t == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "tool_use":
                    if c.get("name") == "TodoWrite":
                        out.append({"type": "plan", "items": _plan((c.get("input") or {}).get("todos"))})
                    out.append({"type": "tool", "name": c.get("name"), "args": c.get("input")})
        elif t == "result":
            if ev.get("session_id"):
                out.append({"type": "session", "id": ev["session_id"]})
            if ev.get("is_error"):
                out.append({"type": "error", "text": str(ev.get("result"))})
    elif pid == "codex":
        if t == "thread.started":
            out.append({"type": "session", "id": ev.get("thread_id")})
        elif t in ("item.completed", "item.started", "item.updated"):
            it = ev.get("item", {})
            kind = it.get("type") or it.get("item_type")
            if kind == "todo_list":
                out.append({"type": "plan", "items": _plan(it.get("items"))})
                return out
            if t == "item.completed" and kind in ("agent_message", "assistant_message"):
                out.append({"type": "token", "text": it.get("text", "")})
            elif t == "item.completed" and kind == "reasoning":
                out.append({"type": "reasoning", "text": it.get("text", "") + "\n"})
            elif t == "item.started" and kind in ("command_execution", "web_search", "mcp_tool_call", "file_change"):
                out.append({"type": "tool", "name": kind, "args": it.get("command") or it.get("query") or it})
        elif t in ("error", "turn.failed"):
            out.append({"type": "error", "text": json.dumps(ev.get("error") or ev.get("message") or ev)[:800]})
    return out


def _parse_agy(ev: dict, state: dict) -> list[dict]:
    """Antigravity CLI, --output-format stream-json: init, poi step_update, infine result."""
    kind = ev.get("event")
    out: list[dict] = []
    if kind == "init":
        if ev.get("conversation_id"):
            out.append({"type": "session", "id": ev["conversation_id"]})
    elif kind == "step_update":
        su = ev.get("step_update") or {}
        idx = su.get("step_index")
        stype = su.get("step_type")
        if stype == "agent_response" and su.get("text_delta"):
            # I delta dovrebbero essere incrementali; se un evento ripete il testo già ricevuto
            # (es. il DONE finale con il testo completo) si emette solo la parte nuova.
            texts = state.setdefault("texts", {})
            seen = texts.get(idx, "")
            d = su["text_delta"]
            if len(seen) >= 8 and d.startswith(seen):
                d = d[len(seen):]
                texts[idx] = su["text_delta"]
            else:
                texts[idx] = seen + d
            if d:
                out.append({"type": "token", "text": d})
        elif stype == "tool":
            done = state.setdefault("tools", set())
            info = su.get("tool_info") or {}
            name = su.get("tool_name") or info.get("name")
            if idx not in done and name and (info.get("parameters") is not None or su.get("state") == "DONE"):
                done.add(idx)
                out.append({"type": "tool", "name": name, "args": info.get("parameters")})
    elif kind == "result":
        r = ev.get("result") or {}
        if r.get("conversation_id"):
            out.append({"type": "session", "id": r["conversation_id"]})
        if not state.get("got_text") and not state.get("texts") and r.get("response"):
            out.append({"type": "token", "text": r["response"]})
        status = r.get("status")
        if status and status != "SUCCESS":
            err = r.get("error")
            msg = (err.get("message") if isinstance(err, dict) else err) or f"Antigravity: stato {status}"
            out.append({"type": "error", "text": str(msg)[:800]})
    return out
