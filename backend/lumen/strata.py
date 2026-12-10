"""Use the installed Strata Terminal for model validation and discovery."""
from __future__ import annotations

import json
import re
import subprocess
import threading
from collections import deque
from pathlib import Path

from .config import CREATE_NO_WINDOW, DATA_DIR, find_strata


class UnsupportedModel(ValueError):
    pass


MODEL_PREFIX = "strata-installed-"


def catalog_model(row: dict) -> dict:
    title = row["family_title"]
    title = title.removeprefix("Qwen ") if title.startswith("Qwen Qwen") else title
    return {
        "id": MODEL_PREFIX + row["id"], "name": title if row.get("custom") else f"{title} {row['variant']}",
        "size": row.get("weight_bytes", 0), "ngram_ssd": row.get("ngram_bytes", 0), "fit": row.get("fit"),
        "vision": row.get("vision", False), "family": row["family"], "variant": row["variant"],
        "strata_catalog": True,
    }


def _bundle(binary: str) -> tuple[Path, Path] | None:
    root = Path(binary).parent.parent
    python = root / "python" / "python.exe"
    if Path(binary).suffix.lower() == ".cmd" and python.is_file() and (root / "strata.py").is_file():
        return root, python
    return None


def argv(binary: str, *args: str) -> list[str]:
    bundle = _bundle(binary)
    if bundle:
        root, python = bundle
        # Match the bundle's launcher without running user-supplied paths through cmd.exe.
        return [str(python), "-I", "-X", "utf8", "-c",
                "import runpy,sys; p=sys.argv.pop(1); sys.path.insert(0,p); runpy.run_path(p+'/strata.py',run_name='__main__')",
                str(root), *args]
    return [binary, *args]


def run_json(cmd: list[str], *, timeout: int = 45, progress=None) -> dict:
    options = dict(stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
    if progress is None:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout, **options)
        return _json_result(result.returncode, result.stdout.splitlines(), result.stderr)

    lines: deque[str] = deque(maxlen=32)
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options) as proc:
        def read():
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    lines.append(line)
                    continue
                if isinstance(event, dict) and event.get("event"):
                    progress(event)
                else:
                    lines.append(line)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        finally:
            reader.join()
    return _json_result(proc.returncode, lines, "".join(lines))


def _json_result(returncode, lines, diagnostic) -> dict:
    for line in reversed(lines):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            if returncode or data.get("ok") is False:
                details = "; ".join(r.get("error") or r.get("note") or r["status"]
                                    for r in data.get("results", []) if r.get("status") == "failed")
                raise ValueError((data.get("error") or {}).get("message") or details
                                 or f"Strata ha restituito {returncode}.")
            return data
    raise RuntimeError(diagnostic.strip()[-600:] or "Strata non ha restituito un risultato JSON.")


def plan(binary: str, args: list[str]) -> dict:
    result = run_json(argv(binary, *args, "--plan", "--output", "json"))["plan"]
    settings = result.get("settings", {})
    download = result.get("download", {})
    parts = download.get("parts", [])
    if (settings.get("family") != "qwen4-35b-a3b" or not settings.get("model")
            or not download.get("engine_usable") or not any(p["kind"] == "mmproj" for p in parts)
            or not _bundle(binary)):
        return result

    # Some Strata releases look for the native .strata reader even for a Qwen4 GGUF build.
    try:
        reader = bridge("qwen4-gguf-reader", settings["model"], settings.get("data_dir") or "",
                        settings.get("model_path") or "", binary=binary)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        return result
    if reader.get("present"):
        remaining = [part for part in parts if part["kind"] != "mmproj"]
        gb = round(sum(part["gb"] for part in remaining), 1)
        files = ", ".join(f"{part['label']} ({part['gb']} GB)" for part in remaining)
        download.update(parts=remaining, gb=gb, text=(f"About {gb:.1f} GB to download: {files}." if remaining
                                                       else "Nothing to download: the model is already on this computer."))
    return result


def tuning_plan(result: dict) -> dict:
    settings = result.get("settings") or {}
    model = result.get("model") or {}
    download = result.get("download") or {}
    flags = result.get("flags")
    if isinstance(flags, list):
        flags = " ".join(str(flag) for flag in flags)
    reserves = re.findall(r"(?:^|\s)--set\s+[\"']?vram-reserve-mib=(\d+)(?=[\s\"']|$)", flags or "")
    warnings = result.get("warnings") or []
    note = result.get("drafting")
    if note and note.startswith("Drafting: MTP sidecar (on;") and "off" in (settings.get("mtp"), settings.get("drafting")):
        note = None
    return {
        "model": model.get("title") or settings.get("model"),
        "context": settings.get("context"), "kv": settings.get("kv"), "parallel": settings.get("parallel"),
        "vision": settings.get("vision"), "mtp": settings.get("mtp"), "drafting": settings.get("drafting"),
        "drafting_note": note,
        "reserve_vram_mib": int(reserves[-1]) if reserves else None,
        "engine_ready": bool(download.get("engine_usable")), "download_gb": download.get("gb"),
        "files": [{key: part.get(key) for key in ("label", "kind", "gb")} for part in download.get("parts") or []],
        "warnings": [warnings] if isinstance(warnings, str) else warnings,
    }


def validate(binary: str, args: list[str], model: dict | None, *, installed_only: bool = False) -> None:
    try:
        result = plan(binary, args)
    except ValueError as exc:
        if model and "this is not a model size Strata knows" in str(exc):
            raise UnsupportedModel(
                f"Strata non riconosce la variante {model['name']}. "
                "Per usare questi file seleziona llama.cpp. Per usare Strata scegli una variante "
                "in Modelli → Esplora l’hub → Compatibili con Strata."
            ) from exc
        raise
    download = result.get("download", {})
    if not download.get("engine_usable"):
        raise ValueError("Il motore Strata richiesto da questa variante va installato. "
                         "Cerca la variante in Modelli → Esplora l’hub → Compatibili con Strata.")
    if installed_only and download.get("gb", 0) > 0:
        raise ValueError("Strata richiede altri file per questa variante. Completa il download dall’Hub.")


def bridge(action: str, *args: str, timeout: int = 60, progress=None, binary: str | None = None) -> dict:
    binary = binary or find_strata()
    bundle = _bundle(binary) if binary else None
    if not bundle:
        raise ValueError("Per consultare il catalogo serve un’installazione completa di Strata Terminal.")
    root, python = bundle
    script = Path(__file__).with_name("strata_bridge.py")
    return run_json([str(python), "-I", "-X", "utf8", str(script), str(root), action, *args],
                    timeout=timeout, progress=progress)


PLE_REPO = "strata-engine/Qwen4-35B-A3B-Strata"
PLE_FILES = {"q4": "Qwen4-35B-A3B-PLE-Q4.gguf", "q8": "Qwen4-35B-A3B-PLE-Q8_0.gguf"}
PLE_SIZES = {"q4": 11_520_226_288, "q8": 21_760_423_792}
NATIVE_BUILDS = ("Compact", "Balanced", "Ultra")
_STRATA_FAMILY_DIR = Path.home() / "AppData" / "Local" / "Strata" / "Strata-data" / "models" / "qwen4-35b-a3b"


def ple_table_path(kind: str) -> Path | None:
    """The downloaded Qwen4 n-gram table of this kind: Strata's model folder or Lumen's Hugging Face downloads."""
    name = PLE_FILES[kind]
    places = [_STRATA_FAMILY_DIR / name,
              *sorted((DATA_DIR / "models" / "hub" / f"models--{PLE_REPO.replace('/', '--')}").glob(f"snapshots/*/{name}"))]
    return next((p for p in places if p.is_file() and p.stat().st_size == PLE_SIZES[kind]), None)


def original_ple_table(model: dict) -> Path | None:
    """The table the UD GGUF ships with: its second shard (the same Q4 file for every Unsloth quant)."""
    if model.get("strata_catalog"):
        shards = sorted(_STRATA_FAMILY_DIR.glob("Qwen4-35B-A3B-UD-*-00002-of-00002.gguf"))
        return shards[0] if shards else ple_table_path("q4")
    path = Path(model.get("path") or "")
    second = path.with_name(path.name.replace("-00001-of-00002", "-00002-of-00002"))
    return second if second != path and second.is_file() else None


def ple_args(model: dict | None, kind: str | None) -> list[str]:
    """Flags that pick the n-gram table: --ple for Strata's own builds, the table file for a UD GGUF.
    A UD launch always names its file: Strata keeps a --set from an earlier launch until another replaces it."""
    if not model:
        return []
    if model.get("strata_catalog") and model.get("variant") in NATIVE_BUILDS:
        return ["--ple", kind] if kind else []
    if kind == "q8":
        table = ple_table_path("q8")
        if not table:
            raise ValueError("La tabella n-gram Q8_0 non è ancora sul computer: scaricala da Engine e tuning "
                             "(voce 'Tabella n-gram') oppure scegli Q4.")
    else:
        table = original_ple_table(model)
    return ["--set", f"ple-gguf={table}"] if table else []


_ENGINE_LOG = re.compile(r"Engine log\s+(.+?\.engine\.log)")
_ARENA_SHORT = re.compile(r"not enough RAM for the expert arena \(it needs ([\d.]+) GiB.*? and ([\d.]+) GiB is available "
                          r"\(([\d.]+) GiB short")
_VRAM_LOW = re.compile(r"(\d+) MiB of VRAM free with everything loaded - LOW")


def _engine_log(lines: list[str]) -> Path | None:
    for line in reversed(lines):
        match = _ENGINE_LOG.search(line)
        if match:
            return Path(match.group(1).strip())
    # The launcher prints the log path after the server answers: fall back to the newest one.
    folder = Path.home() / "AppData" / "Local" / "Strata" / "launch"
    logs = sorted(folder.glob("*.engine.log"), key=lambda p: p.stat().st_mtime, reverse=True) if folder.is_dir() else []
    return logs[0] if logs else None


def diagnose(lines: list[str]) -> list[dict]:
    """Warn about the slow paths Strata falls back to silently (experts read from disk, VRAM too full)."""
    path = _engine_log(lines)
    try:
        text = path.read_text(encoding="utf-8", errors="replace") if path else ""
    except OSError:
        return []
    run = text[text.rfind("engine started"):] if "engine started" in text else text
    found = []
    if arena := _ARENA_SHORT.search(run):
        need, have, short = arena.groups()
        found.append({
            "level": "error", "title": "Strata sta leggendo gli expert dal disco",
            "text": (f"All'avvio servivano {need} GB di RAM libera per l'arena degli expert e ce n'erano {have} "
                     f"(mancano {short} GB). Gli expert vengono letti dall'SSD a ogni token e la generazione è molto "
                     "più lenta (Qwen4 IQ3_XXS su questo PC: 14-16 tok/s invece di 70-77). Chiudi le app che occupano RAM "
                     "(browser, ChatGPT, altri modelli) e imposta 'RAM da lasciare libera' a 0, "
                     "poi premi 'Riavvia con queste impostazioni'. Ridurre il contesto o spegnere la visione libera "
                     "altra RAM."),
        })
    if vram := _VRAM_LOW.search(run):
        found.append({
            "level": "warning", "title": f"Solo {vram.group(1)} MiB di VRAM liberi",
            "text": ("La scheda è quasi piena: se un'altra app chiede VRAM, Windows sposta memoria nella RAM condivisa "
                     "e la generazione può crollare. Imposta 'VRAM riservata' a 512 MiB e attiva 'VRAM elastica'."),
        })
    return found


def installed_feed() -> str:
    # A launch reuses installed engines. Strata's separate update command uses the signed online feed.
    return str(DATA_DIR / "strata-launch-offline")
