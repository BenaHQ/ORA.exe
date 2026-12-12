"""File privato della memoria: un solo file Markdown che leggono e modificano solo i modelli locali.

Sta fuori dalla cartella della memoria (niente indice, ricerca, embedding né server MCP delle CLI) ed è
cifrato con DPAPI di Windows, legato all'account utente: chi copia la cartella dei dati non lo legge.
Le versioni precedenti restano cifrate in `history/` come per gli altri file.
"""
from __future__ import annotations

import ctypes
import ipaddress
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit

from . import memory_files

PATH = "private.md"
NAME = "private"
DESCRIPTION = "Private data (credentials, personal details) readable only by local models"
TOOLS = frozenset({"private_read", "private_append", "private_replace"})
WRITE_TOOLS = frozenset({"private_append", "private_replace"})
REDACTED = "[Contenuto del file privato: visibile solo ai modelli locali.]"
REDACTED_REPLY = "[Risposta basata sul file privato della memoria: visibile solo ai modelli locali.]"
ENTROPY = b"lumen-memoria-privata"
MAGIC = b"LMP1"


def folder() -> Path:
    return memory_files.ROOT.parent / "memory-private"


def _file() -> Path:
    return folder() / "private.bin"


# ---------------------------------------------------------------- cifratura
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt = ctypes.windll.crypt32  # type: ignore[attr-defined]
    source, _keep = _blob(data)
    entropy, _keep2 = _blob(ENTROPY)
    out = _Blob()
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    # 0x1 = CRYPTPROTECT_UI_FORBIDDEN: nessuna finestra di Windows.
    if not fn(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out)):
        raise OSError("Impossibile " + ("cifrare" if protect else "decifrare") + " il file privato con l'account di Windows.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)  # type: ignore[attr-defined]


def encrypted() -> bool:
    return sys.platform == "win32"


def _seal(text: str) -> bytes:
    data = text.encode("utf-8")
    return MAGIC + (_dpapi(data, True) if encrypted() else data)


def _open(raw: bytes) -> str:
    if not raw.startswith(MAGIC):
        raise OSError("File privato non riconosciuto.")
    data = raw[len(MAGIC):]
    return (_dpapi(data, False) if encrypted() else data).decode("utf-8")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(_seal(text))
    os.replace(tmp, path)


# ---------------------------------------------------------------- lettura e modifiche
def raw_text() -> str | None:
    path = _file()
    return _open(path.read_bytes()) if path.is_file() else None


def read() -> dict:
    """Stato e contenuto del file privato (vuoto se non esiste ancora)."""
    text = raw_text()
    meta, body = memory_files.parse(text) if text is not None else ({}, "")
    stat = _file().stat() if text is not None else None
    return {"path": PATH, "name": meta.get("name") or NAME, "description": meta.get("description") or DESCRIPTION,
            "body": body, "text": text or "", "exists": text is not None, "encrypted": encrypted(),
            "size": len((text or "").encode()), "mtime": stat.st_mtime if stat else None}


def read_text() -> str:
    item = read()
    if not item["exists"] or not item["body"].strip():
        return "Il file privato è vuoto."
    return f"# {PATH} (privato: solo modelli locali)\n\n{item['body'].strip()}"


def plan(change: dict) -> tuple[str | None, str | None]:
    op = change.get("op")
    if op not in ("write", "append", "replace"):
        raise ValueError("Sul file privato si può solo scrivere, aggiungere o sostituire testo.")
    before = raw_text()
    if before is None:
        before = memory_files.render({"name": NAME, "description": DESCRIPTION}, "")
    return before, memory_files.edit_text(op, PATH, before, {**change, "name": NAME, "description": DESCRIPTION})


def preview(change: dict) -> dict:
    try:
        before, after = plan(change)
    except (ValueError, OSError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "path": PATH, "before": before, "after": after}


def _snapshot(text: str) -> None:
    history = folder() / "history"
    history.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
    _write(history / f"{stamp}.bin", text)
    for extra in sorted(history.glob("*.bin"))[:-memory_files.HISTORY_KEEP]:
        extra.unlink(missing_ok=True)


def apply(change: dict) -> dict:
    before, after = plan(change)
    changed = after != before
    if changed and after is not None:
        if _file().is_file():
            _snapshot(raw_text() or "")
        _write(_file(), after)
    return {"path": PATH, "op": change.get("op"), "changed": changed}


def save(body: str) -> dict:
    return apply({"op": "write", "text": body})


def history() -> list[dict]:
    items = []
    for f in sorted((folder() / "history").glob("*.bin"), reverse=True):
        st = f.stat()
        items.append({"id": f.stem, "mtime": st.st_mtime, "size": st.st_size})
    return items


def version(vid: str) -> dict:
    path = folder() / "history" / f"{vid}.bin"
    if not vid.replace("-", "").isdigit() or not path.is_file():
        raise LookupError("Versione non trovata.")
    meta, body = memory_files.parse(_open(path.read_bytes()))
    return {"id": vid, "body": body, "description": meta.get("description", "")}


def restore(vid: str) -> dict:
    return save(version(vid)["body"])


# ---------------------------------------------------------------- chi può vederlo
def _loopback(url: str) -> bool:
    host = (urlsplit(url).hostname or "").strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def trusted_endpoint(endpoint) -> bool:
    """Una connessione API conta come locale solo se punta a questo computer (es. Unsloth Studio, LM Studio)."""
    return bool(endpoint) and _loopback(getattr(endpoint, "base_url", "") or "")


def trusted(api_model) -> bool:
    """True per il motore locale di Lumen e per le connessioni API su localhost; mai per le CLI cloud."""
    return api_model is None or trusted_endpoint(api_model[0])


def trusted_choice(choice: str) -> bool:
    if choice == "local":
        return True
    if choice.startswith("api:"):
        from . import api_endpoints
        try:
            return trusted_endpoint(api_endpoints.selected(choice)[0])
        except LookupError:
            return False
    return False


def redact(messages: list[dict]) -> list[dict]:
    """Toglie dalla cronologia ciò che viene dal file privato, prima di mandarla a un modello non locale.

    Si oscurano i risultati e gli argomenti degli strumenti privati e, nello stesso turno, le risposte successive
    (possono citarne il contenuto)."""
    out, tainted = [], False
    for m in messages:
        if m["role"] == "user":
            tainted = False
            out.append(m)
            continue
        m = dict(m)
        if m["role"] == "tool" and m.get("name") in TOOLS:
            m["content"] = REDACTED
            tainted = True
        elif m["role"] == "assistant":
            calls = m.get("tool_calls") or []
            if tainted and m.get("content"):
                m["content"] = REDACTED_REPLY
            if any(c.get("name") in TOOLS for c in calls):
                m["tool_calls"] = [{**c, "arguments": "{}"} if c.get("name") in TOOLS else c for c in calls]
                tainted = True
            if tainted:
                m.pop("_native", None)
        out.append(m)
    return out
