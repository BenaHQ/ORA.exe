"""Modelli locali (scansione GGUF + metadati), hub Hugging Face e download."""
from __future__ import annotations

import asyncio
import hashlib
import io
import math
import re
import stat as file_stat
import struct
import subprocess
import time
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import psutil

from .config import CREATE_NO_WINDOW, find_llama_server, load_settings
from .model_downloads import Downloads, HF, repo_name

AUX_PREFIXES = ("mmproj", "mtp-", "dspark-", "ggml-vocab", "draft-", "eagle")
QUANT_RE = re.compile(
    r"(UD-)?(IQ\d_[A-Z]+|Q\d_K_[A-Z]+|Q\d_K|Q\d_\d|Q\d_[A-Z]+|BF16|F16|F32|MXFP4|NVFP4|TQ\d_\d)", re.I
)
SHARD_RE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)
PROJECTOR_RE = re.compile(r"(?:^|[-_])mmproj(?=$|[-_])", re.I)
QWEN_IMAGE_RE = re.compile(r"^qwen[-_]image[-_]2[._-]1(?=$|[-_])", re.I)
PLE_FAMILY_RE = re.compile(r"qwen[-_. ]?4[-_ .]|flash[-_ ]?next|hy4[-_ ]?flash", re.I)


def _table_filename(name: str) -> bool:
    return bool(re.search(r"(?:^|[-_])(?:ngram|engram|ple)(?:[-_.]|$)", Path(name).stem, re.I))


# ---------------------------------------------------------------- GGUF metadata
_GGUF_SCALARS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
_WANTED = ("general.architecture", "general.name", "general.size_label", "general.file_type", "general.alignment",
           ".context_length", ".block_count", ".expert_count", ".expert_used_count", ".embedding_length",
           "tokenizer.chat_template", ".attention.head_count", ".attention.head_count_kv", ".attention.key_length",
           ".attention.value_length", ".attention.sliding_window", ".attention.sliding_window_pattern",
           ".full_attention_interval", "split.no", "split.count", "audiocpp.model_spec.family")
_GGML_ROWS = {0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22),
              7: (32, 24), 8: (32, 34), 20: (32, 18), 30: (1, 2)}
_PLE_TENSOR = "per_layer_token_embd.weight"

EFFORT_ORDER = ["minimal", "low", "medium", "high", "xhigh", "max"]
OFF_WORDS = ("off", "none")


def reasoning_caps(tpl: str | None) -> dict | None:
    """Cosa permette il chat template sul ragionamento.

    efforts: livelli accettati da `reasoning_effort` (ordinati), off: valore che lo spegne,
    toggle: il template rispetta `enable_thinking`, default: livello usato se non se ne passa nessuno.
    """
    if not tpl:
        return None
    toggle = "enable_thinking" in tpl
    levels: list[str] = []
    default = None
    if "reasoning_effort" in tpl:
        m = re.search(r"effort_map\s*=\s*\{([^}]*)\}", tpl)
        if m:
            pairs = re.findall(r"[\"'](\w+)[\"']\s*:\s*([0-9.]+)", m.group(1))
            levels = [k for k, _ in pairs]
            d = re.search(r"reasoning_effort\s+is\s+not\s+none\s+else\s+([0-9.]+)", tpl)
            if d:
                default = next((k for k, v in pairs if float(v) == float(d.group(1))), None)
        else:
            m = re.search(r"reasoning_effort\s+not\s+in\s*[\(\[]([^\)\]]*)[\)\]]", tpl)
            if m:
                levels = re.findall(r"[\"'](\w+)[\"']", m.group(1))
            else:
                levels = ["low", "medium", "high"]
        d = re.search(r"reasoning_effort\s+is\s+not\s+none\s+else\s+[\"'](\w+)[\"']", tpl)
        if d:
            default = d.group(1)
    off = next((w for w in OFF_WORDS if w in levels), None)
    efforts = sorted((lv for lv in levels if lv not in OFF_WORDS),
                     key=lambda x: EFFORT_ORDER.index(x) if x in EFFORT_ORDER else 99)
    # Alias con lo stesso valore (es. xhigh e max = 0.99) restano: il template li accetta entrambi.
    if not efforts and not toggle:
        return None
    return {"efforts": efforts, "off": off, "toggle": toggle,
            "can_off": bool(off or toggle), "default": default if default in efforts else None}


def read_gguf_meta(path: Path | None, *, header: bytes = b"", size: int = 0) -> dict[str, Any]:
    out: dict[str, Any] = {}
    valid_header = False
    directory_complete = False
    table_sizes = []
    try:
        if path is not None:
            size = path.stat().st_size
        with (open(path, "rb") if path is not None else nullcontext(io.BytesIO(header))) as f:
            if f.read(4) != b"GGUF":
                return out
            version, = struct.unpack("<I", f.read(4))
            if version < 2:
                return out
            n_tensors, n_kv = struct.unpack("<QQ", f.read(16))

            def rstr() -> str:
                n, = struct.unpack("<Q", f.read(8))
                if n > 16 * 1024 * 1024:
                    raise ValueError("Stringa GGUF troppo lunga.")
                data = f.read(n)
                if len(data) != n:
                    raise ValueError("Metadati GGUF incompleti.")
                return data.decode("utf-8", errors="replace")

            def skip(t: int) -> None:
                if t in _GGUF_SCALARS:
                    f.seek(struct.calcsize(_GGUF_SCALARS[t]), 1)
                elif t == 8:
                    n, = struct.unpack("<Q", f.read(8))
                    f.seek(n, 1)
                elif t == 9:
                    it, = struct.unpack("<I", f.read(4))
                    n, = struct.unpack("<Q", f.read(8))
                    if it in _GGUF_SCALARS:
                        f.seek(struct.calcsize(_GGUF_SCALARS[it]) * n, 1)
                    else:
                        for _ in range(n):
                            skip(it)
                else:
                    raise ValueError("Tipo di metadato GGUF sconosciuto.")

            for _ in range(min(n_kv, 100000)):
                key = rstr()
                t, = struct.unpack("<I", f.read(4))
                if key.startswith("general.sampling.") or any(key == w or (w.startswith(".") and key.endswith(w)) for w in _WANTED):
                    if t == 8:
                        out[key] = rstr()
                    elif t in _GGUF_SCALARS:
                        fmt = _GGUF_SCALARS[t]
                        out[key], = struct.unpack(fmt, f.read(struct.calcsize(fmt)))
                    elif t == 9:
                        it, = struct.unpack("<I", f.read(4))
                        n, = struct.unpack("<Q", f.read(8))
                        if it in _GGUF_SCALARS and n <= 4096:
                            fmt = _GGUF_SCALARS[it]
                            out[key] = list(struct.unpack("<" + fmt[1:] * n, f.read(struct.calcsize(fmt) * n)))
                        else:
                            f.seek(-12, 1)
                            skip(t)
                    else:
                        skip(t)
                else:
                    skip(t)
            valid_header = n_kv <= 100000 and f.tell() <= size
            if valid_header and n_tensors <= 100000:
                tables = []
                for _ in range(n_tensors):
                    name = rstr()
                    dims, = struct.unpack("<I", f.read(4))
                    if not 1 <= dims <= 4:
                        raise ValueError("Dimensioni del tensore GGUF non valide.")
                    widths = struct.unpack("<" + "Q" * dims, f.read(8 * dims))
                    dtype, offset = struct.unpack("<IQ", f.read(12))
                    if name == _PLE_TENSOR and dtype in _GGML_ROWS:
                        block, row_bytes = _GGML_ROWS[dtype]
                        if widths[0] % block == 0:
                            tables.append((offset, math.prod(widths) // block * row_bytes))
                alignment = int(out.get("general.alignment") or 32)
                if 1 <= alignment <= 65536:
                    data_start = (f.tell() + alignment - 1) // alignment * alignment
                    table_sizes = [length for offset, length in tables if 0 < length <= size - data_start - offset]
                    directory_complete = f.tell() <= (size if path is not None else len(header))
    except Exception:
        pass
    arch = out.get("general.architecture", "")
    pick = lambda suffix: next((v for k, v in out.items() if k == f"{arch}{suffix}"), None)  # noqa: E731
    return {
        "architecture": arch,
        "title": out.get("general.name"),
        "size_label": out.get("general.size_label"),
        "context_length": pick(".context_length"),
        "layers": pick(".block_count"),
        "experts": pick(".expert_count"),
        "experts_used": pick(".expert_used_count"),
        "reasoning": reasoning_caps(out.get("tokenizer.chat_template")),
        "heads": pick(".attention.head_count"),
        "heads_kv": pick(".attention.head_count_kv"),
        "key_length": pick(".attention.key_length"),
        "value_length": pick(".attention.value_length"),
        "embedding": pick(".embedding_length"),
        "sliding_window": pick(".attention.sliding_window"),
        "swa_pattern": pick(".attention.sliding_window_pattern"),
        "full_attn_interval": pick(".full_attention_interval"),
        "split_index": out.get("split.no"),
        "split_count": out.get("split.count"),
        "valid_header": valid_header,
        "directory_complete": directory_complete,
        "ngram_tensors": table_sizes,
        "audio_family": out.get("audiocpp.model_spec.family"),
        "sampling": {k.removeprefix("general.sampling."): v for k, v in out.items()
                     if k.startswith("general.sampling.") and isinstance(v, (int, float))},
    }


_meta_cache: dict[str, tuple[tuple[int, int, int], dict]] = {}


def gguf_meta_cached(path: Path) -> dict:
    key = str(path)
    st = path.stat()
    fingerprint = (st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    hit = _meta_cache.get(key)
    if hit and hit[0] == fingerprint:
        return hit[1]
    meta = read_gguf_meta(path)
    _meta_cache[key] = (fingerprint, meta)
    return meta


# ---------------------------------------------------------------- parametri consigliati
# Nomi delle chiavi GGUF general.sampling.* -> nomi usati da Lumen.
_GGUF_SAMPLING = {"temp": "temperature", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p",
                  "penalty_repeat": "repeat_penalty", "penalty_present": "presence_penalty"}

# Valori pubblicati dagli autori delle famiglie più comuni (schede su Hugging Face), usati se il GGUF non li porta.
_FAMILY_SAMPLING: list[tuple[tuple[str, ...], str, dict]] = [
    (("gpt-oss", "gpt_oss", "gptoss"), "OpenAI gpt-oss", {"temperature": 1.0, "top_p": 1.0, "top_k": 0, "min_p": 0.0}),
    (("gemma",), "Google Gemma", {"temperature": 1.0, "top_p": 0.95, "top_k": 64, "min_p": 0.0}),
    (("qwq",), "Qwen QwQ", {"temperature": 0.6, "top_p": 0.95, "top_k": 40, "min_p": 0.0}),
    (("qwen",), "Qwen", {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0}),
    (("deepseek",), "DeepSeek", {"temperature": 0.6, "top_p": 0.95, "top_k": 40, "min_p": 0.0}),
    (("magistral",), "Mistral Magistral", {"temperature": 0.7, "top_p": 0.95, "top_k": 40, "min_p": 0.0}),
    (("devstral", "mistral", "ministral"), "Mistral", {"temperature": 0.15, "top_p": 0.95, "top_k": 40, "min_p": 0.01}),
    (("llama",), "Meta Llama", {"temperature": 0.6, "top_p": 0.9, "top_k": 40, "min_p": 0.01}),
    (("phi",), "Microsoft Phi", {"temperature": 0.8, "top_p": 0.95, "top_k": 50, "min_p": 0.0}),
]


def recommended_sampling(name: str, meta: dict) -> dict | None:
    """Parametri di campionamento consigliati: prima quelli scritti nel GGUF, poi quelli noti per la famiglia."""
    emb = {_GGUF_SAMPLING[k]: (int(v) if k == "top_k" else round(float(v), 4))
           for k, v in (meta.get("sampling") or {}).items() if k in _GGUF_SAMPLING}
    if emb:
        return {"values": emb, "source": "gguf", "label": "indicati nel file del modello"}
    hay = f"{name} {meta.get('architecture') or ''} {meta.get('title') or ''}".lower()
    for keys, label, vals in _FAMILY_SAMPLING:
        if any(k in hay for k in keys):
            return {"values": dict(vals), "source": "family", "label": f"consigliati per la famiglia {label}"}
    return None


@lru_cache(maxsize=8)
def _llama_lazy_supported(binary: str, modified: int) -> bool:
    try:
        from .engines import engine_env
        result = subprocess.run([binary, "--help"], capture_output=True, timeout=6, env=engine_env(binary),
                                creationflags=CREATE_NO_WINDOW)
        return b"--lazy-mode" in result.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def memory_weights(model: dict, params: dict | None = None) -> tuple[int, int]:
    size = int(model.get("size") or 0)
    if not model.get("ngram_tensors"):
        return size, 0
    params = params or {}
    flags = params.get("extra_args") or ""
    lazy = params.get("lazy_mode") or "auto"
    if explicit := re.findall(r"(?:--lazy-mode|-lzm)(?:=|\s+)(\w+)", flags):
        lazy = explicit[-1].lower()
    load = params.get("load_mode") or "auto"
    if explicit := re.findall(r"(?:--load-mode|-lm)(?:=|\s+)([\w+]+)", flags):
        load = explicit[-1].lower()
    if lazy not in ("auto", "on") or load not in ("auto", "mmap") or "--no-mmap" in flags:
        return size, 0
    binary = find_llama_server()
    try:
        supports_lazy = binary and _llama_lazy_supported(binary, Path(binary).stat().st_mtime_ns)
    except OSError:
        supports_lazy = False
    if not supports_lazy:
        return size, 0
    ssd = sum(n for n in model["ngram_tensors"] if lazy == "on" or n > 4 * 2**30)
    return max(0, size - ssd), ssd


def estimate_memory(model: dict, ctx: int, kv_type: str = "q8_0", params: dict | None = None) -> dict:
    """Stima della memoria: pesi + KV cache per il contesto scelto, confrontata con VRAM e RAM libere."""
    meta = model.get("meta") or {}
    weights, ngram_ssd = memory_weights(model, params)
    layers = int(meta.get("layers") or 0)
    ctx = int(ctx or meta.get("context_length") or 4096)
    bpe = {"f32": 4, "f16": 2, "bf16": 2, "q8_0": 1.0625, "q5_1": 0.75, "q5_0": 0.6875, "q4_1": 0.625, "q4_0": 0.5625,
           "iq4_nl": 0.5625}.get((kv_type or "f16").lower(), 2)
    hkv = meta.get("heads_kv") or meta.get("heads") or 0
    per_layer = list(hkv) if isinstance(hkv, list) else [int(hkv)] * layers
    per_layer = (per_layer + [per_layer[-1] if per_layer else 0] * layers)[:layers]
    heads = meta.get("heads")
    heads = max(heads) if isinstance(heads, list) and heads else heads
    dk = int(meta.get("key_length") or ((meta.get("embedding") or 0) // int(heads) if heads else 0))
    dv = int(meta.get("value_length") or dk)
    # Modelli ibridi: solo uno strato ogni N ha l'attenzione completa (gli altri hanno stato ricorrente fisso).
    interval = meta.get("full_attn_interval")
    if interval and not isinstance(hkv, list):
        per_layer = [h if (i + 1) % int(interval) == 0 else 0 for i, h in enumerate(per_layer)]
    # Sliding window: gli strati locali tengono in cache solo la finestra.
    pattern = meta.get("swa_pattern")
    window = int(meta.get("sliding_window") or 0)
    if isinstance(pattern, list) and len(pattern) >= layers:
        local = [bool(x) for x in pattern[:layers]]
    elif window and "gemma" in (meta.get("architecture") or ""):
        local = [(i + 1) % 6 != 0 for i in range(layers)]
    else:
        local = [False] * layers
    kv = int(sum(h * (window if loc and window else ctx) for h, loc in zip(per_layer, local)) * (dk + dv) * bpe)
    total = weights + kv + 400 * 2**20  # buffer di calcolo e runtime
    gpus = gpu_info()
    vram_total = sum(g["vram_total"] for g in gpus)
    ram_total = psutil.virtual_memory().total
    gpu_budget = max(0, vram_total - 600 * 2**20)
    if vram_total and total <= gpu_budget:
        level, label = "gpu", "Entra tutto in VRAM"
    elif total <= gpu_budget + ram_total * 0.7:
        level, label = "hybrid", "GPU + RAM"
    else:
        level, label = "too_big", "Supera la memoria: lento"
    return {"weights": weights, "kv": kv, "total": total, "ctx": ctx, "kv_type": kv_type,
            "ngram_ssd": ngram_ssd, "ngram_bytes": sum(model.get("ngram_tensors") or ()),
            "vram_total": vram_total, "ram_total": ram_total, "level": level, "label": label,
            "gpu_share": round(min(1.0, gpu_budget / total), 3) if total and vram_total else 0.0}


# ---------------------------------------------------------------- scan locale
def model_id(path: Path) -> str:
    return hashlib.sha1(str(path).lower().encode()).hexdigest()[:12]


def _repo_from_path(path: Path) -> str:
    for part in path.parts:
        if part.startswith("models--"):
            return part[len("models--"):].replace("--", "/")
    return path.parent.name


def _quant(name: str) -> str:
    m = QUANT_RE.search(name)
    return m.group(0).upper().replace("UD-", "UD-") if m else ""


def _family(stem: str) -> str:
    return "".join(re.findall(r"[a-z0-9]+", QUANT_RE.sub("", stem.lower().replace("fp16", "f16")).lower()))


def _snapshot(folder: Path) -> Path | None:
    return next((ancestor for ancestor in (folder, *folder.parents)
                 if ancestor.parent.name == "snapshots" and ancestor.parent.parent.name.startswith("models--")), None)


def _projector(folder: Path, family: str, inventories: dict[Path, list[Path]],
               families: dict[Path, set[str]], *, repo_root: Path | None = None) -> tuple[str, bool]:
    snapshot = _snapshot(folder) if repo_root is None else repo_root
    scopes = [folder] if snapshot is None or snapshot == folder else [folder, snapshot]
    compatible = []
    offered = False
    for level, scope in enumerate(scopes):
        for path in inventories.get(scope, ()):
            if not PROJECTOR_RE.search(path.stem):
                continue
            offered = True
            named = _family(PROJECTOR_RE.sub("", path.stem))
            if named == family or (named in ("", "model") and families.get(scope) == {family}):
                compatible.append((named != family, level, "f16" not in path.stem.lower(), path.name.lower(), path))
    return (str(min(compatible)[-1]) if compatible else "", offered)


def _shard_status(expected: int, parts: dict[int, Path]) -> tuple[dict, str | None]:
    missing = [i for i in range(1, expected + 1) if i not in parts]
    status = {"expected": expected, "present": len(parts), "missing": missing,
              "files": [str(parts[i]) for i in sorted(parts)]}
    if missing:
        indices = ", ".join(f"{i:05d}" for i in missing[:6]) + ("…" if len(missing) > 6 else "")
        return status, f"Manca la parte GGUF {indices}." if len(missing) == 1 else f"Mancano le parti GGUF {indices}."
    for index, file in sorted(parts.items()):
        meta = gguf_meta_cached(file.resolve())
        if (not meta.get("valid_header") or meta.get("split_index") not in (None, index - 1)
                or meta.get("split_count") not in (None, expected)):
            return status, f"Parte GGUF non coerente con il modello: {file.name}."
    return status, None


def scan_local(*, aliases: bool = False) -> list[dict[str, Any]]:
    inventory: dict[Path, list[Path]] = {}
    groups: dict[tuple[Path, str, int | None], dict[int, Path]] = {}
    families: dict[Path, set[str]] = {}
    inspected: set[Path] = set()
    for d in load_settings()["model_dirs"]:
        root = Path(d)
        if not root.exists():
            continue
        for p in root.rglob("*.gguf"):
            name = p.name
            low = name.lower()
            if p in inspected or ".staging" in p.parts:
                continue
            inspected.add(p)
            try:
                stat = p.stat()
            except OSError:
                continue
            if not file_stat.S_ISREG(stat.st_mode) or not stat.st_size:
                continue
            inventory.setdefault(p.parent, []).append(p)
            if low.startswith(AUX_PREFIXES) or PROJECTOR_RE.search(p.stem) or (
                not SHARD_RE.search(name) and _table_filename(name) and not gguf_meta_cached(p.resolve()).get("architecture")
            ):
                continue
            shard = SHARD_RE.search(name)
            stem = p.stem if shard is None else name[:shard.start()]
            count, index = (None, 1)
            if shard:
                index, count = map(int, shard.groups())
                if not 1 <= index <= count:
                    continue
            groups.setdefault((p.parent, stem, count), {})[index] = p
            family = _family(stem)
            families.setdefault(p.parent, set()).add(family)
            snapshot = _snapshot(p.parent)
            if snapshot:
                families.setdefault(snapshot, set()).add(family)
    candidates = []
    for (folder, stem, count), parts in groups.items():
        try:
            stats = [path.stat() for path in parts.values()]
            physical = tuple(str(parts[i].resolve(strict=True)).lower() for i in sorted(parts))
            first = parts.get(1)
            p = first or folder / f"{stem}-00001-of-{count:05d}.gguf"
            meta = gguf_meta_cached(first.resolve()) if first else {}
            ngram_tensors = [n for part in parts.values() for n in gguf_meta_cached(part.resolve()).get("ngram_tensors", [])]
            shards, load_error = _shard_status(count, parts) if count else (None, None)
            mmproj, offered = _projector(folder, _family(stem), inventory, families)
        except (OSError, RuntimeError):
            continue
        drafts = [s for s in inventory.get(folder, ()) if s.name.lower().startswith(("mtp-", "dspark-"))]
        model = {
            "id": model_id(p), "name": stem, "repo": _repo_from_path(p), "file": p.name, "path": str(p),
            "folder": str(folder), "size": sum(s.st_size for s in stats), "quant": _quant(stem),
            "format": "gguf", "shards": shards, "load_error": load_error, "mmproj": mmproj,
            "kind": ("transcription" if meta.get("audio_family") == "moss_transcribe_diarize"
                     else "audio" if meta.get("architecture") == "audiocpp"
                     else "embedding" if meta.get("architecture") in ("gemma-embedding", "gemma-embedding2")
                     or re.match(r"^qwen3[-_]embedding[-_]", stem, re.I)
                     else "image" if QWEN_IMAGE_RE.search(stem) else "chat"),
            "projector_needs_choice": offered and not mmproj,
            "drafts": [{"type": "draft-mtp" if s.name.lower().startswith("mtp-") else "draft-dspark",
                        "path": str(s), "file": s.name} for s in drafts],
            "meta": meta, "recommended": recommended_sampling(stem, meta), "ngram_tensors": ngram_tensors,
            "is_moe": bool(meta.get("experts")), "mtime": max(s.st_mtime for s in stats),
        }
        candidates.append((physical, model))
    if aliases:
        return [model for _, model in candidates]
    unique = {}
    for physical, model in candidates:
        key = (physical, model["load_error"])
        unique.setdefault(key, model)
    return sorted(unique.values(), key=lambda m: -m["mtime"])


def get_model(mid: str) -> dict | None:
    return next((m for m in scan_local(aliases=True) if m["id"] == mid), None)


# ---------------------------------------------------------------- sistema
_gpu_cache: dict[str, Any] = {"t": 0, "v": []}


def gpu_info() -> list[dict]:
    if time.time() - _gpu_cache["t"] < 2:
        return _gpu_cache["v"]
    gpus = []
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, creationflags=CREATE_NO_WINDOW,
        ).stdout
        for line in out.strip().splitlines():
            n, tot, used, util, temp = [x.strip() for x in line.split(",")]

            def num(v: str) -> float:
                try:
                    return float(v)
                except ValueError:
                    return 0.0
            gpus.append({"name": n, "vram_total": int(num(tot)) * 2**20, "vram_used": int(num(used)) * 2**20,
                         "util": int(num(util)), "temp": round(num(temp))})
    except Exception:
        pass
    _gpu_cache.update(t=time.time(), v=gpus)
    return gpus


def system_info() -> dict:
    vm = psutil.virtual_memory()
    return {
        "gpus": gpu_info(),
        "ram_total": vm.total, "ram_used": vm.total - vm.available,
        "cpu": psutil.cpu_percent(interval=None), "cpu_count": psutil.cpu_count(),
    }


def fit_label(size: int) -> dict:
    gpus = gpu_info()
    vram = sum(g["vram_total"] for g in gpus)
    ram = psutil.virtual_memory().total
    if vram and size < vram * 0.85:
        return {"level": "gpu", "label": "Entra in VRAM"}
    if size < (vram + ram) * 0.8:
        return {"level": "hybrid", "label": "GPU + RAM"}
    return {"level": "too_big", "label": "Troppo grande"}


# ---------------------------------------------------------------- Hugging Face
async def hf_search(q: str, limit: int = 30) -> list[dict]:
    params = {"search": q, "filter": "gguf", "sort": "downloads", "direction": "-1", "limit": str(limit),
              "full": "false"}
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"{HF}/api/models", params=params)
        r.raise_for_status()
        items = r.json()
    return [{
        "repo": it.get("id") or it.get("modelId"),
        "downloads": it.get("downloads", 0),
        "likes": it.get("likes", 0),
        "updated": it.get("lastModified") or it.get("createdAt"),
        "pipeline": it.get("pipeline_tag"),
        "tags": [t for t in it.get("tags", []) if t in ("conversational", "image-text-to-text", "text-generation")],
    } for it in items]


async def hf_card(repo: str) -> str:
    repo = repo_name(repo)
    async with httpx.AsyncClient(timeout=12, follow_redirects=True) as c:
        response = await c.get(f"{HF}/{repo}/raw/main/README.md")
        if response.status_code == 404:
            return ""
        response.raise_for_status()
        return response.text[:24000]


_remote_tables: dict[str, list[int]] = {}


async def _inspect_hub_tables(repo: str, variants: list[dict], files: dict[str, dict]) -> None:
    if not any(not v["missing_parts"] and v["size"] > 4 * 2**30 for v in variants):
        return
    # Inspect the directory only. Hugging Face may ignore Range, so never read a 200 response body.
    async with httpx.AsyncClient(timeout=8, follow_redirects=True) as client:
        slots = asyncio.Semaphore(5)
        lookups: dict[str, asyncio.Task] = {}
        named_family = bool(PLE_FAMILY_RE.search(repo) or any(PLE_FAMILY_RE.search(v["name"]) for v in variants))
        architecture = ""
        if not named_family:
            try:
                response = await client.get(f"{HF}/api/models/{repo}", params={"expand": "gguf"}, timeout=4)
                response.raise_for_status()
                description = response.json()
                if isinstance(description, dict):
                    architecture = (description.get("gguf") or {}).get("architecture", "")
            except (httpx.HTTPError, ValueError):
                pass

        async def tensor_sizes(file: dict, oid: str) -> list[int]:
            if oid and oid in _remote_tables:
                return _remote_tables[oid]
            size = (file.get("lfs") or {}).get("size") or file["size"]
            url = f"{HF}/{repo}/resolve/main/{quote(file['path'], safe='/')}"
            async with slots:
                for limit in (384 * 1024, 12 * 1024 * 1024):
                    try:
                        async with client.stream("GET", url, headers={"Range": f"bytes=0-{limit - 1}"}) as response:
                            content_range = response.headers.get("content-range", "")
                            if response.status_code != 206 or not content_range.endswith(f"/{size}"):
                                return []
                            data = bytearray()
                            async for chunk in response.aiter_bytes(65536):
                                data.extend(chunk)
                                if len(data) >= limit:
                                    break
                        meta = await asyncio.to_thread(read_gguf_meta, None, header=data[:limit], size=size)
                        if meta.get("directory_complete"):
                            result = meta["ngram_tensors"]
                            if oid:
                                if len(_remote_tables) >= 512:
                                    _remote_tables.pop(next(iter(_remote_tables)))
                                _remote_tables[oid] = result
                            return result
                    except (httpx.HTTPError, OSError):
                        return []
            return []

        async def lookup(path: str) -> list[int]:
            file = files[path]
            oid = (file.get("lfs") or {}).get("oid") or (file.get("lfs") or {}).get("sha256") or ""
            key = oid or path
            if key not in lookups:
                lookups[key] = asyncio.create_task(tensor_sizes(file, oid))
            return await lookups[key]

        async def enrich(variant: dict) -> None:
            if variant["missing_parts"] or variant["size"] <= 4 * 2**30 or not (
                                                 named_family or architecture == "qwen4exp"
                                                 or any(_table_filename(path) for path in variant["files"])):
                return
            first, *rest = variant["files"]
            # The known split layouts keep the table by itself or in the first shard.
            if rest and re.search(r"qwen[-_. ]?4[-_ .]", repo, re.I):
                tensors = [n for result in await asyncio.gather(*(lookup(p) for p in rest)) for n in result]
                variant["ngram_tensors"] = tensors or await lookup(first)
            else:
                variant["ngram_tensors"] = await lookup(first)
                if rest and not variant["ngram_tensors"]:
                    variant["ngram_tensors"] = [n for result in await asyncio.gather(*(lookup(p) for p in rest)) for n in result]

        await asyncio.gather(*(enrich(variant) for variant in variants))


async def hf_files(repo: str) -> dict:
    repo = repo_name(repo)
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
        r = await c.get(f"{HF}/api/models/{repo}/tree/main", params={"recursive": "true"})
        r.raise_for_status()
        tree = r.json()
        visited = {r.url}
        while next_url := r.links.get("next", {}).get("url"):
            next_page = r.url.join(next_url)
            if next_page.host != r.url.host or next_page.scheme != r.url.scheme or next_page in visited:
                break
            visited.add(next_page)
            r = await c.get(next_page)
            r.raise_for_status()
            tree.extend(r.json())
        card = ""
        try:
            rr = await c.get(f"{HF}/{repo}/raw/main/README.md")
            if rr.status_code == 200:
                card = rr.text[:6000]
        except Exception:
            pass
    groups: dict[tuple[str, int | None], dict] = {}
    aux: list[dict] = []
    inventory: dict[Path, list[Path]] = {}
    entries = {}
    families: dict[Path, set[str]] = {}
    root = Path(".")
    for f in tree:
        if f.get("type") != "file" or not f["path"].lower().endswith(".gguf"):
            continue
        size = (f.get("lfs") or {}).get("size") or f.get("size", 0)
        path = Path(f["path"])
        base = path.name
        inventory.setdefault(path.parent, []).append(path)
        if base.lower().startswith(AUX_PREFIXES) or PROJECTOR_RE.search(path.stem):
            aux.append({"file": f["path"], "size": size})
            continue
        shard = SHARD_RE.search(base)
        if not shard and _table_filename(base) and (
            path.parent.name.lower() in ("ple", "ngram", "engram")
            or re.search(r"[-_](?:ple|ngram|engram)[-_](?:iq|q|bf|f)\d", path.stem, re.I)
        ):
            aux.append({"file": f["path"], "size": size})
            continue
        count = int(shard[2]) if shard else None
        part = int(shard[1]) if shard else None
        if shard and not 1 <= part <= count:
            continue
        key = SHARD_RE.sub("", f["path"])
        stem = path.stem if shard is None else base[:shard.start()]
        family = _family(stem)
        families.setdefault(path.parent, set()).add(family)
        families.setdefault(root, set()).add(family)
        g = groups.setdefault((key, count), {"id": f"{key}:{count or 1}", "name": stem, "files": [], "size": 0,
                                             "quant": _quant(base), "parts": [], "expected_parts": count})
        g["files"].append(f["path"])
        entries[f["path"]] = f
        g["size"] += size
        if part:
            g["parts"].append(part)
    variants = sorted(groups.values(), key=lambda g: g["size"])
    for v in variants:
        v["files"].sort()
        parts = set(v.pop("parts"))
        v["missing_parts"] = [index for index in range(1, (v["expected_parts"] or 0) + 1) if index not in parts]
        projector, _ = _projector(Path(v["files"][0]).parent, _family(v["name"]), inventory, families, repo_root=root)
        v["projector"] = Path(projector).as_posix() if projector else None
    await _inspect_hub_tables(repo, variants, entries)
    for v in variants:
        weights, v["ngram_ssd"] = memory_weights(v)
        v["ngram_bytes"] = sum(v.get("ngram_tensors") or ())
        v["weight_bytes"] = weights
        v["fit"] = fit_label(weights)
    return {"repo": repo, "variants": variants, "aux": aux, "card": card}


downloads = Downloads()
