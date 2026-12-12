"""Canale verso la shell desktop (Tauri): il backend chiede, la shell esegue sulle viste native del browser.

La shell apre un WebSocket su /api/shell/link; il backend manda un nonce e accetta la connessione solo se la
risposta è HMAC(token, "link:" + nonce) con il token di questo processo (app_identity). Un solo canale attivo:
uno nuovo e valido sostituisce il precedente.
"""
from __future__ import annotations

import asyncio
import hmac
import itertools
import json
import secrets

from . import app_identity


class ShellError(RuntimeError):
    """La shell non è collegata o ha risposto con un errore."""


class ShellLink:
    def __init__(self) -> None:
        self._ws = None
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._send_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._ws is not None

    async def serve(self, ws) -> None:
        """Gestisce una connessione dalla shell (chiamato dall'endpoint WebSocket)."""
        await ws.accept()
        nonce = secrets.token_hex(32)
        await ws.send_text(json.dumps({"nonce": nonce}))
        try:
            hello = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
        except Exception:
            await ws.close(code=4401)
            return
        expected = app_identity.sign("link", nonce)
        if not hmac.compare_digest(str(hello.get("proof", "")), expected):
            await ws.close(code=4403)
            return
        old, self._ws = self._ws, ws
        if old is not None:
            self._fail_pending("canale sostituito")
            with _quiet():
                await old.close()
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                fut = self._pending.pop(msg.get("id"), None)
                if fut and not fut.done():
                    if msg.get("ok"):
                        fut.set_result(msg.get("result"))
                    else:
                        fut.set_exception(ShellError(str(msg.get("error") or "errore della shell")))
        except Exception:
            pass
        finally:
            if self._ws is ws:
                self._ws = None
                self._fail_pending("la shell si è scollegata")

    def _fail_pending(self, why: str) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ShellError(why))
        self._pending.clear()

    async def request(self, cmd: str, args: dict | None = None, timeout: float = 20) -> object:
        ws = self._ws
        if ws is None:
            raise ShellError("La shell desktop non è collegata.")
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            async with self._send_lock:
                await ws.send_text(json.dumps({"id": rid, "cmd": cmd, "args": args or {}}))
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as e:
            raise ShellError(f"la shell non ha risposto a {cmd}") from e
        finally:
            self._pending.pop(rid, None)

    async def cdp(self, tab: str, method: str, params: dict | None = None, timeout: float = 20) -> dict:
        return await self.request("cdp", {"tab": tab, "method": method, "params": params or {}}, timeout) or {}


class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return True


link = ShellLink()
