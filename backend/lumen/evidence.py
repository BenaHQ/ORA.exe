"""Testo inviato al modello e fonti associate alla risposta."""
import hashlib
import json
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Evidence:
    text: str
    sources: list[dict]
    artifacts: list[dict] = field(default_factory=list)
    source_context: dict = field(default_factory=dict)


def file_source(path: str, text: str, ordinal: int, *, page: int | None = None,
                ocr: bool = False, sha256: str | None = None) -> dict:
    digest = hashlib.sha256(json.dumps([path, page, sha256, text], ensure_ascii=False).encode()).hexdigest()[:32]
    return {"kind": "file", "ref": f"#file-{digest}", "title": path.replace("\\", "/").rsplit("/", 1)[-1],
            "path": path, "page": page, "ordinal": ordinal, "snippet": text, "ocr": ocr, "sha256": sha256}


def file_link(source: dict) -> str:
    ordinal, page = source["ordinal"], source["page"]
    label = f"Passaggio {ordinal}" + (f", pagina {page}" if page else "")
    return f"[{label}]({source['ref']})"
