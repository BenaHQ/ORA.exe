"""Server MCP «lumen-memoria» per le CLI cloud (Claude Code, Codex, Antigravity).

Dà ai modelli in abbonamento gli stessi strumenti di memoria dei modelli locali, sugli stessi file.
Avvio: python -m lumen.memory_mcp [--read-only]   (LUMEN_DATA nell'ambiente)
"""
from __future__ import annotations

import argparse
import functools

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import memory_files
from . import memory_guide as memory_rules

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
DELETE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)

DESCRIPTIONS = {
    "memory_read": "Legge un file della memoria dell'utente (percorso .md dall'indice) oppure, con una cartella "
                   "o un percorso vuoto, ne elenca i file con le descrizioni.",
    "memory_guide": "Regole della memoria (skill «memoria»): cosa salvare, in quale file e come scriverlo. "
                    "Chiamalo prima di modificare la memoria.",
    "memory_search": "Cerca nella memoria dell'utente e restituisce gli estratti con il percorso del file.",
    "memory_write": "Crea o riscrive per intero un file di memoria (.md) con name e description. "
                    "Solo su richiesta esplicita dell'utente.",
    "memory_append": "Aggiunge testo in fondo a un file di memoria o subito dopo il testo `after`. "
                     "Solo su richiesta esplicita dell'utente.",
    "memory_replace": "Sostituisce in un file di memoria il testo `old` (che deve comparire una sola volta) con `new`; "
                      "new vuoto lo cancella. Solo su richiesta esplicita dell'utente.",
    "memory_delete": "Elimina un file di memoria (resta nella cronologia di Lumen). Solo su richiesta esplicita dell'utente.",
}


def _guard(fn):
    @functools.wraps(fn)
    def call(*args, **kwargs) -> str:
        try:
            return fn(*args, **kwargs)
        except (ValueError, LookupError, OSError) as e:
            return f"Errore: {e}"
    return call


def memory_read(path: str = "") -> str:
    return memory_files.read_text(path)[0]


def memory_guide() -> str:
    return memory_rules.text()


def memory_search(query: str) -> str:
    # solo ricerca lessicale: il modello per gli embedding resta nel processo principale di Lumen
    return memory_files.search_text(query, semantic=False)[0]


def memory_write(path: str, content: str, description: str = "", name: str = "") -> str:
    out = memory_files.apply({"op": "write", "path": path, "text": content, "description": description, "name": name})
    return f"Salvato {out['path']}."


def memory_append(path: str, text: str, after: str = "") -> str:
    out = memory_files.apply({"op": "append", "path": path, "text": text, "after": after})
    return f"Aggiunto a {out['path']}."


def memory_replace(path: str, old: str, new: str = "") -> str:
    out = memory_files.apply({"op": "replace", "path": path, "old": old, "new": new})
    return f"Modificato {out['path']}."


def memory_delete(path: str) -> str:
    out = memory_files.apply({"op": "delete", "path": path})
    return f"Eliminato {out['path']}."


def build(*, read_only: bool) -> MCPServer:
    server = MCPServer("lumen-memoria", instructions=(
        "Memoria dell'utente gestita da Lumen: file Markdown per argomento. Usala al posto di qualsiasi memoria personale. "
        "Modificala solo quando l'utente lo chiede esplicitamente."))
    tools = [(memory_read, READ), (memory_search, READ), (memory_guide, READ)]
    if not read_only:
        tools += [(memory_write, WRITE), (memory_append, WRITE), (memory_replace, WRITE), (memory_delete, DELETE)]
    for fn, annotations in tools:
        server.add_tool(_guard(fn), name=fn.__name__, description=DESCRIPTIONS[fn.__name__], annotations=annotations)
    return server


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--read-only", action="store_true")
    args = parser.parse_args()
    memory_files.init()
    build(read_only=args.read_only).run("stdio")


if __name__ == "__main__":
    main()
