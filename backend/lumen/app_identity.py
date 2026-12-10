"""Identità del backend per la shell desktop: chi ascolta su questa porta è davvero Lumen?

All'avvio il backend scrive DATA_DIR/run/backend.json (pid, porta, token casuale). La shell legge il file,
controlla dal sistema che la porta appartenga a quel pid e poi invia solo un nonce: il backend risponde
con HMAC(token, nonce). Il token non viaggia mai sulla rete, quindi non arriva a un processo non verificato.
Lo spegnimento richiede l'HMAC su un nonce emesso dal backend stesso, valido una volta e per 30 secondi.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path

from .config import DATA_DIR

RUN_FILE = DATA_DIR / "run" / "backend.json"
NONCE = re.compile(r"^[0-9a-f]{32,128}$")
SHUTDOWN_TTL = 30

_token = secrets.token_hex(32)
_shutdown_nonces: dict[str, float] = {}


def sign(purpose: str, nonce: str, token: str | None = None) -> str:
    return hmac.new((token or _token).encode(), f"{purpose}:{nonce}".encode(), hashlib.sha256).hexdigest()


def valid_nonce(nonce: str) -> bool:
    return bool(NONCE.match(nonce or ""))


def write_run_file(port: int, path: Path = RUN_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"pid": os.getpid(), "port": port, "token": _token, "started": time.time()}), encoding="utf-8")
    os.replace(tmp, path)


def remove_run_file(path: Path = RUN_FILE) -> None:
    """Toglie il file solo se è ancora quello di questo processo."""
    with contextlib.suppress(Exception):
        if json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()


def identity(nonce: str) -> dict:
    if not valid_nonce(nonce):
        raise ValueError("nonce non valido")
    return {"app": "lumen", "pid": os.getpid(), "proof": sign("identity", nonce)}


def new_shutdown_nonce() -> str:
    now = time.time()
    for n, t in list(_shutdown_nonces.items()):
        if now - t > SHUTDOWN_TTL:
            _shutdown_nonces.pop(n, None)
    nonce = secrets.token_hex(16)
    _shutdown_nonces[nonce] = now
    return nonce


def check_shutdown(nonce: str, proof: str) -> bool:
    issued = _shutdown_nonces.pop(nonce or "", None)
    if issued is None or time.time() - issued > SHUTDOWN_TTL:
        return False
    return hmac.compare_digest(sign("shutdown", nonce), proof or "")
