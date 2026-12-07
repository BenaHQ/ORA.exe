"""Client MCP: server stdio o HTTP configurati in data/mcp.json (stesso formato di Claude)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
from contextlib import AsyncExitStack
from urllib.parse import urlsplit

from .config import DATA_DIR

MCP_PATH = DATA_DIR / "mcp.json"


def load_config() -> dict:
    if MCP_PATH.exists():
        try:
            cfg = json.loads(MCP_PATH.read_text("utf-8"))
            if isinstance(cfg, dict) and isinstance(cfg.get("mcpServers"), dict):
                return cfg
        except (OSError, ValueError):
            pass
    return {"mcpServers": {}}


def save_config(cfg: dict) -> None:
    if not isinstance(cfg.get("mcpServers"), dict):
        raise ValueError("Il JSON deve contenere un oggetto 'mcpServers'.")
    for name, spec in cfg["mcpServers"].items():
        if not name.strip() or not isinstance(spec, dict):
            raise ValueError("Ogni server MCP deve avere un nome e una configurazione.")
        if type(spec.get("disabled", False)) is not bool:
            raise ValueError(f"{name}: 'disabled' deve essere un valore booleano.")
        if spec.get("disabled"):
            continue
        if spec.get("url"):
            url = spec["url"]
            parsed = urlsplit(url) if isinstance(url, str) else None
            if not parsed or parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError(f"{name}: inserisci un URL HTTP o HTTPS valido.")
            _validate_strings(name, "headers", spec.get("headers"))
        else:
            if not isinstance(spec.get("command"), str) or not spec["command"].strip():
                raise ValueError(f"{name}: inserisci il comando del server locale.")
            args = spec.get("args", [])
            if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                raise ValueError(f"{name}: 'args' deve essere una lista di stringhe.")
            _validate_strings(name, "env", spec.get("env"))
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".mcp-", suffix=".tmp",
                                     dir=MCP_PATH.parent, delete=False) as handle:
        tmp = MCP_PATH.with_name(os.path.basename(handle.name))
        try:
            json.dump(cfg, handle, indent=2, ensure_ascii=False, allow_nan=False)
            handle.close()
            tmp.replace(MCP_PATH)
        finally:
            handle.close()
            tmp.unlink(missing_ok=True)


def _validate_strings(server: str, field: str, value) -> None:
    if value is not None and (not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values())):
        raise ValueError(f"{server}: '{field}' deve essere un oggetto con valori di testo.")


def project_servers(project: dict | None) -> list[str] | None:
    value = (project or {}).get("mcp_servers")
    if value is None or isinstance(value, list):
        return value
    try:
        selected = json.loads(value)
    except (TypeError, ValueError):
        return []
    return selected if isinstance(selected, list) else []


def tool_alias(server: str, name: str) -> str:
    legacy = f"mcp__{server}__{name}"
    if "__" not in server and not server.endswith("_") and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", legacy):
        return legacy
    slug = re.sub(r"[^a-zA-Z0-9-]+", "-", f"{server}-{name}").strip("-")[:31]
    digest = hashlib.sha256(json.dumps([server, name]).encode()).hexdigest()[:24]
    return f"mcp__id_{slug}-{digest}"


class Server:
    def __init__(self, name: str, spec: dict) -> None:
        self.name, self.spec = name, spec
        self.session = None
        self.tools: list[dict] = []
        self.status, self.error = "stopped", None
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._ready = asyncio.Event()

    async def start(self) -> None:
        self.status = "starting"
        self._task = asyncio.create_task(self._run())
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=45)
        except asyncio.TimeoutError:
            await self.stop()
            self.status, self.error = "error", "Timeout durante la connessione"

    async def _run(self) -> None:
        try:
            from mcp import ClientSession, StdioServerParameters, stdio_client
            from mcp.types import PaginatedRequestParams

            async with AsyncExitStack() as stack:
                if self.spec.get("url"):
                    import httpx2
                    from mcp.client.streamable_http import streamable_http_client

                    http = await stack.enter_async_context(httpx2.AsyncClient(
                        headers=self.spec.get("headers") or None, timeout=httpx2.Timeout(30.0, read=300.0)))
                    transport = streamable_http_client(self.spec["url"], http_client=http)
                else:
                    cmd = self.spec["command"]
                    transport = stdio_client(StdioServerParameters(
                        command=shutil.which(cmd) or cmd, args=self.spec.get("args", []),
                        cwd=self.spec.get("cwd"), env={**os.environ, **(self.spec.get("env") or {})}))
                streams = await stack.enter_async_context(transport)
                read, write = streams[0], streams[1]
                session = await stack.enter_async_context(ClientSession(read, write))
                initialized = await session.initialize()
                tools = {}
                if initialized.capabilities.tools is not None:
                    page = await session.list_tools()
                    seen = set()
                    while True:
                        tools.update((t.name, {"name": t.name, "description": t.description or "",
                                               "input_schema": t.input_schema}) for t in page.tools)
                        cursor = page.next_cursor
                        if cursor is None:
                            break
                        if cursor in seen or len(seen) >= 63:
                            raise ValueError("Paginazione del catalogo MCP non valida.")
                        seen.add(cursor)
                        page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
                self.tools = list(tools.values())
                self.session = session
                self.status, self.error = "running", None
                self._ready.set()
                await self._stop.wait()
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if hasattr(e, "exceptions"):
                msg = "; ".join(str(x) for x in e.exceptions)  # type: ignore[attr-defined]
            self.status, self.error = "error", msg or e.__class__.__name__
        finally:
            self.session = None
            self.tools = []
            if self.status in ("starting", "running"):
                self.status = "stopped"
            self._ready.set()

    async def stop(self) -> None:
        self._stop.set()
        if self._task and not self._task.done():
            if self.status == "starting":
                self._task.cancel()
            else:
                _, pending = await asyncio.wait([self._task], timeout=10)
                for task in pending:
                    task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def call(self, tool: str, args: dict) -> str:
        if not self.session:
            raise RuntimeError(f"Server MCP '{self.name}' non connesso")
        res = await self.session.call_tool(tool, args)
        parts = []
        for c in res.content:
            if c.type == "text":
                parts.append(c.text)
            else:
                parts.append(f"[{c.type}]")
        if res.structured_content is not None and not any(c.type == "text" for c in res.content):
            parts.append(json.dumps(res.structured_content, ensure_ascii=False))
        text = "\n".join(parts)
        return ("ERRORE: " + text) if res.is_error else text


class MCPManager:
    def __init__(self) -> None:
        self.servers: dict[str, Server] = {}
        self._lock = asyncio.Lock()

    async def reload(self, config: dict | None = None, *, force: bool = False) -> None:
        async with self._lock:
            if config is not None:
                save_config(config)
            await self._sync(load_config()["mcpServers"], force=force)

    async def configure(self, name: str, *, add: dict | None = None, disabled: bool | None = None) -> None:
        async with self._lock:
            config = load_config()
            servers = config["mcpServers"]
            if add is not None:
                if name in servers:
                    raise ValueError(f"Esiste già un server MCP con nome '{name}'.")
                servers[name] = add
            else:
                spec = servers.get(name)
                if not isinstance(spec, dict):
                    raise ValueError(f"Server MCP '{name}' non trovato o con configurazione non valida.")
                spec["disabled"] = disabled
            save_config(config)
            await self._sync(servers)

    async def _sync(self, config: dict, *, force: bool = False) -> None:
        old = self.servers
        current, start = {}, []
        for name, spec in config.items():
            existing = old.get(name)
            if not force and existing and existing.spec == spec:
                current[name] = existing
                continue
            srv = Server(name, spec)
            current[name] = srv
            if not isinstance(spec, dict):
                srv.status, srv.error = "error", "Configurazione del server MCP non valida."
            elif spec.get("disabled"):
                srv.status = "disabled"
            else:
                start.append(srv)
        retired = [s for name, s in old.items() if current.get(name) is not s]
        self.servers = current
        await asyncio.gather(*(s.stop() for s in retired))
        await asyncio.gather(*(s.start() for s in start))

    async def close(self) -> None:
        async with self._lock:
            await asyncio.gather(*(s.stop() for s in self.servers.values()))
            self.servers = {}

    def status(self) -> list[dict]:
        return [{"name": s.name, "status": s.status, "error": s.error, "tools": s.tools,
                 "transport": "http" if isinstance(s.spec, dict) and s.spec.get("url") else "stdio"}
                for s in self.servers.values()]

    def _routes(self, servers: list[str] | None = None):
        for s in self.servers.values():
            if s.status != "running" or (servers is not None and s.name not in servers):
                continue
            for t in s.tools:
                yield tool_alias(s.name, t["name"]), s, t

    def tool_specs(self, servers: list[str] | None = None) -> list[dict]:
        return [{"type": "function", "function": {
            "name": alias, "description": f"[MCP {server.name}] {tool['description']}"[:1024],
            "parameters": tool["input_schema"],
        }} for alias, server, tool in self._routes(servers)]

    def bindings(self, names: set[str]) -> dict[str, Server]:
        return {alias: server for alias, server, _ in self._routes() if alias in names}

    def resolve(self, name: str):
        return next(((server, tool["name"]) for alias, server, tool in self._routes() if alias == name), None)

    async def call(self, full_name: str, args: dict) -> str:
        route = self.resolve(full_name)
        if route is None:
            raise RuntimeError("Lo strumento MCP non è più disponibile.")
        srv, tool = route
        return await srv.call(tool, args)


mcp_manager = MCPManager()
