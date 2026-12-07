"""Use the installed Strata Terminal for model validation and discovery."""
from __future__ import annotations

import json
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


def installed_feed() -> str:
    # A launch reuses installed engines. Strata's separate update command uses the signed online feed.
    return str(DATA_DIR / "strata-launch-offline")
