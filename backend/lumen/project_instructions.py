"""Istruzioni facoltative nella radice di un progetto."""
from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from . import folder_access, tools


FILE_NAMES = ("AGENTS.md", "CLAUDE.md")
MAX_BYTES = 16 * 1024
STATUS_MESSAGES = {
    "missing": "Il file non è presente nella radice del progetto.",
    "forbidden": "Il file è bloccato dai permessi di lettura o punta a un altro percorso.",
    "too_large": "Il file supera il limite di 16 KiB.",
    "unreadable": "Serve un file di testo UTF-8 leggibile.",
    "changed": "Il file è cambiato durante la lettura. Riprova.",
    "empty": "Il file è vuoto.",
}


@dataclass(frozen=True, slots=True)
class Instructions:
    name: str | None
    status: str
    text: str = ""

    def prompt(self) -> str:
        if self.status != "ready":
            return ""
        return ("## Convenzioni dalla cartella del progetto\n"
                "Usa queste istruzioni dove pertinenti alla richiesta. Dai precedenza alle richieste dell’utente, "
                "al piano approvato e ai permessi della chat.\n"
                + json.dumps({"file": self.name, "istruzioni": self.text}, ensure_ascii=False))


def read(project: dict | None) -> Instructions:
    name = (project or {}).get("instructions_file")
    if name not in FILE_NAMES:
        return Instructions(None, "disabled")
    try:
        root = tools.workspace_root("", project).resolve()
        relative = Path(name)
        policy = folder_access.for_project(project)
        if policy and not policy.allows(relative):
            raise PermissionError
        path = folder_access.direct_target(root, relative)
        initial = path.lstat()
        if not stat.S_ISREG(initial.st_mode):
            return Instructions(name, "unreadable")
        if initial.st_size > MAX_BYTES:
            return Instructions(name, "too_large")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(initial, opened):
                return Instructions(name, "changed")
            raw = stream.read(MAX_BYTES + 1)
            final = os.fstat(stream.fileno())
            current = folder_access.direct_target(root, relative).stat()
            if (not os.path.samestat(final, current) or final.st_size != opened.st_size
                    or final.st_mtime_ns != opened.st_mtime_ns or final.st_ctime_ns != opened.st_ctime_ns):
                return Instructions(name, "changed")
        if len(raw) > MAX_BYTES:
            return Instructions(name, "too_large")
        text = raw.decode("utf-8-sig").strip()
        if "\x00" in text:
            return Instructions(name, "unreadable")
        return Instructions(name, "ready", text) if text else Instructions(name, "empty")
    except FileNotFoundError:
        return Instructions(name, "missing")
    except PermissionError:
        return Instructions(name, "forbidden")
    except (OSError, RuntimeError, ValueError):
        return Instructions(name, "unreadable")
