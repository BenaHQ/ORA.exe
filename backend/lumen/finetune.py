"""Fine-tuning con la CLI di Unsloth Studio già installata (unsloth train / export / doctor).

Lumen prepara i parametri, avvia il processo, ne conserva il log e porta il modello esportato
in GGUF dentro data/models, dove compare nel catalogo come gli altri modelli locali.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import BinaryIO

from .config import CREATE_NO_WINDOW, DATA_DIR, HOME

ROOT = DATA_DIR / "finetune"
RUNS_DIR = ROOT / "runs"
DATASETS_DIR = ROOT / "datasets"
JOBS_PATH = ROOT / "jobs.json"
MODELS_DIR = DATA_DIR / "models"
MAX_LINES = 4000
MAX_DATASET_BYTES = 512 * 1024 * 1024
DATASET_TYPES = (".json", ".jsonl", ".csv", ".parquet", ".txt")
FORMATS = ("auto", "alpaca", "chatml", "sharegpt")
EXPORT_FORMATS = ("gguf", "lora", "merged-16bit", "merged-4bit")
QUANTS = ("q4_k_m", "q5_k_m", "q8_0", "f16")
HF_ID = re.compile(r"^[\w.-]+/[\w.-]+$")
SLUG = re.compile(r"[^A-Za-z0-9._-]+")
_lock = threading.Lock()
_PREFIX: list[str] = []  # argomenti prima del comando (usato dai test con uno script finto)


class FinetuneError(ValueError):
    pass


def binary() -> str | None:
    installed = HOME / ".unsloth" / "studio" / "bin" / ("unsloth.exe" if os.name == "nt" else "unsloth")
    if installed.is_file():
        return str(installed)
    return shutil.which("unsloth")


# ---------------------------------------------------------------- lavori
class Job:
    def __init__(self, record: dict) -> None:
        self.record = record
        self.lines: deque[tuple[int, str]] = deque(maxlen=MAX_LINES)
        self.seq = 0
        self.proc: subprocess.Popen | None = None

    @property
    def id(self) -> str:
        return self.record["id"]

    def log_path(self) -> Path:
        return ROOT / "logs" / f"{self.id}.log"

    def push(self, text: str) -> None:
        self.seq += 1
        self.lines.append((self.seq, text))
        with open(self.log_path(), "a", encoding="utf-8") as log:
            log.write(text + "\n")

    def view(self, after: int | None = None) -> dict:
        out = dict(self.record)
        if after is not None:
            if not self.lines and self.log_path().is_file():
                for line in self.log_path().read_text("utf-8", errors="replace").splitlines()[-MAX_LINES:]:
                    self.seq += 1
                    self.lines.append((self.seq, line))
            out["log"] = [{"seq": s, "text": t} for s, t in self.lines if s > after]
            out["seq"] = self.seq
        if self.record["kind"] == "train":
            out["checkpoints"] = checkpoints(Path(self.record["output_dir"]))
        return out


JOBS: dict[str, Job] = {}


def _save() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    data = [job.record for job in JOBS.values()]
    tmp = JOBS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
    tmp.replace(JOBS_PATH)


def load() -> None:
    """Legge i lavori salvati; quelli rimasti in corso a Lumen chiuso risultano interrotti."""
    JOBS.clear()
    try:
        data = json.loads(JOBS_PATH.read_text("utf-8")) if JOBS_PATH.is_file() else []
    except (OSError, ValueError):
        data = []
    for record in data if isinstance(data, list) else []:
        if isinstance(record, dict) and record.get("id"):
            if record.get("status") == "running":
                record["status"] = "interrupted"
            JOBS[record["id"]] = Job(record)


def running() -> Job | None:
    return next((j for j in JOBS.values() if j.record["status"] == "running"), None)


def jobs() -> list[dict]:
    return [j.view() for j in sorted(JOBS.values(), key=lambda j: j.record["created"], reverse=True)]


def get(job_id: str, after: int = 0) -> dict:
    job = JOBS.get(job_id)
    if not job:
        raise LookupError("Lavoro non trovato.")
    return job.view(after)


def _start(kind: str, title: str, args: list[str], extra: dict) -> dict:
    exe = binary()
    if not exe:
        raise FinetuneError("Unsloth Studio non è installato. Installalo da unsloth.ai e riapri questa pagina.")
    with _lock:
        if running():
            raise FinetuneError("C’è già un lavoro in corso: attendi la fine o fermalo.")
        job_id = time.strftime("%Y%m%d-%H%M%S")
        while job_id in JOBS:
            job_id += "-2"
        (ROOT / "logs").mkdir(parents=True, exist_ok=True)
        record = {"id": job_id, "kind": kind, "title": title, "status": "running", "created": int(time.time()),
                  "finished": None, "exit_code": None, "command": [Path(exe).name, *args], **extra}
        job = JOBS[job_id] = Job(record)
        job.push("$ unsloth " + " ".join(args))
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "COLUMNS": "160", "NO_COLOR": "1"}
        try:
            job.proc = subprocess.Popen([exe, *_PREFIX, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, env=env, creationflags=CREATE_NO_WINDOW,
                                        cwd=str(ROOT))
        except OSError as e:
            record.update(status="error", finished=int(time.time()))
            job.push(f"Avvio non riuscito: {e}")
            _save()
            raise FinetuneError(f"Avvio di Unsloth non riuscito: {e}") from e
        _save()
    threading.Thread(target=_read, args=(job,), daemon=True).start()
    return job.view(0)


def _read(job: Job) -> None:
    proc = job.proc
    assert proc and proc.stdout
    pending = ""
    for chunk in iter(lambda: proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096), b""):
        pending += chunk.decode("utf-8", "replace")
        # le barre di avanzamento usano \r: tieni solo l'ultimo stato di ogni riga
        *lines, pending = re.split(r"\r?\n", pending)
        for line in lines:
            job.push(line.rsplit("\r", 1)[-1].rstrip())
    if pending.strip():
        job.push(pending.rsplit("\r", 1)[-1].rstrip())
    proc.stdout.close()
    code = proc.wait()
    with _lock:
        if job.record["status"] == "running":
            job.record["status"] = "done" if code == 0 else "error"
        job.record.update(exit_code=code, finished=int(time.time()))
        if job.record["kind"] == "export" and code == 0:
            job.push(f"Modello esportato in {job.record['output_dir']}")
        _save()


def stop(job_id: str) -> dict:
    job = JOBS.get(job_id)
    if not job:
        raise LookupError("Lavoro non trovato.")
    if job.proc and job.proc.poll() is None:
        job.record["status"] = "stopped"
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(job.proc.pid)], capture_output=True,
                           creationflags=CREATE_NO_WINDOW)
        else:
            job.proc.kill()
        job.push("Interrotto dall’utente.")
    return job.view()


def delete(job_id: str) -> None:
    with _lock:
        job = JOBS.get(job_id)
        if not job:
            raise LookupError("Lavoro non trovato.")
        if job.record["status"] == "running":
            raise FinetuneError("Ferma il lavoro prima di eliminarlo.")
        if job.record["kind"] == "train":
            shutil.rmtree(job.record["output_dir"], ignore_errors=True)
        job.log_path().unlink(missing_ok=True)
        del JOBS[job_id]
        _save()


# ---------------------------------------------------------------- addestramento
def _num(params: dict, key: str, cast, low, high, default):
    value = params.get(key, default)
    if value in (None, ""):
        return default
    try:
        value = cast(value)
    except (TypeError, ValueError) as e:
        raise FinetuneError(f"Valore non valido per {key}.") from e
    if not low <= value <= high:
        raise FinetuneError(f"{key} deve essere tra {low} e {high}.")
    return value


def train(params: dict) -> dict:
    model = str(params.get("model") or "").strip()
    if not model or not (HF_ID.match(model) or (Path(model).is_absolute() and Path(model).is_dir())):
        raise FinetuneError("Indica il modello di partenza come id Hugging Face (es. unsloth/Qwen3-0.6B) o una cartella.")
    dataset = str(params.get("dataset") or "").strip()
    local = str(params.get("local_dataset") or "").strip()
    if bool(dataset) == bool(local):
        raise FinetuneError("Scegli un dataset di Hugging Face oppure un file caricato.")
    if dataset and not HF_ID.match(dataset):
        raise FinetuneError("Il dataset deve essere un id Hugging Face (utente/nome).")
    if local:
        local_path = (DATASETS_DIR / Path(local).name)
        if not local_path.is_file():
            raise FinetuneError("File del dataset non trovato.")
    fmt = params.get("format_type") or "auto"
    if fmt not in FORMATS:
        raise FinetuneError("Formato del dataset non valido.")
    kind = params.get("training_type") or "lora"
    if kind not in ("lora", "full"):
        raise FinetuneError("Tipo di addestramento non valido.")
    values = {
        "max-seq-length": _num(params, "max_seq_length", int, 128, 131072, 2048),
        "num-epochs": _num(params, "num_epochs", int, 1, 100, 1),
        "max-steps": _num(params, "max_steps", int, 0, 1_000_000, 0),
        "learning-rate": _num(params, "learning_rate", float, 1e-7, 1e-2, 2e-4),
        "batch-size": _num(params, "batch_size", int, 1, 256, 2),
        "gradient-accumulation-steps": _num(params, "gradient_accumulation_steps", int, 1, 512, 4),
        "lora-r": _num(params, "lora_r", int, 1, 1024, 16),
        "lora-alpha": _num(params, "lora_alpha", int, 1, 2048, 16),
    }
    load_4bit = params.get("load_in_4bit", True) is not False
    dry_run = params.get("dry_run") is True
    title = str(params.get("title") or "").strip()[:80] or f"{model.split('/')[-1]} · {(dataset or local).split('/')[-1]}"
    job_dir_placeholder = "{output}"
    args = ["train", "--model", model, "--format-type", fmt, "--training-type", kind,
            "--load-in-4bit" if load_4bit else "--no-load-in-4bit", "--output-dir", job_dir_placeholder]
    args += ["--dataset", dataset] if dataset else ["--local-dataset", str(DATASETS_DIR / Path(local).name)]
    for key, value in values.items():
        args += [f"--{key}", str(value)]
    if dry_run:
        args.append("--dry-run")
    output = RUNS_DIR / time.strftime("%Y%m%d-%H%M%S")
    args = [str(output) if a == job_dir_placeholder else a for a in args]
    params_view = {"model": model, "dataset": dataset or None, "local_dataset": Path(local).name if local else None,
                   "format_type": fmt, "training_type": kind, "load_in_4bit": load_4bit, "dry_run": dry_run,
                   **{k.replace("-", "_"): v for k, v in values.items()}}
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    return _start("train", title + (" (verifica)" if dry_run else ""), args,
                  {"output_dir": str(output), "params": params_view})


def checkpoints(output: Path) -> list[dict]:
    if not output.is_dir():
        return []
    found = []
    for marker in ("adapter_config.json", "config.json"):
        for file in output.rglob(marker):
            folder = file.parent
            if len(folder.relative_to(output).parts) <= 3 and str(folder) not in (f["path"] for f in found):
                found.append({"path": str(folder), "name": folder.relative_to(output).as_posix() or "finale",
                              "adapter": marker == "adapter_config.json", "modified": int(folder.stat().st_mtime)})
    return sorted(found, key=lambda f: f["modified"], reverse=True)


def export(job_id: str, checkpoint: str, fmt: str = "gguf", quantization: str = "q4_k_m", name: str = "") -> dict:
    job = JOBS.get(job_id)
    if not job or job.record["kind"] != "train":
        raise LookupError("Addestramento non trovato.")
    output = Path(job.record["output_dir"]).resolve()
    target = Path(checkpoint).resolve()
    if target != output and output not in target.parents:
        raise FinetuneError("Il checkpoint deve appartenere a questo addestramento.")
    if not target.is_dir():
        raise FinetuneError("Checkpoint non trovato.")
    if fmt not in EXPORT_FORMATS or quantization not in QUANTS:
        raise FinetuneError("Formato di esportazione non valido.")
    slug = SLUG.sub("-", name.strip() or f"{job.record['params']['model'].split('/')[-1]}-ft-{job_id}").strip("-.")[:80]
    dest = MODELS_DIR / slug
    if dest.exists():
        raise FinetuneError(f"Esiste già un modello chiamato {slug}.")
    args = ["export", str(target), str(dest), "--format", fmt, "--max-seq-length",
            str(job.record["params"].get("max_seq_length", 2048))]
    if fmt == "gguf":
        args += ["--quantization", quantization]
    return _start("export", f"Esporta {slug} ({fmt}{' ' + quantization if fmt == 'gguf' else ''})", args,
                  {"output_dir": str(dest), "source": job_id, "params": {"format": fmt, "quantization": quantization}})


# ---------------------------------------------------------------- dataset e verifica
def datasets() -> list[dict]:
    if not DATASETS_DIR.is_dir():
        return []
    return [{"name": f.name, "size": f.stat().st_size, "modified": int(f.stat().st_mtime)}
            for f in sorted(DATASETS_DIR.iterdir()) if f.is_file() and f.suffix.lower() in DATASET_TYPES]


def save_dataset(stream: BinaryIO, filename: str) -> dict:
    name = SLUG.sub("-", Path(filename or "").name).strip("-.")
    if not name or Path(name).suffix.lower() not in DATASET_TYPES:
        raise FinetuneError("Carica un file JSON, JSONL, CSV, Parquet o di testo.")
    DATASETS_DIR.mkdir(parents=True, exist_ok=True)
    dest = DATASETS_DIR / name
    tmp = dest.with_name(dest.name + ".part")
    size = 0
    with open(tmp, "wb") as out:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_DATASET_BYTES:
                out.close()
                tmp.unlink(missing_ok=True)
                raise FinetuneError("Il dataset supera 512 MB.")
            out.write(chunk)
    tmp.replace(dest)
    return {"name": dest.name, "size": size}


def delete_dataset(name: str) -> None:
    target = DATASETS_DIR / Path(name).name
    if target.is_file():
        target.unlink()


# ---------------------------------------------------------------- editor del dataset
EDIT_LIMIT = 25 * 1024 * 1024
EDITABLE = (".jsonl", ".json")


def _dataset_path(name: str) -> Path:
    target = DATASETS_DIR / Path(name or "").name
    if not target.is_file():
        raise LookupError("Dataset non trovato.")
    return target


def guess_format(row) -> str:
    if not isinstance(row, dict):
        return "raw"
    if isinstance(row.get("messages"), list):
        return "chatml"
    if isinstance(row.get("conversations"), list):
        return "sharegpt"
    if "instruction" in row and "output" in row:
        return "alpaca"
    if "text" in row:
        return "text"
    return "raw"


def _load_rows(target: Path) -> list:
    if target.suffix.lower() not in EDITABLE:
        raise FinetuneError("Si possono modificare solo i dataset JSONL o JSON.")
    if target.stat().st_size > EDIT_LIMIT:
        raise FinetuneError("Il dataset è troppo grande per l’editor (oltre 25 MB).")
    text = target.read_text("utf-8-sig")
    if target.suffix.lower() == ".json":
        try:
            data = json.loads(text or "[]")
        except ValueError as e:
            raise FinetuneError(f"JSON non valido: {e}") from e
        if not isinstance(data, list):
            raise FinetuneError("Il file JSON deve contenere un elenco di esempi.")
        return data
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError as e:
            raise FinetuneError(f"Riga {number} non valida: {e}") from e
    return rows


def _write_rows(target: Path, rows: list) -> None:
    if target.suffix.lower() == ".json":
        body = json.dumps(rows, ensure_ascii=False, indent=1)
    else:
        body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    tmp = target.with_name(target.name + ".part")
    tmp.write_text(body, "utf-8")
    tmp.replace(target)


def read_rows(name: str, offset: int = 0, limit: int = 50) -> dict:
    target = _dataset_path(name)
    rows = _load_rows(target)
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), 200))
    formats: dict[str, int] = {}
    for r in rows[:500]:
        f = guess_format(r)
        formats[f] = formats.get(f, 0) + 1
    return {"name": target.name, "total": len(rows), "offset": offset,
            "format": max(formats, key=formats.get) if formats else "chatml",
            "rows": [{"index": offset + i, "data": r} for i, r in enumerate(rows[offset:offset + limit])]}


def edit_rows(name: str, changes: dict) -> dict:
    """Applica in un colpo solo: set {indice: riga}, delete [indici], append [righe]."""
    target = _dataset_path(name)
    job = running()
    if job and job.record.get("params", {}).get("local_dataset") == target.name:
        raise FinetuneError("Il dataset è in uso da un addestramento in corso.")
    rows = _load_rows(target)
    for key, value in (changes.get("set") or {}).items():
        i = int(key)
        if not 0 <= i < len(rows):
            raise FinetuneError(f"Riga {i + 1} inesistente.")
        rows[i] = value
    drop = {int(i) for i in changes.get("delete") or []}
    if drop:
        rows = [r for i, r in enumerate(rows) if i not in drop]
    rows.extend(changes.get("append") or [])
    _write_rows(target, rows)
    return {"name": target.name, "total": len(rows)}


def create_dataset(name: str) -> dict:
    clean = SLUG.sub("-", Path(name or "").name).strip("-.")
    if not clean:
        raise FinetuneError("Dai un nome al dataset.")
    if Path(clean).suffix.lower() not in EDITABLE:
        clean += ".jsonl"
    DATASETS_DIR.mkdir(parents=True, exist_ok=True)
    target = DATASETS_DIR / clean
    if target.exists():
        raise FinetuneError("Esiste già un dataset con questo nome.")
    _write_rows(target, [])
    return {"name": target.name, "size": 0}


def doctor() -> dict:
    exe = binary()
    if not exe:
        return {"ok": False, "output": "Unsloth Studio non è installato."}
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "COLUMNS": "120", "NO_COLOR": "1"}
    try:
        done = subprocess.run([exe, "doctor"], capture_output=True, timeout=180, env=env, stdin=subprocess.DEVNULL,
                              creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "La verifica non ha risposto entro 3 minuti."}
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    return {"ok": done.returncode == 0, "output": text[-20000:]}


def info() -> dict:
    exe = binary()
    return {"available": bool(exe), "binary": exe, "jobs": jobs(), "datasets": datasets(),
            "formats": FORMATS, "export_formats": EXPORT_FORMATS, "quantizations": QUANTS}
