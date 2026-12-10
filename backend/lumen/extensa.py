"""Extensa: engine C++/CUDA per Qwen4-35B-A3B NVFP4 (safetensors) con drafter DFlash2.

Lumen trova l'eseguibile e i modelli nella cartella `extensa-local` accanto all'app (o nei percorsi
indicati in Impostazioni), avvia `extensa serve` e parla con il suo server compatibile OpenAI.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from .config import HOME, ROOT, load_settings

MODEL_PREFIX = "extensa-"
EXE = "extensa.exe" if os.name == "nt" else "extensa"

# Livelli di ragionamento accettati da Extensa (`--effort` / `reasoning_effort`).
REASONING = {"efforts": ["low", "high", "xhigh"], "off": "off", "toggle": False, "can_off": True, "default": "low"}


def _local_root() -> Path:
    return ROOT.parent / "extensa-local"


def _candidates() -> list[Path]:
    configured = load_settings()["engines"].get("extensa", {}).get("binary")
    out = [Path(configured)] if configured else []
    root = _local_root()
    if root.is_dir():
        out += sorted(root.glob(f"extensa-*/build/{EXE}"), reverse=True)
        out.append(root / "build" / EXE)
    out += [HOME / "extensa" / "build" / EXE, HOME / ".local" / "bin" / "extensa"]
    return out


def find_binary() -> str | None:
    for c in _candidates():
        if c.is_file():
            return str(c)
    return None


def models_dirs() -> list[Path]:
    configured = load_settings()["engines"].get("extensa", {}).get("models_dir")
    dirs = [Path(configured)] if configured else []
    binary = find_binary()
    if binary:
        # extensa-local/extensa-x.y/build/extensa.exe → extensa-local/models
        dirs.append(Path(binary).parent.parent.parent / "models")
    dirs.append(_local_root() / "models")
    seen, out = set(), []
    for d in dirs:
        key = str(d.resolve()).lower() if d.exists() else str(d).lower()
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def runtime_dirs(binary: str) -> list[str]:
    """CUDA e runtime MSVC portabili di extensa-local da anteporre al PATH."""
    root = Path(binary).parent.parent.parent
    dirs = [Path(binary).parent, root / "cuda" / "bin", root / "cuda" / "bin" / "x64", root / "pcre2" / "bin"]
    dirs += sorted(root.glob("msvc/VC/Redist/MSVC/*/x64/Microsoft.VC*.CRT"), reverse=True)
    cuda = os.environ.get("CUDA_PATH")
    if cuda:
        dirs += [Path(cuda) / "bin" / "x64", Path(cuda) / "bin"]
    return [str(d) for d in dirs if d.is_dir()]


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _is_drafter(d: Path, cfg: dict) -> bool:
    return "dflash" in d.name.lower() or "draft_vocab_size" in cfg


def _size(d: Path) -> int:
    return sum(f.stat().st_size for f in d.glob("*.safetensors") if f.is_file())


def _complete(d: Path) -> bool:
    index = _read_json(d / "model.safetensors.index.json")
    if index:
        shards = set((index.get("weight_map") or {}).values())
        return bool(shards) and all((d / s).is_file() for s in shards)
    return (d / "model.safetensors").is_file()


def _pretty(name: str) -> str:
    low = name.lower()
    if low.startswith("qwen4"):
        quant = name[5:].strip("-_ ").upper() or "NVFP4"
        return f"Qwen4 35B-A3B {quant}"
    return name


@lru_cache(maxsize=4)
def _scan(stamp: tuple[str, ...]) -> tuple[dict, ...]:
    targets, drafters = [], []
    for base in (Path(s.split("|", 1)[0]) for s in stamp):
        for d in sorted(p for p in base.iterdir() if p.is_dir()):
            cfg = _read_json(d / "config.json")
            if not cfg:
                continue
            (drafters if _is_drafter(d, cfg) else targets).append((d, cfg))
    out = []
    for d, cfg in targets:
        text = cfg.get("text_config") or cfg
        arch = str(cfg.get("model_type") or text.get("model_type") or "")
        family = d.name.lower().split("-")[0]
        draft = next((str(p) for p, _ in drafters if p.name.lower().split("-")[0] == family and _complete(p)), None)
        complete = _complete(d)
        vision = not cfg.get("language_model_only", True) and "vision_config" in cfg
        out.append({
            "id": MODEL_PREFIX + d.name.lower(), "name": _pretty(d.name), "path": str(d), "engine": "extensa",
            "kind": "chat", "format": "safetensors", "size": _size(d), "draft": draft, "vision": vision,
            "is_moe": bool(text.get("num_experts")), "quant": "NVFP4" if "nvfp4" in d.name.lower() else None,
            "load_error": None if complete else "Download del modello incompleto: mancano dei file .safetensors.",
            "meta": {"architecture": arch, "context_length": min(int(text.get("max_position_embeddings") or 131072), 131072),
                     "reasoning": REASONING},
        })
    return tuple(out)


def scan_models() -> list[dict]:
    dirs = models_dirs()
    if not dirs:
        return []
    # La cache dura finché le cartelle non cambiano (nuovo download o modello rimosso).
    stamp = tuple(f"{d}|{d.stat().st_mtime_ns}" for d in dirs)
    return [dict(m) for m in _scan(stamp)]


def get_model(mid: str) -> dict | None:
    return next((m for m in scan_models() if m["id"] == mid), None)
