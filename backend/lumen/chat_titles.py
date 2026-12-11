"""Titolo automatico delle chat scritto da un modello.

- Chat con un modello locale: lo scrive lo stesso modello, subito dopo la prima risposta.
- Chat cloud (CLI) o API: lo scrive il modello scelto in Impostazioni > Chat (un piccolo GGUF avviato a parte
  sulla CPU, oppure una connessione API), in parallelo al turno, senza aspettare la risposta.
Il titolo provvisorio (l'inizio del primo messaggio) resta se il modello non risponde o l'utente l'ha già cambiato.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx

from . import api_endpoints, db
from .config import CREATE_NO_WINDOW, find_llama_server, load_settings
from .engines import manager

log = logging.getLogger(__name__)

INSTRUCTIONS = ("Scrivi il titolo di questa conversazione: da 2 a 6 parole, nella lingua dell'utente, che dicano "
                "di cosa parla. Rispondi solo con il titolo: niente virgolette, niente punto finale, niente spiegazioni.")
MAX_TITLE = 60
MAX_HELPER_BYTES = 6 * 1024 ** 3  # per la scelta automatica: solo modelli piccoli, che si caricano in fretta
HELPER_IDLE_S = 120
TASKS: set[asyncio.Task] = set()


def settings() -> dict:
    chat = load_settings().get("chat", {})
    return {"auto_title": chat.get("auto_title", True) is not False, "title_model": chat.get("title_model") or ""}


def prompt(user: str, reply: str = "") -> str:
    text = f"Messaggio dell'utente:\n{user.strip()[:2000]}"
    if reply.strip():
        text += f"\n\nRisposta dell'assistente:\n{reply.strip()[:1500]}"
    return text


def clean(raw: str | None) -> str:
    """Prima riga utile della risposta, senza ragionamento, markdown, virgolette e punto finale."""
    text = re.sub(r"<think>.*?(</think>|$)", "", raw or "", flags=re.S | re.I)
    for line in text.splitlines():
        line = line.strip()
        while True:
            stripped = re.sub(r"^(#+|[*_`]+|titolo\s*:|title\s*:)\s*", "", line, flags=re.I).strip()
            if stripped == line:
                break
            line = stripped
        line = line.strip("*_`\"'«»“”‘’ ").rstrip(".").strip("*_`\"'«»“”‘’ ").strip()
        if line:
            return line[:MAX_TITLE].strip()
    return ""


def apply(chat_id: str, provisional: str, title: str) -> bool:
    """Scrive il titolo solo se la chat ha ancora quello provvisorio (non rinominata nel frattempo)."""
    if not title or title == provisional:
        return False
    c = db.conn()
    with c:
        cur = c.execute("UPDATE chats SET title=? WHERE id=? AND title=?", (title, chat_id, provisional))
    return cur.rowcount > 0


# ------------------------------------------------------------------ modello locale della chat
async def from_engine(user: str, reply: str) -> str:
    base = manager.base_url()
    if not base:
        return ""
    async with httpx.AsyncClient(timeout=45, trust_env=False) as c:
        r = await c.post(f"{base}/chat/completions", json={
            "model": manager.state.get("served_id") or "local", "stream": False, "max_tokens": 40,
            "temperature": 0.2, "messages": [{"role": "system", "content": INSTRUCTIONS},
                                             {"role": "user", "content": prompt(user, reply)}],
            "chat_template_kwargs": {"enable_thinking": False},
        })
        r.raise_for_status()
        return clean(r.json()["choices"][0]["message"].get("content", ""))


# ------------------------------------------------------------------ modello piccolo a parte (CPU)
class Helper:
    """llama-server dedicato ai titoli, solo CPU per non toccare la VRAM del modello della chat; si spegne da solo."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.process: subprocess.Popen | None = None
        self.path: Path | None = None
        self.port = 0
        self.key = ""
        self.last_use = 0.0

    def _stop(self) -> None:
        process, self.process, self.path = self.process, None, None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()

    def close(self) -> None:
        with self.lock:
            self._stop()

    def release_idle(self) -> None:
        with self.lock:
            if self.process and time.monotonic() - self.last_use > HELPER_IDLE_S:
                self._stop()

    def _start(self, path: Path) -> None:
        binary = find_llama_server()
        if not binary:
            raise RuntimeError("llama.cpp non è installato.")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.key = secrets.token_urlsafe(24)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("LLAMA_ARG_", "MTMD_"))}
        threads = str(max(2, min(8, (os.cpu_count() or 4) // 2)))
        command = [binary, "-m", str(path), "--host", "127.0.0.1", "--port", str(self.port), "--api-key", self.key,
                   "--log-disable", "--device", "none", "-ngl", "0", "-t", threads, "-np", "1", "-c", "4096",
                   "--no-warmup", "--jinja"]
        self.process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        deadline = time.monotonic() + 60
        with httpx.Client(trust_env=False) as c:
            while time.monotonic() < deadline and self.process.poll() is None:
                try:
                    if c.get(f"http://127.0.0.1:{self.port}/health", timeout=0.5).status_code == 200:
                        self.path = path
                        return
                except httpx.RequestError:
                    pass
                time.sleep(0.15)
        self._stop()
        raise RuntimeError("Avvio del modello per i titoli non riuscito.")

    def complete(self, path: Path, text: str) -> str:
        with self.lock:
            if self.path != path or self.process is None or self.process.poll() is not None:
                self._stop()
                self._start(path)
            r = httpx.post(f"http://127.0.0.1:{self.port}/v1/chat/completions", trust_env=False, timeout=45,
                           headers={"Authorization": f"Bearer {self.key}"}, json={
                               "stream": False, "max_tokens": 40, "temperature": 0.2,
                               "messages": [{"role": "system", "content": INSTRUCTIONS},
                                            {"role": "user", "content": text}],
                               "chat_template_kwargs": {"enable_thinking": False}})
            r.raise_for_status()
            self.last_use = time.monotonic()
            timer = threading.Timer(HELPER_IDLE_S + 1, self.release_idle)
            timer.daemon = True
            timer.start()
            return clean(r.json()["choices"][0]["message"].get("content", ""))


helper = Helper()


def _chat_ggufs() -> list[dict]:
    from . import models_hub
    out = []
    for m in models_hub.scan_local():
        meta = m.get("meta") or {}
        if m.get("load_error") or not meta.get("architecture") or m.get("kind") in ("audio", "transcription", "image", "embedding"):
            continue
        out.append(m)
    return out


def helper_model(choice: str) -> Path | None:
    """GGUF da usare: quello scelto, oppure il modello di chat installato più piccolo (sotto i 6 GB)."""
    models = _chat_ggufs()
    if choice:
        found = next((m for m in models if m["id"] == choice), None)
        return Path(found["path"]) if found else None
    small = sorted((m for m in models if 0 < (m.get("size") or 0) <= MAX_HELPER_BYTES), key=lambda m: m["size"])
    return Path(small[0]["path"]) if small else None


async def from_choice(user: str, api_model: tuple[api_endpoints.Endpoint, str] | None) -> str:
    choice = settings()["title_model"]
    if choice.startswith("api:"):
        selected = api_endpoints.selected(choice)
        return clean(await api_endpoints.summarize(*selected, prompt(user), instructions=INSTRUCTIONS, max_tokens=40))
    path = await asyncio.to_thread(helper_model, choice)
    if path is not None:
        return await asyncio.to_thread(helper.complete, path, prompt(user))
    if api_model is not None:  # nessun modello piccolo installato: lo scrive la stessa connessione API
        return clean(await api_endpoints.summarize(*api_model, prompt(user), instructions=INSTRUCTIONS, max_tokens=40))
    return ""


def start_parallel(chat_id: str, provisional: str, user: str,
                   api_model: tuple[api_endpoints.Endpoint, str] | None) -> None:
    """Chat cloud o API: il titolo si scrive mentre il modello principale lavora."""
    async def work() -> None:
        try:
            title = await from_choice(user, api_model)
        except Exception as e:  # noqa: BLE001
            log.info("Titolo automatico non riuscito: %s", e)
            return
        if apply(chat_id, provisional, title):
            from . import turns
            job = turns.JOBS.get(chat_id)
            if job is not None:
                job.publish({"type": "title", "title": title})
            turns.activity_changed()

    task = asyncio.create_task(work())
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


def last_reply(chat_id: str) -> str:
    row = db.row("SELECT content FROM messages WHERE chat_id=? AND role='assistant' AND active=1 "
                 "AND content<>'' ORDER BY created DESC LIMIT 1", (chat_id,))
    return (row or {}).get("content") or ""
