"""API HTTP di Lumen Studio + server dei file statici della UI."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import mimetypes
import os
import subprocess
import threading
import uuid
import zipfile
import zlib
from collections import deque
from contextlib import aclosing, asynccontextmanager, closing
from dataclasses import asdict
from pathlib import Path, PureWindowsPath
from typing import Any, Literal
from urllib.parse import quote

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt, ValidationError
from sse_starlette.sse import AppStatus, EventSourceResponse

from . import chat as chatmod
from . import chat_archive, chat_package, chat_titles, memory_files, memory_guide, memory_jobs, memory_private
from . import api_endpoints, audio_transcription, branches, chat_search, clarifications, cli_providers, connectors, db, engines, folder_access, guard, image_generation, mcp_client, memory, models_hub, rag, skills, tools, turn_journal, turns, versions, web_tools, workspace
from . import auto_review, git_panel, github_review, model_comparison, open_with, plugins, project_instructions, remote_artifacts, remote_jobs, schedules, semantic_index, terminal, worktrees
from . import app_identity, browser as browser_module, browser_policy
from .browser import legacy_browser as browser  # pannello legacy; gli strumenti usano browser.browser
from .shell_link import link as shell_link
from .config import DATA_DIR, ROOT, find_audio_server, find_llama_server, find_strata, load_settings, replace_setting, save_settings
from . import embeddings, engine_updates, extensa, library, media_clips, office, strata
from .engines import CREATE_NO_WINDOW, manager
from .mcp_client import mcp_manager

STATIC = ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    versions.recover()
    turn_journal.recover()
    model_comparison.recover()
    workspace.init()
    guard.init()
    try:
        await asyncio.to_thread(memory_guide.install)
        await asyncio.to_thread(memory_files.migrate_legacy)
        await asyncio.to_thread(memory_files.sync)
        memory_jobs.recover()
    except Exception:  # noqa: BLE001 - la memoria non deve impedire l'avvio
        logging.getLogger(__name__).exception("Preparazione della memoria non riuscita")
    models_hub.downloads.restore()
    mcp_start = asyncio.create_task(mcp_manager.reload())
    indexing_stop = threading.Event()
    indexing = asyncio.create_task(asyncio.to_thread(semantic_index.run, indexing_stop))
    scheduler = asyncio.create_task(schedules.loop())
    try:
        yield
    finally:
        scheduler.cancel()
        terminal.shutdown()
        indexing_stop.set()
        semantic_index.wake.set()
        await turns.shutdown()
        await model_comparison.shutdown()
        await models_hub.downloads.close()
        await asyncio.to_thread(chat_titles.helper.close)
        mcp_start.cancel()
        await asyncio.gather(mcp_start, indexing, return_exceptions=True)
        await mcp_manager.close()
        await manager.unload()
        await browser.close()


app = FastAPI(title="Lumen Studio", lifespan=lifespan)


# ---------------------------------------------------------------- sistema
@app.get("/api/system")
async def system():
    return {**models_hub.system_info(), "engine": manager.status()}


@app.get("/api/guard")
async def guard_stats(limit: int = 60):
    return guard.stats(limit)


@app.put("/api/guard")
async def guard_settings(body: dict = Body(...)):
    return guard.save(body)


@app.delete("/api/guard/log")
async def guard_clear():
    db.execute("DELETE FROM guard_log")
    return {"ok": True}


@app.get("/api/settings")
async def get_settings():
    return load_settings()


@app.put("/api/settings")
async def put_settings(patch: dict = Body(...)):
    return save_settings(patch)


@app.put("/api/search/settings")
async def put_search_settings(body: web_tools.SearchSettings):
    return save_settings({"search": body.model_dump()})


# ---------------------------------------------------------------- engine
_devices: dict[str, list[str]] = {}


def llama_devices(binary: str | None) -> list[str]:
    if not binary:
        return []
    if binary not in _devices:
        try:
            out = subprocess.run([binary, "--list-devices"], capture_output=True, text=True, timeout=30,
                                 env=engines.engine_env(binary), creationflags=CREATE_NO_WINDOW)
            _devices[binary] = [ln.strip() for ln in (out.stdout + out.stderr).splitlines()
                                if ":" in ln and not ln.lower().startswith("available")]
        except Exception:
            _devices[binary] = []
    return _devices[binary]


@app.get("/api/engines")
async def list_engines():
    s = load_settings()
    llama = find_llama_server()
    devices = await asyncio.to_thread(llama_devices, llama)
    return [{
        "id": eid, "name": e["name"], "description": e["description"], "groups": e["groups"], "fields": e["fields"],
        "binary": llama if eid == "llamacpp" else find_strata() if eid == "strata" else extensa.find_binary(),
        "devices": devices if eid == "llamacpp" else [],
        "port": s["engines"][eid]["port"],
    } for eid, e in engines.ENGINES.items()]


@app.get("/api/engine/status")
async def engine_status():
    return manager.status()


@app.get("/api/engines/updates")
async def engine_updates_status(refresh: bool = False):
    return await engine_updates.updates.status(refresh)


@app.post("/api/engines/updates", status_code=202)
async def start_engine_update(body: dict = Body(...)):
    try:
        return await engine_updates.updates.start(
            body.get("component", ""), body.get("version", ""), body.get("family", ""), body.get("variant", "")
        )
    except engines.EngineBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(400, str(exc)) from exc


class EngineUpdateChoice(BaseModel):
    component: str
    version: str


@app.post("/api/engines/updates/batch", status_code=202)
async def start_engine_updates(body: list[EngineUpdateChoice]):
    try:
        return {"jobs": await engine_updates.updates.start_batch([item.model_dump() for item in body])}
    except engines.EngineBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/engine/logs")
async def engine_logs(since: int = 0):
    logs = list(manager.logs)
    return {"lines": logs[since:] if since <= len(logs) else logs, "total": len(logs)}


@app.post("/api/engine/load")
async def engine_load(body: dict = Body(...)):
    engine = body.get("engine", "llamacpp")
    if engine not in engines.ENGINES:
        raise HTTPException(400, "Engine sconosciuto")
    mid = body.get("model_id")
    try:
        model = await asyncio.to_thread(engines.get_model, engine, mid) if mid else None
        if mid and not model:
            raise HTTPException(404, "Modello non trovato")
        params = body.get("params") or engines.profile(mid, engine, model)
        return await manager.load(engine, model, params)
    except HTTPException:
        raise
    except strata.UnsupportedModel as e:
        raise HTTPException(422, str(e)) from e
    except engines.EngineBusy as e:
        raise HTTPException(409, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.post("/api/engine/unload")
async def engine_unload():
    try:
        return await manager.unload()
    except engines.EngineBusy as e:
        raise HTTPException(409, str(e)) from e


BENCH_PATH = DATA_DIR / "benchmarks.json"
BENCH_TEXT = ("La KV cache memorizza chiavi e valori dell'attenzione per ogni token già elaborato, così che la "
              "generazione non debba ricalcolarli. ") * 60


def _benchmarks():
    try:
        rows = json.loads(BENCH_PATH.read_text("utf-8"))
        return rows if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


@app.post("/api/engine/bench")
async def engine_bench(family: str = "", variant: str = ""):
    """Misura prefill e generazione con le impostazioni correnti (circa 2000 token in ingresso, 200 in uscita)."""
    import httpx
    async with manager.borrow_ready() as state:
        if not state:
            raise HTTPException(400, "Carica prima un modello")
        params = state.get("params") or {}
        catalog = state.get("catalog")
        if not catalog and state.get("engine") == "strata" and not state.get("model_id"):
            catalog = [params.get("family"), params.get("model")]
        if family and catalog != [family, variant]:
            raise HTTPException(409, "Il modello attivo è cambiato.")
        base = manager.base_url()
        async with httpx.AsyncClient(timeout=900) as c:
            r = await c.post(f"{base}/chat/completions", json={
                "model": state.get("served_id") or "local", "max_tokens": 200, "temperature": 0.7,
                "messages": [{"role": "user", "content": f"Riassumi in italiano:\n\n{BENCH_TEXT}"}],
                "chat_template_kwargs": {"enable_thinking": False}, "cache_prompt": False,
            })
            r.raise_for_status()
            t = r.json().get("timings") or {}
    gpus = models_hub.gpu_info()
    res = {
        "model_id": state.get("model_id"), "engine": state.get("engine"), "time": db.now(),
        "prefill": t.get("prompt_per_second"), "gen": t.get("predicted_per_second"),
        "prompt_n": t.get("prompt_n"), "gen_n": t.get("predicted_n"),
        "vram": gpus[0]["vram_used"] if gpus else None, "params": state.get("params"),
        "catalog": catalog,
    }
    hist = _benchmarks()
    hist.append(res)
    BENCH_PATH.write_text(json.dumps(hist[-200:], ensure_ascii=False), "utf-8")
    return res


@app.get("/api/engine/bench")
async def engine_bench_history(model_id: str):
    return [h for h in _benchmarks() if h.get("model_id") == model_id][-12:]


@app.get("/api/model-comparisons")
async def model_comparisons():
    return model_comparison.list_recent()


@app.post("/api/model-comparisons", status_code=202)
async def start_model_comparison(body: model_comparison.ComparisonRequest):
    try:
        return {"id": model_comparison.start(body)}
    except chatmod.BusyChat as error:
        raise HTTPException(409, str(error)) from error
    except (LookupError, ValueError) as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/model-comparisons/{run_id}")
async def get_model_comparison(run_id: str):
    try:
        return model_comparison.report_for(run_id)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@app.post("/api/model-comparisons/{run_id}/stop")
async def stop_model_comparison(run_id: str):
    try:
        model_comparison.stop(run_id)
        return {"ok": True}
    except LookupError as error:
        raise HTTPException(404, str(error)) from error


@app.post("/api/engine/preview")
async def engine_preview(body: dict = Body(...)):
    engine = body.get("engine", "llamacpp")
    model = await asyncio.to_thread(engines.get_model, engine, body["model_id"]) if body.get("model_id") else None
    return {"command": engines.preview(engine, model, body.get("params") or {})}


class StrataTuningRequest(BaseModel):
    params: dict
    model_id: str | None = None


@app.post("/api/engine/strata-plan")
async def strata_tuning_plan(body: StrataTuningRequest):
    try:
        model = await asyncio.to_thread(engines.get_model, "strata", body.model_id) if body.model_id else None
        if body.model_id and model is None:
            raise HTTPException(404, "Modello non trovato.")
        if model and model.get("load_error"):
            raise ValueError(model["load_error"])
        command = engines.command_for("strata", model, body.params)
        result = await asyncio.to_thread(strata.plan, command[0], command[1:])
        details = strata.tuning_plan(result)
        if model and model.get("name"):
            details["model"] = model["name"]
        return details
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/profiles/{model_id}")
async def get_profile(model_id: str, engine: str = "llamacpp"):
    if engine not in engines.ENGINES:
        raise HTTPException(400, "Engine sconosciuto")
    mid = None if model_id == "_" else model_id
    model = await asyncio.to_thread(engines.get_model, engine, mid) if mid else None
    return engines.profile(mid, engine, model)


@app.put("/api/profiles/{model_id}")
async def put_profile(model_id: str, engine: str = "llamacpp", params: dict = Body(...)):
    db.execute("INSERT OR REPLACE INTO profiles VALUES (?,?,?,?)", (model_id, engine, json.dumps(params), db.now()))
    return {"ok": True}


@app.delete("/api/profiles/{model_id}")
async def reset_profile(model_id: str, engine: str = "llamacpp"):
    db.execute("DELETE FROM profiles WHERE model_id=? AND engine=?", (model_id, engine))
    return await get_profile(model_id, engine)


# -- preset salvati: più set di impostazioni con un nome per ogni modello ed engine
def _preset(row: dict) -> dict:
    return {"id": row["id"], "name": row["name"], "params": db.jloads(row["params"], {}),
            "created": row["created"], "used": row["used"]}


def _preset_row(model_id: str, preset_id: str) -> dict:
    row = db.row("SELECT * FROM engine_presets WHERE id=? AND model_id=?", (preset_id, model_id))
    if not row:
        raise HTTPException(404, "Preset non trovato")
    return row


@app.get("/api/presets/{model_id}")
async def list_presets(model_id: str, engine: str = "llamacpp"):
    rows = db.rows("SELECT * FROM engine_presets WHERE model_id=? AND engine=? ORDER BY COALESCE(used, created) DESC",
                   (model_id, engine))
    return [_preset(r) for r in rows]


@app.post("/api/presets/{model_id}")
async def create_preset(model_id: str, engine: str = "llamacpp", body: dict = Body(...)):
    if engine not in engines.ENGINES:
        raise HTTPException(400, "Engine sconosciuto")
    name = str(body.get("name") or "").strip()[:80]
    params = body.get("params")
    if not name or not isinstance(params, dict):
        raise HTTPException(400, "Servono un nome e le impostazioni")
    if db.row("SELECT 1 FROM engine_presets WHERE model_id=? AND engine=? AND name=?", (model_id, engine, name)):
        raise HTTPException(409, f"Esiste già un preset chiamato «{name}»")
    pid = uuid.uuid4().hex[:16]
    db.execute("INSERT INTO engine_presets VALUES (?,?,?,?,?,?,?)",
               (pid, model_id, engine, name, json.dumps(params), db.now(), db.now()))
    return _preset(_preset_row(model_id, pid))


@app.put("/api/presets/{model_id}/{preset_id}")
async def update_preset(model_id: str, preset_id: str, body: dict = Body(...)):
    row = _preset_row(model_id, preset_id)
    name = str(body.get("name") or row["name"]).strip()[:80] or row["name"]
    if name != row["name"] and db.row("SELECT 1 FROM engine_presets WHERE model_id=? AND engine=? AND name=? AND id<>?",
                                      (model_id, row["engine"], name, preset_id)):
        raise HTTPException(409, f"Esiste già un preset chiamato «{name}»")
    params = body.get("params")
    db.execute("UPDATE engine_presets SET name=?, params=? WHERE id=?",
               (name, json.dumps(params) if isinstance(params, dict) else row["params"], preset_id))
    return _preset(_preset_row(model_id, preset_id))


@app.delete("/api/presets/{model_id}/{preset_id}")
async def delete_preset(model_id: str, preset_id: str):
    _preset_row(model_id, preset_id)
    db.execute("DELETE FROM engine_presets WHERE id=?", (preset_id,))
    return {"ok": True}


@app.post("/api/presets/{model_id}/{preset_id}/apply")
async def apply_preset(model_id: str, preset_id: str):
    """Copia il preset nelle impostazioni del modello: il prossimo caricamento le usa."""
    row = _preset_row(model_id, preset_id)
    db.execute("INSERT OR REPLACE INTO profiles VALUES (?,?,?,?)", (model_id, row["engine"], row["params"], db.now()))
    db.execute("UPDATE engine_presets SET used=? WHERE id=?", (db.now(), preset_id))
    return _preset(_preset_row(model_id, preset_id))


# installazione Strata (solo su clic esplicito dell'utente nella UI)
strata_install = {"status": "idle", "lines": deque(maxlen=500)}


@app.post("/api/engines/strata/install")
async def install_strata():
    if strata_install["status"] == "running":
        return {"status": "running"}
    strata_install["status"] = "running"
    strata_install["lines"].clear()
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
           "irm -TimeoutSec 120 https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex"]

    def run():
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
            for raw in iter(p.stdout.readline, b""):  # type: ignore[union-attr]
                strata_install["lines"].append(raw.decode("utf-8", errors="replace").rstrip())
            strata_install["status"] = "done" if p.wait() == 0 else "error"
        except Exception as e:  # noqa: BLE001
            strata_install["lines"].append(str(e))
            strata_install["status"] = "error"

    threading.Thread(target=run, daemon=True).start()
    return {"status": "running"}


@app.get("/api/engines/strata/install")
async def install_strata_status():
    return {"status": strata_install["status"], "lines": list(strata_install["lines"]), "binary": find_strata()}


# ---------------------------------------------------------------- modelli e hub
@app.get("/api/models")
async def local_models():
    ms = await asyncio.to_thread(models_hub.scan_local)
    await asyncio.to_thread(image_generation.describe_models, ms)
    transcriber = bool(find_audio_server())
    saved = {r["model_id"]: db.jloads(r["params"], {}) for r in db.rows("SELECT model_id, params FROM profiles WHERE engine='llamacpp'")}
    defaults = engines.defaults("llamacpp")
    for m in ms:
        if m.get("kind") == "transcription":
            m["transcription_available"] = transcriber and not m.get("load_error")
        p = saved.get(m["id"], {})
        ctx = p.get("ctx_size") or min(32768, (m.get("meta") or {}).get("context_length") or 32768)
        m["estimate"] = models_hub.estimate_memory(m, ctx, p.get("cache_type_k") or defaults.get("cache_type_k") or "f16", p)
        m["fit"] = models_hub.fit_label(m["estimate"]["weights"])
    return ms


@app.get("/api/models/strata")
async def local_strata_models():
    if not find_strata():
        return []
    try:
        models = await local_models()
        candidates = [m for m in models if m["kind"] == "chat" and m["meta"].get("architecture") and not m["load_error"]]
        inventory = await asyncio.to_thread(strata.bridge, "installed", *(m["path"] for m in candidates))
        compatible = set(inventory["compatible"])
        return [*(strata.catalog_model(row) for row in inventory["models"]),
                *(m for m in candidates if m["path"] in compatible)]
    except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/models/extensa")
async def local_extensa_models():
    models = await asyncio.to_thread(extensa.scan_models)
    times = engines._load_times()
    for m in models:
        m["load_time"] = times.get(m["id"])
    return models


async def _run_local_job(request: Request, work, *args, **kwargs):
    interrupted = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(work, *args, **kwargs, cancelled=interrupted.is_set))
    try:
        while not task.done():
            await asyncio.wait((task,), timeout=.25)
            if not task.done() and await request.is_disconnected():
                interrupted.set()
        return task.result()
    finally:
        if not task.done():
            interrupted.set()
            await asyncio.gather(task, return_exceptions=True)


@app.post("/api/audio/transcribe")
async def transcribe_audio(request: Request, file: UploadFile = File(...), model_id: str | None = Form(None)):
    try:
        transcript = await _run_local_job(request, audio_transcription.transcribe, file.file, file.filename or "", model_id=model_id)
        return {**asdict(transcript), "formatted": transcript.render()}
    except audio_transcription.TranscriptionError as error:
        raise HTTPException(400, str(error)) from error
    except InterruptedError as error:
        raise HTTPException(499, str(error)) from error
    finally:
        await file.close()


@app.post("/api/images/generate")
async def generate_image(request: Request, body: image_generation.ImageRequest):
    try:
        result = await _run_local_job(request, image_generation.generate, body)
    except image_generation.GenerationError as error:
        raise HTTPException(400, str(error)) from error
    except InterruptedError as error:
        raise HTTPException(499, str(error)) from error
    return {"image": "data:image/png;base64," + base64.b64encode(result.data).decode(),
            "model": result.model, "seed": result.seed, "width": result.width, "height": result.height}


@app.get("/api/models/{mid}/estimate")
async def model_estimate(mid: str, ctx: int = 0, kv: str = "q8_0"):
    m = await asyncio.to_thread(models_hub.get_model, mid)
    if not m:
        raise HTTPException(404, "Modello non trovato")
    return models_hub.estimate_memory(m, ctx, kv, engines.profile(mid, "llamacpp", m))


@app.get("/api/hub/search")
async def hub_search(q: str = ""):
    try:
        return await models_hub.hf_search(q or "unsloth")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Hugging Face non raggiungibile: {e}")


def _catalog_params(family: str, variant: str) -> dict:
    return {**dict.fromkeys(engines.defaults("strata")), "family": family, "model": variant}


@app.get("/api/hub/strata")
async def strata_catalog():
    try:
        catalog = await asyncio.to_thread(strata.bridge, "catalog")
        measurements = {tuple(b["catalog"]): b for b in _benchmarks() if b.get("catalog") and b.get("gen")}
        for model in catalog["models"]:
            bench = measurements.get((model["family"], model["variant"]))
            if bench:
                model["benchmark"] = {key: bench.get(key) for key in ("gen", "prefill", "prompt_n", "gen_n")}
        return catalog
    except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/hub/strata/plan")
async def strata_catalog_plan(family: str, variant: str):
    try:
        cmd = engines.command_for("strata", None, _catalog_params(family, variant))
        plan = await asyncio.to_thread(strata.plan, cmd[0], cmd[1:])
        download = plan["download"]
        offer, problem = None, None
        if not download["engine_usable"]:
            try:
                offer = await asyncio.to_thread(engine_updates.shape_offer, family, variant)
            except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                problem = str(exc)
        return {"engine_ready": download["engine_usable"], "download_gb": download["gb"],
                "engine_offer": engine_updates.public_offer(offer) if offer else None, "engine_error": problem}
    except (ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/hub/strata/load")
async def strata_catalog_load(body: dict = Body(...)):
    try:
        family, variant = body["family"], body["variant"]
        rows = (await asyncio.to_thread(strata.bridge, "catalog-local"))["models"]
        row = next((row for row in rows if (row["family"], row["variant"]) == (family, variant)), None)
        if not row:
            raise ValueError("Variante Strata non trovata nel catalogo.")
        return await manager.load("strata", strata.catalog_model(row), _catalog_params(family, variant))
    except engines.EngineBusy as exc:
        raise HTTPException(409, str(exc)) from exc
    except (KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/hub/files")
async def hub_files(repo: str):
    try:
        result = await models_hub.hf_files(repo)
        benchmarks = {b["model_id"]: b["gen"] for b in _benchmarks() if b.get("model_id")
                      and b.get("engine") == "llamacpp" and b.get("gen")}
        if benchmarks:
            local = await asyncio.to_thread(models_hub.scan_local)
            measured = {m["name"]: benchmarks[m["id"]] for m in local if m["id"] in benchmarks
                        and m["repo"].lower() == repo.lower()}
            for variant in result["variants"]:
                if variant["name"] in measured:
                    variant["local_tok_s"] = measured[variant["name"]]
        return result
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e))


@app.get("/api/hub/card")
async def hub_card(repo: str):
    try:
        return {"card": await models_hub.hf_card(repo)}
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/hub/download")
async def hub_download(body: dict = Body(...)):
    try:
        return models_hub.downloads.start(body.get("repo"), body.get("files"))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


def _ple_download() -> dict | None:
    files = [strata.PLE_FILES["q8"]]
    return next((d for d in models_hub.downloads.list() if d["repo"] == strata.PLE_REPO and d["files"] == files), None)


@app.get("/api/strata/ple-table")
async def strata_ple_table():
    """The Q8_0 n-gram table of Qwen4: where it is, or how its download is going."""
    path = await asyncio.to_thread(strata.ple_table_path, "q8")
    return {"present": bool(path), "path": str(path) if path else None, "size": strata.PLE_SIZES["q8"],
            "download": _ple_download()}


@app.post("/api/strata/ple-table/download")
async def strata_ple_table_download():
    try:
        return models_hub.downloads.start(strata.PLE_REPO, [strata.PLE_FILES["q8"]])
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/hub/downloads")
async def hub_downloads():
    return models_hub.downloads.list()


@app.delete("/api/hub/downloads/{did}")
async def hub_cancel(did: str):
    if did in models_hub.downloads.items:
        await models_hub.downloads.pause(did, status="cancelled")
    return {"ok": True}


@app.post("/api/hub/downloads/{did}/pause")
async def hub_pause(did: str):
    try:
        return await models_hub.downloads.pause(did)
    except KeyError as error:
        raise HTTPException(404, "Download non trovato.") from error


@app.post("/api/hub/downloads/{did}/resume")
async def hub_resume(did: str):
    try:
        return models_hub.downloads.resume(did)
    except KeyError as error:
        raise HTTPException(404, "Download non trovato.") from error


# ---------------------------------------------------------------- progetti
def _project_out(project: dict) -> dict:
    policy = folder_access.for_project(project)
    return {**project, "skill_slugs": skills.project_slugs(project),
            "folder_policy": policy.model_dump() if policy else None,
            "mcp_servers": mcp_client.project_servers(project)}


def _project_policy(value) -> str | None:
    if value is None:
        return None
    try:
        return folder_access.Policy.model_validate(value).model_dump_json()
    except ValidationError as e:
        detail = e.errors(include_url=False)[0]
        raise HTTPException(400, f"Regole cartella: {detail['msg']}") from e


def _project_busy(pid: str) -> bool:
    active = chatmod.RUNS.keys() | chatmod.COMPACTING | chatmod.BRANCHING | chatmod.RESTORING.keys()
    return any(db.row("SELECT 1 FROM chats WHERE id=? AND project_id=?", (cid, pid)) for cid in active)


def _project_skills(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(skills.valid_slug(slug) for slug in value):
        raise HTTPException(400, "Seleziona le skill da rendere disponibili nel progetto.")
    return json.dumps(list(dict.fromkeys(value)), ensure_ascii=False)


def _project_mcp(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(name, str) and name.strip() for name in value):
        raise HTTPException(400, "Seleziona i server MCP da rendere disponibili nel progetto.")
    return json.dumps(sorted(set(value)), ensure_ascii=False)


def _project_instructions_file(value) -> str | None:
    if value is not None and value not in project_instructions.FILE_NAMES:
        raise HTTPException(400, "Scegli AGENTS.md o CLAUDE.md come file di istruzioni.")
    return value


@app.get("/api/projects")
async def projects():
    return [_project_out(p) for p in db.rows("SELECT p.*, (SELECT COUNT(*) FROM chats c WHERE c.project_id=p.id) AS chats, "
                   "(SELECT COUNT(*) FROM documents d WHERE d.project_id=p.id) AS docs FROM projects p "
                   "ORDER BY updated DESC")]


@app.post("/api/projects")
async def create_project(body: dict = Body(...)):
    pid = db.new_id()
    name = body.get("name") or "Nuovo progetto"
    db.execute("INSERT INTO projects(id,name,instructions,folder,color,created,updated,skill_slugs,folder_policy,mcp_servers,instructions_file,memory_folder) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (pid, name, body.get("instructions", ""), body.get("folder", ""),
                body.get("color", "#17b88b"), db.now(), db.now(), _project_skills(body.get("skill_slugs")),
                _project_policy(body.get("folder_policy")), _project_mcp(body.get("mcp_servers")),
                _project_instructions_file(body.get("instructions_file")), memory_files.folder_name(name, pid)))
    return _project_out(db.row("SELECT * FROM projects WHERE id=?", (pid,)))


@app.put("/api/projects/{pid}")
async def update_project(pid: str, body: dict = Body(...)):
    project = db.row("SELECT * FROM projects WHERE id=?", (pid,))
    if project is None:
        raise HTTPException(404, "Progetto non trovato.")
    fields = {k: body[k] for k in ("name", "instructions", "folder", "color") if k in body}
    if "skill_slugs" in body:
        fields["skill_slugs"] = _project_skills(body["skill_slugs"])
    if "folder_policy" in body:
        fields["folder_policy"] = _project_policy(body["folder_policy"])
    if "mcp_servers" in body:
        fields["mcp_servers"] = _project_mcp(body["mcp_servers"])
    if "instructions_file" in body:
        fields["instructions_file"] = _project_instructions_file(body["instructions_file"])
    if body.get("memory_folder"):
        fields["memory_folder"] = memory_files.folder_name(str(body["memory_folder"]))
    if any(key in fields and fields[key] != project[key] for key in ("folder", "folder_policy", "mcp_servers")) and _project_busy(pid):
        raise HTTPException(409, "Attendi la fine delle operazioni del progetto prima di cambiare cartella o permessi.")
    if fields:
        fields["updated"] = db.now()
        db.execute(f"UPDATE projects SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), pid))
        if "name" in fields:
            turns.activity_changed()
    return _project_out(db.row("SELECT * FROM projects WHERE id=?", (pid,)))


@app.get("/api/projects/{pid}/instructions-file")
async def project_instructions_file(pid: str):
    project = db.row("SELECT * FROM projects WHERE id=?", (pid,))
    if project is None:
        raise HTTPException(404, "Progetto non trovato.")
    result = await asyncio.to_thread(project_instructions.read, project)
    return JSONResponse({**asdict(result), "message": project_instructions.STATUS_MESSAGES.get(result.status, "")},
                        headers={"Cache-Control": "no-store"})


@app.delete("/api/projects/{pid}")
async def delete_project(pid: str):
    if _project_busy(pid):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso prima di eliminare il progetto.")
    c = db.conn()
    with c:
        c.execute("UPDATE chats SET project_id=NULL WHERE project_id=?", (pid,))
        c.execute("UPDATE scheduled_tasks SET project_id=NULL WHERE project_id=?", (pid,))
        c.execute("DELETE FROM projects WHERE id=?", (pid,))
    for d in db.rows("SELECT id FROM documents WHERE project_id=?", (pid,)):
        rag.delete(d["id"])
    return {"ok": True}


# ---------------------------------------------------------------- attività pianificate
def _schedule_call(fn, *args):
    try:
        return fn(*args)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except chatmod.BusyChat as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/schedules")
async def list_schedules():
    return schedules.list_tasks()


@app.post("/api/schedules", status_code=201)
async def create_schedule(body: schedules.TaskIn):
    return _schedule_call(schedules.create, body)


@app.put("/api/schedules/{task_id}")
async def update_schedule(task_id: str, body: schedules.TaskPatch):
    return _schedule_call(schedules.update, task_id, body)


@app.delete("/api/schedules/{task_id}")
async def delete_schedule(task_id: str):
    _schedule_call(schedules.delete, task_id)
    return {"ok": True}


@app.post("/api/schedules/{task_id}/run", status_code=202)
async def run_schedule(task_id: str):
    return _schedule_call(schedules.fire, task_id, "manual")


# ---------------------------------------------------------------- chat
@app.get("/api/chats")
async def chats(project_id: str | None = None, q: str | None = None):
    sql, params = "SELECT id, project_id, title, model, updated, meta FROM chats", []
    conds = []
    if project_id:
        conds.append("project_id=?")
        params.append(project_id)
    if q:
        conds.append("(title LIKE ? OR id IN (SELECT chat_id FROM messages WHERE active=1 AND content LIKE ?))")
        params += [f"%{q}%", f"%{q}%"]
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    out = []
    for r in db.rows(sql + " ORDER BY updated DESC LIMIT 300", params):
        meta = db.jloads(r.pop("meta", None), {})
        r["pinned"] = bool(meta.get("pinned"))
        r["running"] = r["id"] in chatmod.RUNS
        out.append(r)
    return out


@app.post("/api/chats")
async def create_chat(body: dict = Body(default={})):
    cid = db.new_id()
    db.execute("INSERT INTO chats (id, project_id, title, model, created, updated) VALUES (?,?,?,?,?,?)",
               (cid, body.get("project_id"), "Nuova chat", body.get("model", ""), db.now(), db.now()))
    return db.row("SELECT * FROM chats WHERE id=?", (cid,))


@app.get("/api/chats/search")
def search_chats(q: str = Query(min_length=3, max_length=160), chat_id: str | None = None):
    with closing(db.connect()) as c:
        return chat_search.find(c, q, chat_id)


@app.get("/api/chats/{cid}")
async def get_chat(cid: str):
    return _chat_state(cid)


@app.get("/api/chats/{cid}/export")
async def export_chat(cid: str, format: Literal["markdown", "json", "zip"] = "markdown"):
    if format == "zip":
        task = asyncio.create_task(asyncio.to_thread(chat_package.build, cid))
        try:
            title, archive = await asyncio.shield(task)
        except asyncio.CancelledError:
            result = (await asyncio.gather(task, return_exceptions=True))[0]
            if isinstance(result, tuple):
                result[1].close()
            raise
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        def zip_chunks():
            with archive:
                while block := archive.read(256 * 1024):
                    yield block

        filename = quote(f"{title.strip() or 'Chat Lumen'}.lumen.zip", safe="")
        return StreamingResponse(zip_chunks(), media_type="application/zip", headers={
            "Content-Disposition": f"attachment; filename=chat.lumen.zip; filename*=UTF-8''{filename}",
            "Cache-Control": "no-store",
        })
    try:
        archive = await asyncio.to_thread(chat_archive.snapshot, cid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    title = archive.title.strip() or "Chat Lumen"
    if format == "json":
        payload = archive.model_dump_json(exclude_none=True).encode("utf-8")
        if len(payload) > chat_archive.MAX_ARCHIVE_BYTES:
            raise HTTPException(413, "La chat supera il limite del formato JSON. Puoi esportarla in Markdown.")
        suffix, content_type = "lumen.json", "application/json"
    else:
        payload = chat_archive.markdown(archive).encode("utf-8")
        suffix, content_type = "md", "text/markdown"
    filename = quote(f"{title}.{suffix}", safe="")
    return Response(payload, media_type=content_type, headers={
        "Content-Disposition": f"attachment; filename=chat.{suffix}; filename*=UTF-8''{filename}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.post("/api/chats/import", status_code=201)
async def import_chat(file: UploadFile = File(...), project_id: str | None = Form(None)):
    try:
        if file.size is not None and file.size > chat_package.MAX_PACKAGE_BYTES:
            raise HTTPException(413, "Il file supera il limite di 144 MiB.")
        is_zip = await asyncio.to_thread(zipfile.is_zipfile, file.file)
        await file.seek(0)
        if is_zip:
            task = asyncio.create_task(asyncio.to_thread(chat_package.restore, file.file, project_id or None))
        else:
            data = await file.read(chat_archive.MAX_ARCHIVE_BYTES + 1)
            if len(data) > chat_archive.MAX_ARCHIVE_BYTES:
                raise HTTPException(413, "Il file JSON supera il limite di 16 MiB.")
            archive = await asyncio.to_thread(chat_archive.Archive.model_validate_json, data)
            task = asyncio.create_task(asyncio.to_thread(chat_archive.restore, archive, project_id or None))
        try:
            cid = await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise
    except ValidationError as exc:
        raise HTTPException(400, "Il file non è un archivio di conversazione Lumen valido.") from exc
    except (ValueError, zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error) as exc:
        raise HTTPException(400, "L’archivio contiene file mancanti, non supportati o non integri.") from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    finally:
        await file.close()
    return {"id": cid}


@app.get("/api/chats/{cid}/archive-assets/{aid}")
async def chat_archive_asset(cid: str, aid: str):
    try:
        asset = await asyncio.to_thread(chat_archive.load_asset, cid, aid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    suffix = Path(asset["name"]).suffix.lower()
    media_type = {
        ".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".webp": "image/webp",
    }.get(suffix)
    filename = quote(asset["name"], safe="")
    disposition = "inline" if media_type else "attachment"
    return Response(asset["data"], media_type=media_type or "application/octet-stream", headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{filename}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


def _chat_state(cid: str) -> dict:
    c = db.row("SELECT * FROM chats WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404)
    msgs = chatmod.active_messages(cid)
    c["meta"] = db.jloads(c.get("meta"), {})
    branch = c["meta"].get("branch")
    if branch:
        origin = db.row("SELECT title FROM chats WHERE id=?", (branch["chat_id"],))
        branch["origin_exists"] = origin is not None
        if origin and origin["title"]:
            branch["title"] = origin["title"]
    n_changes = db.row("SELECT COUNT(DISTINCT path) AS n FROM file_changes WHERE chat_id=? AND undone IS NULL", (cid,))
    return {"chat": c, "messages": msgs, "running": cid in chatmod.RUNS, "changes": (n_changes or {}).get("n", 0),
            "recovered": turn_journal.entries(cid)}


@app.put("/api/chats/{cid}")
async def update_chat(cid: str, body: dict = Body(...)):
    if "project_id" in body and chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso prima di spostare la chat.")
    for k in ("title", "project_id"):
        if k in body:
            db.execute(f"UPDATE chats SET {k}=? WHERE id=?", (body[k] or None if k == "project_id" else body[k], cid))
    if "title" in body and cid in turns.JOBS:
        turns.activity_changed()
    if "pinned" in body or "use_memory" in body:
        c = db.row("SELECT meta FROM chats WHERE id=?", (cid,))
        meta = db.jloads((c or {}).get("meta"), {})
        if "pinned" in body:
            meta["pinned"] = bool(body["pinned"])
        if "use_memory" in body:
            enabled = bool(body["use_memory"])
            options = meta.setdefault("options", {})
            options["use_memory"] = enabled
            if "tools" in options:
                options["tools"] = [group for group in options["tools"] if group != "memory"]
                if enabled:
                    options["tools"].append("memory")
        db.execute("UPDATE chats SET meta=? WHERE id=?", (json.dumps(meta), cid))
    return db.row("SELECT * FROM chats WHERE id=?", (cid,))


@app.delete("/api/chats/{cid}")
async def delete_chat(cid: str):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso prima di eliminare la chat.")
    gone = db.row("SELECT * FROM chats WHERE id=?", (cid,))
    if gone and gone["project_id"] and tools.chat_worktree(cid):
        project = db.row("SELECT * FROM projects WHERE id=?", (gone["project_id"],))
        await asyncio.to_thread(worktrees.cleanup_deleted_chat, cid, project)
    c = db.conn()
    with c:
        c.execute("DELETE FROM messages WHERE chat_id=?", (cid,))
        c.execute("DELETE FROM file_changes WHERE chat_id=?", (cid,))
        c.execute("DELETE FROM chats WHERE id=?", (cid,))
    return {"ok": True}


@app.delete("/api/chats/{cid}/messages/{mid}")
async def truncate_chat(cid: str, mid: str):
    """Archivia la versione attuale e rimuove il messaggio indicato e quelli successivi."""
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso prima di modificare la chat.")
    versions.truncate(cid, mid)
    return {"ok": True}


@app.get("/api/chats/{cid}/versions")
async def chat_versions(cid: str):
    try:
        return versions.listing(cid)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@app.post("/api/chats/{cid}/versions/{vid}/restore")
async def restore_chat_version(cid: str, vid: str):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso prima di cambiare versione.")
    try:
        versions.restore(cid, vid)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


@app.post("/api/chats/{cid}/branch", status_code=201)
async def branch_chat(cid: str, body: branches.BranchRequest):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso prima di creare il ramo.")
    chatmod.BRANCHING.add(cid)
    task = asyncio.create_task(asyncio.to_thread(branches.create, cid, body, tools.DATA_DIR / "workspace"))

    def finished(future):
        chatmod.BRANCHING.discard(cid)
        if not future.cancelled():
            future.exception()

    task.add_done_callback(finished)
    try:
        return await asyncio.shield(task)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except OSError as e:
        raise HTTPException(400, f"Impossibile copiare la cartella di lavoro: {e}") from e


def _chat_workspace(cid: str) -> tools.Ctx:
    c = db.row("SELECT * FROM chats WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Chat non trovata")
    project = db.row("SELECT * FROM projects WHERE id=?", (c["project_id"],)) if c["project_id"] else None
    return tools.Ctx(cid, project)


def _chat_root(cid: str) -> Path:
    return _chat_workspace(cid).root


@app.get("/api/chats/{cid}/workspace")
async def chat_workspace(cid: str, assistant: bool = False):
    ctx = _chat_workspace(cid)
    accept = ctx.visible if assistant and ctx.folder_policy else None
    return {"root": str(ctx.root), "files": await asyncio.to_thread(workspace.listing, ctx.root, accept=accept)}


@app.get("/api/chats/{cid}/terminal")
async def chat_terminal_state(cid: str):
    return terminal.session(cid, _chat_root(cid)).state()


@app.get("/api/chats/{cid}/terminal/events")
async def chat_terminal_events(cid: str, after: int = 0):
    current = terminal.session(cid, _chat_root(cid))

    async def gen():
        async for event in current.events(after):
            yield {"data": json.dumps(event, ensure_ascii=False)}
    return EventSourceResponse(gen(), ping=15)


@app.post("/api/chats/{cid}/terminal/run", status_code=202)
async def chat_terminal_run(cid: str, body: dict = Body(...)):
    current = terminal.session(cid, _chat_root(cid))
    try:
        current.start(str(body.get("command") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    except OSError as e:
        raise HTTPException(400, f"Impossibile avviare PowerShell: {e}") from e
    return current.state()


@app.post("/api/chats/{cid}/terminal/stop")
async def chat_terminal_stop(cid: str):
    current = terminal.SESSIONS.get(cid)
    return {"stopped": bool(current and await asyncio.to_thread(current.stop))}


@app.post("/api/chats/{cid}/terminal/clear")
async def chat_terminal_clear(cid: str):
    current = terminal.SESSIONS.get(cid)
    if current:
        current.clear()
    return {"ok": True}


@app.get("/api/open-apps")
async def open_apps():
    return await asyncio.to_thread(open_with.available)


@app.post("/api/chats/{cid}/workspace/open")
async def chat_workspace_open(cid: str, body: dict = Body(...)):
    try:
        await asyncio.to_thread(open_with.open_folder, str(body.get("app") or ""), _chat_root(cid))
    except (OSError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


async def _git_call(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except git_panel.GitError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(400, f"Operazione Git non riuscita: {e}") from e


@app.get("/api/chats/{cid}/git")
async def chat_git_status(cid: str):
    return JSONResponse(await _git_call(git_panel.status, _chat_root(cid)), headers={"Cache-Control": "no-store"})


@app.get("/api/chats/{cid}/git/diff")
async def chat_git_diff(cid: str, path: str):
    return await _git_call(git_panel.diff, _chat_root(cid), path)


@app.get("/api/chats/{cid}/git/review")
async def chat_git_review(cid: str):
    return await _git_call(git_panel.review_diff, _chat_root(cid))


@app.get("/api/chats/{cid}/review")
async def chat_review_state(cid: str):
    return auto_review.get(cid)


@app.post("/api/chats/{cid}/review")
async def chat_review_run(cid: str, body: dict = Body(default={})):
    return await auto_review.run_now(cid, _chat_root(cid), str(body.get("scope") or "changes"))


@app.post("/api/chats/{cid}/review/publish")
async def chat_review_publish(cid: str):
    review = auto_review.get(cid)
    if review.get("status") != "done":
        raise HTTPException(400, "Fai prima una revisione.")
    return await _git_call(git_panel.publish_review, _chat_root(cid), review.get("summary") or "", review.get("findings") or [])


@app.put("/api/chats/{cid}/review")
async def chat_review_settings(cid: str, body: dict = Body(...)):
    return auto_review.set_auto(cid, bool(body.get("auto")))


class GitHubReviewRequest(BaseModel):
    url: str = Field(min_length=1, max_length=400)


class GitHubReviewPublication(BaseModel):
    draft_id: str = Field(pattern=r"^[a-f0-9]{16}$")
    indices: list[StrictInt] = Field(min_length=1, max_length=30)


@app.get("/api/chats/{cid}/git/github-review")
async def chat_github_review_state(cid: str):
    _chat_root(cid)
    return JSONResponse(github_review.get(cid), headers={"Cache-Control": "no-store"})


@app.post("/api/chats/{cid}/git/github-review")
async def chat_github_review_run(cid: str, body: GitHubReviewRequest):
    root = _chat_root(cid)
    try:
        return await github_review.review(cid, root, body.url)
    except git_panel.GitError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/chats/{cid}/git/github-review/publish")
async def chat_github_review_publish(cid: str, body: GitHubReviewPublication):
    root = _chat_root(cid)
    try:
        return await github_review.publish(cid, root, body.draft_id, body.indices)
    except git_panel.GitError as e:
        raise HTTPException(400, str(e)) from e


def _remote_loopback(request: Request) -> None:
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Le attività remote sono disponibili via tunnel SSH.")


def _remote_chat(cid: str, request: Request) -> None:
    _remote_loopback(request)
    if db.row("SELECT 1 FROM chats WHERE id=?", (cid,)) is None:
        raise HTTPException(404, "Chat non trovata.")


def _remote_invoke(fn, *args):
    try:
        return fn(*args)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except (ValueError, OSError, chatmod.BusyChat) as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/remote-worker")
async def remote_worker_info(request: Request):
    _remote_loopback(request)
    return remote_jobs.describe()


@app.get("/api/remote-worker/catalog")
async def remote_worker_catalog(request: Request):
    _remote_loopback(request)
    local, strata_models, extensa_models = await asyncio.gather(
        local_models(), local_strata_models(), local_extensa_models(), return_exceptions=True)
    return remote_jobs.catalog(local if isinstance(local, list) else [], strata_models if isinstance(strata_models, list) else [],
                               extensa_models if isinstance(extensa_models, list) else [])


@app.put("/api/remote-worker/jobs/{job_id}")
async def remote_worker_submit(job_id: str, body: remote_jobs.Work, request: Request):
    _remote_loopback(request)
    return _remote_invoke(remote_jobs.worker_submit, job_id, body)


@app.get("/api/remote-worker/jobs/{job_id}")
async def remote_worker_status(job_id: str, request: Request):
    _remote_loopback(request)
    return _remote_invoke(remote_jobs.worker_status, job_id)


@app.post("/api/remote-worker/jobs/{job_id}")
async def remote_worker_action(job_id: str, body: remote_jobs.Interaction, request: Request):
    _remote_loopback(request)
    return _remote_invoke(remote_jobs.worker_action, job_id, body)


@app.get("/api/remote-worker/jobs/{job_id}/artifacts")
async def remote_worker_artifacts(job_id: str, request: Request):
    _remote_loopback(request)
    return await asyncio.to_thread(_remote_invoke, remote_artifacts.worker_list, job_id, _chat_workspace(job_id))


@app.get("/api/remote-worker/jobs/{job_id}/artifacts/{change_id}")
async def remote_worker_artifact_view(job_id: str, change_id: str, request: Request):
    _remote_loopback(request)
    return await asyncio.to_thread(_remote_invoke, remote_artifacts.worker_detail, job_id, _chat_workspace(job_id), change_id)


@app.get("/api/remote-worker/jobs/{job_id}/artifacts/{change_id}/content")
async def remote_worker_artifact_content(job_id: str, change_id: str, request: Request):
    _remote_loopback(request)
    content, _ = await asyncio.to_thread(_remote_invoke, remote_artifacts.worker_bytes, job_id,
                                          _chat_workspace(job_id), change_id)
    return Response(content, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@app.get("/api/chats/{cid}/remote-jobs")
async def chat_remote_jobs(cid: str, request: Request):
    _remote_chat(cid, request)
    return remote_jobs.local_jobs(cid)


@app.post("/api/chats/{cid}/remote-jobs/connect")
async def chat_remote_connect(cid: str, body: remote_jobs.Target, request: Request):
    _remote_chat(cid, request)
    return await asyncio.to_thread(_remote_invoke, remote_jobs.discover, body)


@app.put("/api/chats/{cid}/remote-jobs/{job_id}")
async def chat_remote_launch(cid: str, job_id: str, body: remote_jobs.Submission, request: Request):
    _remote_chat(cid, request)
    _remote_invoke(remote_jobs.local_save, cid, job_id, body)
    return await asyncio.to_thread(_remote_invoke, remote_jobs.remote_call, cid, job_id, "submit")


@app.get("/api/chats/{cid}/remote-jobs/{job_id}")
async def chat_remote_status(cid: str, job_id: str, request: Request):
    _remote_chat(cid, request)
    return await asyncio.to_thread(_remote_invoke, remote_jobs.remote_call, cid, job_id, "refresh")


@app.post("/api/chats/{cid}/remote-jobs/{job_id}")
async def chat_remote_action(cid: str, job_id: str, body: remote_jobs.Interaction, request: Request):
    _remote_chat(cid, request)
    mode = "submit" if body.action == "resume" and _remote_invoke(remote_jobs.needs_submission, cid, job_id) else "action"
    return await asyncio.to_thread(_remote_invoke, remote_jobs.remote_call, cid, job_id, mode, body)


@app.get("/api/chats/{cid}/remote-jobs/{job_id}/artifacts")
async def chat_remote_artifacts(cid: str, job_id: str, request: Request):
    _remote_chat(cid, request)
    return await asyncio.to_thread(_remote_invoke, remote_artifacts.list_files, cid, job_id)


@app.get("/api/chats/{cid}/remote-jobs/{job_id}/artifacts/{change_id}")
async def chat_remote_artifact_view(cid: str, job_id: str, change_id: str, request: Request):
    _remote_chat(cid, request)
    return await asyncio.to_thread(_remote_invoke, remote_artifacts.detail, cid, job_id, change_id)


@app.get("/api/chats/{cid}/remote-jobs/{job_id}/artifacts/{change_id}/download")
async def chat_remote_artifact_download(cid: str, job_id: str, change_id: str, request: Request):
    _remote_chat(cid, request)
    path, content, _ = await asyncio.to_thread(_remote_invoke, remote_artifacts.download, cid, job_id, change_id)
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(path.name, safe='')}",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.post("/api/chats/{cid}/remote-jobs/{job_id}/artifacts/{change_id}/import")
async def chat_remote_artifact_import(cid: str, job_id: str, change_id: str, request: Request):
    _remote_chat(cid, request)
    return await asyncio.to_thread(_remote_invoke, remote_artifacts.import_file, cid, job_id, change_id, _chat_workspace(cid))


@app.post("/api/chats/{cid}/git/init")
async def chat_git_init(cid: str):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine del turno in corso.")
    return await _git_call(git_panel.init, _chat_root(cid))


@app.post("/api/chats/{cid}/git/commit")
async def chat_git_commit(cid: str, body: dict = Body(...)):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine del turno in corso prima di registrare le modifiche.")
    paths = body.get("paths")
    if paths is not None and (not isinstance(paths, list) or not all(isinstance(p, str) for p in paths)):
        raise HTTPException(400, "Elenco dei file non valido.")
    return await _git_call(git_panel.commit, _chat_root(cid), str(body.get("message") or ""), paths or None)


@app.post("/api/chats/{cid}/git/discard")
async def chat_git_discard(cid: str, body: dict = Body(...)):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine del turno in corso prima di annullare le modifiche.")
    path = body.get("path")
    if not isinstance(path, str) or not path.strip():
        raise HTTPException(400, "Indica il file.")
    return await _git_call(git_panel.discard, _chat_root(cid), path)


@app.post("/api/chats/{cid}/git/push")
async def chat_git_push(cid: str, body: dict = Body(default={})):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine del turno in corso.")
    remote = body.get("remote") or ""
    if not isinstance(remote, str):
        raise HTTPException(400, "Remoto non valido.")
    return await _git_call(git_panel.push, _chat_root(cid), remote)


@app.post("/api/chats/{cid}/git/pull")
async def chat_git_pull(cid: str):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine del turno in corso.")
    return await _git_call(git_panel.pull, _chat_root(cid))


@app.post("/api/chats/{cid}/git/fetch")
async def chat_git_fetch(cid: str):
    return await _git_call(git_panel.fetch, _chat_root(cid))


@app.get("/api/chats/{cid}/git/pull-request")
async def chat_git_pull_request(cid: str):
    return await _git_call(git_panel.pull_request_url, _chat_root(cid))


@app.post("/api/chats/{cid}/git/pull-request", status_code=201)
async def chat_git_create_pull_request(cid: str, body: dict = Body(default={})):
    return await _git_call(git_panel.create_pull_request, _chat_root(cid), str(body.get("title") or ""),
                           str(body.get("body") or ""), bool(body.get("draft")))


def _chat_and_project(cid: str) -> tuple[dict, dict | None]:
    c = db.row("SELECT * FROM chats WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Chat non trovata")
    return c, db.row("SELECT * FROM projects WHERE id=?", (c["project_id"],)) if c["project_id"] else None


async def _worktree_call(cid: str, fn, *args, **kwargs):
    if fn is not worktrees.info and chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine del turno in corso.")
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except git_panel.GitError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(400, f"Operazione sul worktree non riuscita: {e}") from e


@app.get("/api/chats/{cid}/worktree")
async def chat_worktree(cid: str):
    _, project = _chat_and_project(cid)
    return await _worktree_call(cid, worktrees.info, cid, project)


@app.post("/api/chats/{cid}/worktree")
async def chat_worktree_create(cid: str):
    chat, project = _chat_and_project(cid)
    return await _worktree_call(cid, worktrees.create, cid, project, chat.get("title") or "")


@app.post("/api/chats/{cid}/worktree/merge")
async def chat_worktree_merge(cid: str):
    _, project = _chat_and_project(cid)
    return await _worktree_call(cid, worktrees.merge, cid, project)


@app.delete("/api/chats/{cid}/worktree")
async def chat_worktree_remove(cid: str, force: bool = False, delete_branch: bool = False):
    _, project = _chat_and_project(cid)
    return await _worktree_call(cid, worktrees.remove, cid, project, force=force, delete_branch=delete_branch)


@app.get("/api/chats/{cid}/workspace/file")
async def chat_workspace_file(cid: str, path: str, page: int | None = None, sha256: str | None = None):
    ctx = _chat_workspace(cid)
    try:
        return await asyncio.to_thread(workspace.read_preview, ctx.root, path, page=page,
                                       expected_sha256=sha256, policy=ctx.folder_policy if sha256 else None)
    except FileNotFoundError:
        raise HTTPException(404, "File non trovato")
    except rag.PdfPageError as e:
        raise HTTPException(400, str(e)) from e
    except rag.PdfVersionError as e:
        raise HTTPException(409, str(e)) from e


def _workspace_target(cid: str, path: str) -> Path:
    ctx = _chat_workspace(cid)
    try:
        target = ctx.safe(path)
    except (OSError, RuntimeError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    if not target.is_file():
        raise HTTPException(404, "File non trovato")
    return target


RAW_TYPES = {".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
             ".csv": "text/plain; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".gif": "image/gif", ".webp": "image/webp"}


@app.get("/api/chats/{cid}/workspace/raw")
async def chat_workspace_raw(cid: str, path: str):
    """File grezzo per il visore accanto alla chat (PDF nel visore del browser, testi, immagini)."""
    target = _workspace_target(cid, path)
    media = RAW_TYPES.get(target.suffix.lower())
    if not media:
        raise HTTPException(400, "Formato non visualizzabile direttamente.")
    return FileResponse(target, media_type=media, content_disposition_type="inline", filename=target.name,
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@app.get("/api/chats/{cid}/workspace/office-preview")
async def chat_workspace_office_preview(cid: str, path: str):
    target = _workspace_target(cid, path)
    if target.suffix.lower() not in office.PREVIEW_EXT:
        raise HTTPException(400, "Anteprima disponibile per Word, Excel, PowerPoint ed email.")
    try:
        html_text = await asyncio.to_thread(office.preview_html, target)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"Impossibile leggere il documento: {e}") from e
    stat_info = target.stat()
    return {"path": path, "html": html_text, "size": stat_info.st_size, "mtime": stat_info.st_mtime,
            "pdf": target.suffix.lower() in office.PDF_SOURCES}


OPENABLE_EXT = office.PREVIEW_EXT | {".pdf", ".csv", ".txt", ".md", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}


@app.post("/api/chats/{cid}/workspace/open-file")
async def chat_workspace_open_file(cid: str, body: dict = Body(default={})):
    target = _workspace_target(cid, str(body.get("path") or ""))
    if target.suffix.lower() not in OPENABLE_EXT:
        raise HTTPException(400, "Per sicurezza Lumen apre soltanto documenti, fogli, presentazioni, email, PDF e immagini.")
    try:
        os.startfile(str(target))  # noqa: S606
    except OSError as e:
        raise HTTPException(400, f"Nessuna app predefinita per questo file: {e}") from e
    return {"ok": True}


@app.post("/api/chats/{cid}/workspace/export-pdf")
async def chat_workspace_export_pdf(cid: str, body: dict = Body(default={})):
    path = str(body.get("path") or "")
    source = _workspace_target(cid, path)
    ctx = _chat_workspace(cid)
    try:
        target = ctx.safe(Path(path).with_suffix(".pdf").as_posix(), "write")
        await asyncio.to_thread(office.export_pdf, source, target)
    except office.OfficeError as e:
        raise HTTPException(400, str(e)) from e
    except (OSError, RuntimeError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    return {"path": target.relative_to(ctx.root.resolve()).as_posix()}


@app.get("/api/library")
async def library_items(kind: str | None = None, q: str = "", project_id: str | None = None):
    if kind and kind not in library.KINDS:
        raise HTTPException(400, "Tipo di documento sconosciuto.")
    return await asyncio.to_thread(library.items, kind=kind, query=q, project_id=project_id)


@app.get("/api/office/status")
async def office_status():
    return await asyncio.to_thread(office.office_available)


OFFICE_DIR = DATA_DIR / "office"


@app.post("/api/office/logo")
async def office_logo_upload(file: UploadFile = File(...)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in office.LOGO_EXT:
        raise HTTPException(400, "Il logo deve essere un'immagine PNG o JPG.")
    data = await file.read()
    if not data or len(data) > 4 * 1024 * 1024:
        raise HTTPException(400, "Il logo deve pesare meno di 4 MB.")

    def store() -> str:
        from PIL import Image, UnidentifiedImageError
        try:
            with Image.open(io.BytesIO(data)) as image:
                image.verify()
        except (UnidentifiedImageError, OSError) as e:
            raise HTTPException(400, "Il file non è un'immagine valida.") from e
        OFFICE_DIR.mkdir(parents=True, exist_ok=True)
        for old in OFFICE_DIR.glob("logo.*"):
            old.unlink(missing_ok=True)
        target = OFFICE_DIR / f"logo{suffix}"
        target.write_bytes(data)
        return str(target)

    path = await asyncio.to_thread(store)
    return save_settings({"office": {"logo": path}})["office"]


@app.get("/api/office/logo")
async def office_logo():
    brand = office.brand_from(load_settings().get("office"))
    if not brand or not brand.logo:
        raise HTTPException(404, "Nessun logo")
    return FileResponse(brand.logo, headers={"Cache-Control": "no-store"})


@app.delete("/api/office/logo")
async def office_logo_delete():
    for old in OFFICE_DIR.glob("logo.*"):
        old.unlink(missing_ok=True)
    return save_settings({"office": {"logo": ""}})["office"]


@app.post("/api/chats/{cid}/workspace/reveal")
async def chat_workspace_reveal(cid: str, body: dict = Body(default={})):
    root = _chat_root(cid)
    try:
        target = workspace.resolve_path(root, body.get("path", ""))
    except (OSError, RuntimeError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    if target.is_file():
        subprocess.Popen(["explorer", "/select,", str(target)])
    else:
        os.startfile(str(target))  # noqa: S606
    return {"ok": True}


@app.get("/api/chats/{cid}/changes")
async def chat_changes(cid: str):
    return await asyncio.to_thread(workspace.changes, cid, _chat_root(cid).resolve())


@app.post("/api/chats/{cid}/changes/{change_id}/undo")
async def undo_chat_change(cid: str, change_id: str):
    root = _chat_root(cid).resolve()
    if (chatmod.busy(cid) or root in chatmod.RESTORING.values()
            or any(run.workspace == root for run in chatmod.RUNS.values())):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso nella cartella di lavoro.")
    chatmod.RESTORING[cid] = root
    task = asyncio.create_task(asyncio.to_thread(workspace.undo, cid, root, change_id))

    def finished(future):
        chatmod.RESTORING.pop(cid, None)
        if not future.cancelled():
            future.exception()

    task.add_done_callback(finished)
    try:
        return {"path": await asyncio.shield(task)}
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except workspace.UndoConflict as e:
        raise HTTPException(409, str(e)) from e
    except OSError as e:
        raise HTTPException(400, f"Impossibile ripristinare il file: {e}") from e


@app.post("/api/chats/{cid}/upload")
async def chat_upload(cid: str, file: UploadFile = File(...)):
    ctx = _chat_workspace(cid)
    if ctx.folder_policy and not ctx.visible(workspace.ATTACH_DIR):
        raise HTTPException(403, "Per usare gli allegati, consenti la lettura della sottocartella allegati.")
    data = await file.read()
    try:
        path = await asyncio.to_thread(workspace.save_upload, ctx.root, file.filename or "file", data)
    except (OSError, RuntimeError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    return {"path": path, "name": Path(path).name, "size": len(data)}


def _submit_turn(cid: str, payload: turns.TurnRequest, *, allow_queue: bool) -> tuple[turns.Job, bool]:
    try:
        return turns.submit(cid, payload, allow_queue=allow_queue)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except chatmod.BusyChat as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _turn_stream(cid: str, started: turns.Job | None = None) -> EventSourceResponse:
    async def gen():
        job = started or turns.JOBS.get(cid)
        try:
            if job:
                async for ev in job.listen(lambda: _chat_state(cid), snapshot=started is None):
                    yield {"data": json.dumps(ev, ensure_ascii=False, default=str)}
                return
            state = _chat_state(cid)
            snapshot = {"type": "snapshot", **state, "live": None, "queued": 0, "queue_items": [],
                        "error": state["chat"]["meta"].get("turn_error", ""),
                        "revision_failed": state["chat"]["meta"].get("turn_revision_failed", "")}
            yield {"data": json.dumps(snapshot, ensure_ascii=False, default=str)}
        except HTTPException as e:
            yield {"data": json.dumps({"type": "error", "text": e.detail}, ensure_ascii=False)}
        yield {"data": '{"type":"end"}'}
    return EventSourceResponse(gen(), ping=15)


@app.post("/api/chats/{cid}/send")
async def send(cid: str, body: dict = Body(...)):
    payload = turns.TurnRequest(
        content=body.get("content") or "", images=body.get("images") or [],
        options=body.get("options") or {}, attachments=body.get("attachments") or [],
    )
    job, _ = _submit_turn(cid, payload, allow_queue=False)
    return _turn_stream(cid, job)


@app.post("/api/chats/{cid}/turn", status_code=202)
async def submit_turn(cid: str, body: turns.TurnRequest):
    _, queued = _submit_turn(cid, body, allow_queue=True)
    return {"queued": queued}


@app.get("/api/chats/{cid}/queue/{request_id}")
async def read_queued_turn(cid: str, request_id: str):
    try:
        return JSONResponse(turns.read_queued(cid, request_id), headers={"Cache-Control": "no-store"})
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@app.put("/api/chats/{cid}/queue/{request_id}")
async def edit_queued_turn(cid: str, request_id: str, body: turns.QueueEdit):
    try:
        turns.edit_queued(cid, request_id, body)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except chatmod.BusyChat as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.delete("/api/chats/{cid}/queue/{request_id}")
async def discard_queued_turn(cid: str, request_id: str):
    try:
        turns.discard_queued(cid, request_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


@app.post("/api/chats/{cid}/recovered/{request_id}/resume", status_code=202)
async def resume_turn(cid: str, request_id: str, body: turns.ResumeRequest):
    try:
        turns.resume(cid, request_id, body)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except chatmod.BusyChat as e:
        raise HTTPException(409, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"queued": False}


@app.delete("/api/chats/{cid}/recovered/{request_id}")
async def discard_recovered_turn(cid: str, request_id: str):
    try:
        turn_journal.discard(cid, request_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


@app.get("/api/chats/{cid}/events")
async def turn_events(cid: str):
    if not db.row("SELECT id FROM chats WHERE id=?", (cid,)):
        raise HTTPException(404, "Chat non trovata")
    return _turn_stream(cid)


@app.get("/api/chat-activity/events")
async def chat_activity_events():
    async def stream():
        async with aclosing(turns.listen_activity()) as updates:
            async for activity in updates:
                yield {"data": json.dumps(activity, ensure_ascii=False)}

    return EventSourceResponse(stream(), ping=15)


@app.post("/api/chats/{cid}/stop")
async def stop(cid: str):
    chatmod.stop(cid)
    return {"ok": True}


@app.post("/api/chats/{cid}/approve")
async def approve(cid: str, body: dict = Body(...)):
    return {"ok": chatmod.resolve_approval(cid, body["id"], body["decision"])}


@app.post("/api/chats/{cid}/input")
async def chat_input(cid: str, body: clarifications.Reply):
    try:
        return {"ok": chatmod.reply_to_input(cid, body)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/chats/{cid}/compact")
async def compact(cid: str, body: dict = Body(default={})):
    if chatmod.busy(cid):
        raise HTTPException(409, "La chat è già impegnata in un altro turno o in una compattazione.")
    chatmod.COMPACTING.add(cid)
    try:
        c = db.row("SELECT model FROM chats WHERE id=?", (cid,))
        if c is None:
            raise HTTPException(404, "Chat non trovata")
        model = body.get("model") or c["model"] or "local"
        if not isinstance(model, str):
            raise HTTPException(400, "Scegli un modello locale o API per la compattazione.")
        if model.startswith("api:"):
            summary = await chatmod.compact(cid, api_model=api_endpoints.selected(model))
        elif selection := engines.local_selection(model):
            summary = await chatmod.compact(cid, local_model=selection)
        elif model == "local":
            async with manager.lease():
                summary = await chatmod.compact(cid)
        else:
            raise HTTPException(400, "Scegli un modello locale o API per la compattazione.")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))
    finally:
        chatmod.COMPACTING.discard(cid)
    return {"summary": summary}


@app.delete("/api/chats/{cid}/compact")
async def expand_chat_context(cid: str):
    if chatmod.busy(cid):
        raise HTTPException(409, "Attendi la fine dell’operazione in corso prima di ripristinare il contesto.")
    try:
        chatmod.expand_context(cid)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


# ---------------------------------------------------------------- memoria
def _memory_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/memory/files")
async def memory_list():
    await asyncio.to_thread(memory_files.sync)
    return {"files": await asyncio.to_thread(memory_files.list_files),
            "folders": await asyncio.to_thread(memory_files.folders),
            "root": str(memory_files.ROOT)}


@app.get("/api/memory/file")
async def memory_get(path: str = Query(max_length=300)):
    item = await asyncio.to_thread(_memory_call, memory_files.read, path)
    return JSONResponse({k: item[k] for k in ("path", "name", "description", "body", "mtime", "size", "category", "folder")},
                        headers={"Cache-Control": "no-store"})


class MemoryFileIn(BaseModel):
    path: str = Field(min_length=1, max_length=300)
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=500)
    body: str = Field(default="", max_length=memory_files.FILE_LIMIT)
    create: bool = False


@app.put("/api/memory/file")
async def memory_put(body: MemoryFileIn):
    return await asyncio.to_thread(_memory_call, memory_files.save, body.path, name=body.name or "",
                                   description=body.description, body=body.body, create=body.create)


@app.delete("/api/memory/file")
async def memory_delete(path: str = Query(max_length=300)):
    return await asyncio.to_thread(_memory_call, memory_files.apply, {"op": "delete", "path": path})


@app.get("/api/memory/history")
async def memory_history(path: str = Query(max_length=300), version: str = ""):
    if version:
        text = await asyncio.to_thread(_memory_call, memory_files.version, path, version)
        meta, body = memory_files.parse(text)
        return {"text": text, "name": meta.get("name", ""), "description": meta.get("description", ""), "body": body}
    return await asyncio.to_thread(_memory_call, memory_files.history, path)


@app.post("/api/memory/restore")
async def memory_restore(body: dict = Body(...)):
    return await asyncio.to_thread(_memory_call, memory_files.restore, str(body.get("path") or ""), str(body.get("version") or ""))


@app.get("/api/memory/private")
async def memory_private_get():
    """File privato: lo mostra solo la pagina Memoria (interfaccia locale), mai ai modelli cloud."""
    return await asyncio.to_thread(_memory_call, memory_private.read)


@app.put("/api/memory/private")
async def memory_private_put(body: dict = Body(...)):
    text = str(body.get("body") or "")
    if len(text) > memory_files.FILE_LIMIT:
        raise HTTPException(400, "Testo troppo lungo.")
    return await asyncio.to_thread(_memory_call, memory_private.save, text)


@app.get("/api/memory/private/history")
async def memory_private_history(version: str = ""):
    if version:
        return await asyncio.to_thread(_memory_call, memory_private.version, version)
    return await asyncio.to_thread(_memory_call, memory_private.history)


@app.post("/api/memory/private/restore")
async def memory_private_restore(body: dict = Body(...)):
    return await asyncio.to_thread(_memory_call, memory_private.restore, str(body.get("version") or ""))


@app.post("/api/memory/import")
async def memory_import(file: UploadFile = File(...)):
    data = await file.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise HTTPException(413, "Lo zip è troppo grande (massimo 64 MB).")
    return await asyncio.to_thread(_memory_call, memory_files.import_zip, data)


@app.post("/api/memory/open-folder")
async def memory_open_folder():
    memory_files.ROOT.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(_memory_call, open_with.open_folder, "explorer", memory_files.ROOT)
    return {"ok": True}


@app.put("/api/memory/folders/{folder}")
async def memory_link_folder(folder: str, body: dict = Body(...)):
    """Collega la cartella projects/<folder> a un progetto Lumen (che da allora usa quella memoria)."""
    await asyncio.to_thread(_memory_call, memory_files.link_project, str(body.get("project_id") or ""), folder)
    return {"folders": await asyncio.to_thread(memory_files.folders)}


@app.get("/api/memory/search")
async def memory_search(q: str = Query(max_length=4000)):
    await asyncio.to_thread(memory_files.sync)
    hits = await asyncio.to_thread(memory_files.search, q, None, limit=30)
    paths = list(dict.fromkeys(h["path"] for h in hits))
    return [{"path": p, "semantic": any(h.get("semantic") for h in hits if h["path"] == p)} for p in paths]


@app.get("/api/chats/{cid}/memory-sources")
async def chat_memory_sources(cid: str):
    try:
        details = await asyncio.to_thread(memory.chat_sources, cid)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return JSONResponse(details, headers={"Cache-Control": "no-store"})


class MemoryJobIn(BaseModel):
    text: str = Field(min_length=1, max_length=memory_jobs.INPUT_LIMIT)
    model: str = Field(min_length=1, max_length=300)
    folder: str = Field(default="", max_length=120)


@app.get("/api/memory/jobs")
async def memory_jobs_list():
    return memory_jobs.recent()


@app.post("/api/memory/jobs")
async def memory_jobs_start(body: MemoryJobIn):
    return _memory_call(memory_jobs.start, body.text, body.model, body.folder)


@app.get("/api/memory/jobs/{jid}")
async def memory_jobs_get(jid: str):
    return await asyncio.to_thread(_memory_call, memory_jobs.get, jid)


@app.post("/api/memory/jobs/{jid}/apply")
async def memory_jobs_apply(jid: str, body: dict = Body(...)):
    accepted = [i for i in body.get("accepted") or [] if type(i) is int]
    return await asyncio.to_thread(_memory_call, memory_jobs.apply, jid, accepted)


@app.delete("/api/memory/jobs/{jid}")
async def memory_jobs_discard(jid: str):
    await memory_jobs.discard(jid)
    return {"ok": True}


# ---------------------------------------------------------------- knowledge (RAG)
@app.get("/api/documents")
async def documents(project_id: str | None = None):
    if project_id:
        return db.rows("SELECT * FROM documents WHERE project_id=? ORDER BY created DESC", (project_id,))
    return db.rows("SELECT d.*, p.name AS project_name FROM documents d LEFT JOIN projects p ON p.id=d.project_id "
                   "ORDER BY d.created DESC")


@app.post("/api/documents")
async def upload_document(file: UploadFile = File(...), project_id: str | None = Form(None)):
    if project_id and not db.row("SELECT 1 FROM projects WHERE id=?", (project_id,)):
        raise HTTPException(404, "Progetto non trovato.")
    name = PureWindowsPath(file.filename or "documento").name or "documento"
    task = asyncio.create_task(asyncio.to_thread(rag.ingest_upload, file.file, name, project_id or None))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Impossibile leggere il file: {e}") from e
    finally:
        await file.close()


@app.post("/api/documents/{did}/reindex")
async def reindex_document(did: str):
    try:
        return await asyncio.to_thread(rag.reindex, did)
    except (FileNotFoundError, PermissionError) as e:
        raise HTTPException(404, "File originale non disponibile.") from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Indicizzazione non riuscita: {e}") from e


@app.get("/api/documents/{did}/original")
async def document_original(did: str, chat_id: str | None = None):
    doc = db.row("SELECT * FROM documents WHERE id=?", (did,))
    if not doc:
        raise HTTPException(404, "Documento non trovato.")
    if chat_id:
        scope = db.row("SELECT project_id FROM chats WHERE id=?", (chat_id,))
        if not scope or doc["project_id"] and doc["project_id"] != scope["project_id"]:
            raise HTTPException(404, "Documento non disponibile in questa chat.")
    try:
        path = await asyncio.to_thread(rag.original, doc)
    except (FileNotFoundError, PermissionError) as e:
        raise HTTPException(404, "File originale non disponibile.") from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    pdf = path.suffix.lower() == ".pdf"
    media_type = doc["media_type"] or ("application/pdf" if pdf else None)
    return FileResponse(path, filename=doc["name"], media_type=media_type or "application/octet-stream",
                        content_disposition_type="inline" if media_type else "attachment",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.delete("/api/documents/{did}")
async def delete_document(did: str):
    rag.delete(did)
    return {"ok": True}


@app.get("/api/documents/search")
async def search_documents(q: str, project_id: str | None = None, mode: Literal["hybrid", "lexical"] = "hybrid",
                           media: semantic_index.MediaFilter = "all", report: bool = False):
    result = await asyncio.to_thread(rag.search_report, q, project_id, k=8, all_projects=not project_id,
                                     lexical_only=mode == "lexical", media=media)
    return result if report else result["hits"]


@app.post("/api/documents/search/image")
async def search_documents_image(file: UploadFile = File(...), project_id: str | None = None,
                                 media: semantic_index.MediaFilter = "all"):
    try:
        data = await file.read(embeddings.MAX_IMAGE_BYTES + 1)
        item = await asyncio.to_thread(embeddings.image_input, data)
        return await asyncio.to_thread(rag.search_report, item, project_id, k=8, all_projects=not project_id, media=media)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        await file.close()


@app.post("/api/documents/search/clip")
async def search_documents_clip(file: UploadFile = File(...), project_id: str | None = None,
                                media: semantic_index.MediaFilter = "all", track: media_clips.ReferenceTrack = "visual",
                                start_ms: int = Query(0, ge=0, lt=media_clips.MAX_DURATION_MS),
                                duration_ms: int = Query(8000, ge=1000, le=media_clips.AUDIO_WINDOW_MS)):
    try:
        if file.size is not None and file.size > media_clips.MAX_REFERENCE_BYTES:
            raise HTTPException(413, "Il file di riferimento supera 64 MiB.")
        item, interval = await asyncio.to_thread(media_clips.reference_part, file.file, file.filename or "",
                                                 start_ms, duration_ms, track)
        result = await asyncio.to_thread(rag.search_report, item, project_id, k=8, all_projects=not project_id, media=media)
        return {**result, "query_clip": interval}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        await file.close()


@app.get("/api/documents/semantic")
async def document_search_status():
    return await asyncio.to_thread(semantic_index.status)


# ---------------------------------------------------------------- skill
@app.get("/api/skills")
async def list_skills(project_id: str | None = None):
    project = db.row("SELECT * FROM projects WHERE id=?", (project_id,)) if project_id else None
    if project_id and not project:
        raise HTTPException(404, "Progetto non trovato.")
    return {"skills": skills.list_skills(project=project), "importable": [] if project_id else skills.importable()}


@app.get("/api/skills/{slug}")
async def get_skill(slug: str):
    s = skills.get_skill(slug)
    if not s:
        raise HTTPException(404)
    return {**s, "resources": skills.resources(slug)}


@app.get("/api/skills/{slug}/resource")
async def skill_resource(slug: str, path: str):
    try:
        if skills.get_skill(slug):
            file = skills.resource_path(slug, path)
            return await asyncio.to_thread(workspace.read_preview, file.parent, file.name)
    except (OSError, RuntimeError, ValueError):
        pass
    raise HTTPException(404, "Risorsa della skill non trovata.")


@app.post("/api/skills")
async def save_skill(body: dict = Body(...)):
    try:
        return skills.save_skill(body["name"], body.get("description", ""), body.get("body", ""), body.get("slug"))
    except FileExistsError as e:
        raise HTTPException(409, str(e)) from e
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/skills/{slug}")
async def delete_skill(slug: str):
    try:
        skills.delete_skill(slug)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.post("/api/skills/{slug}/import")
async def import_skill(slug: str, body: dict = Body(default={})):
    try:
        await asyncio.to_thread(skills.import_skill, slug, body.get("source", "claude"))
    except FileExistsError as e:
        raise HTTPException(409, str(e)) from e
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.post("/api/skills/package", status_code=201)
async def import_skill_package(file: UploadFile = File(...), slug: str = Form("")):
    task = asyncio.create_task(asyncio.to_thread(skills.import_package, file.file, file.filename or "", slug))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Il file di upload resta aperto finché il lettore ZIP ha terminato.
        await asyncio.gather(task, return_exceptions=True)
        raise
    except FileExistsError as e:
        raise HTTPException(409, str(e)) from e
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from e
    finally:
        await file.close()


@app.get("/api/skills/{slug}/package")
async def export_skill_package(slug: str):
    try:
        archive, size = await asyncio.to_thread(skills.export_package, slug)
    except FileNotFoundError as e:
        raise HTTPException(404, "Skill o risorsa non trovata.") from e
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from e

    def chunks():
        with archive:
            yield from iter(lambda: archive.read(64 * 1024), b"")

    name = quote(f"{slug}.zip", safe="")
    return StreamingResponse(chunks(), media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
        "Content-Length": str(size),
    })


@app.post("/api/skills/{slug}/toggle")
async def toggle_skill(slug: str):
    if not skills.get_skill(slug):
        raise HTTPException(404, "Skill non trovata")
    s = load_settings()
    disabled = set(s.get("skills_disabled", []))
    disabled.symmetric_difference_update({slug})
    save_settings({"skills_disabled": sorted(disabled)})
    return {"ok": True}


# ---------------------------------------------------------------- plugin
def _plugin_view(record: dict) -> dict:
    statuses = {s["name"]: s["status"] for s in mcp_manager.status()}
    servers = mcp_client.load_config()["mcpServers"]
    return {**record, "mcp_status": [
        {"name": n, "status": statuses.get(n, "disabled" if servers.get(n, {}).get("disabled") else "starting"), "present": n in servers}
        for n in record.get("mcp_servers", [])]}


@app.get("/api/plugins")
async def list_plugins():
    installed = await asyncio.to_thread(plugins.list_installed)
    found = await asyncio.to_thread(plugins.discoverable)
    return {"plugins": [_plugin_view(p) for p in installed], "discoverable": found}


async def _finish_install(fn, *args):
    try:
        record, servers = await asyncio.to_thread(fn, *args)
    except FileExistsError as e:
        raise HTTPException(409, str(e)) from e
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from e
    for name, spec in servers.items():
        try:
            await mcp_manager.configure(name, add=spec)
        except ValueError:
            pass  # nome occupato nel frattempo: il server resta descritto nel plugin
    return _plugin_view(record)


@app.post("/api/plugins/install", status_code=201)
async def install_plugin(body: dict = Body(...)):
    path = body.get("path")
    if not isinstance(path, str) or not path.strip():
        raise HTTPException(400, "Indica la cartella del plugin.")
    return await _finish_install(plugins.install_path, path.strip())


@app.post("/api/plugins/package", status_code=201)
async def install_plugin_package(file: UploadFile = File(...)):
    try:
        return await _finish_install(plugins.install_zip, file.file, file.filename or "")
    finally:
        await file.close()


@app.post("/api/plugins/{name}/toggle")
async def toggle_plugin(name: str, body: dict = Body(...)):
    if type(body.get("enabled")) is not bool:
        raise HTTPException(400, "Indica se attivare il plugin.")
    try:
        return _plugin_view(await asyncio.to_thread(plugins.set_enabled, name, body["enabled"]))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/plugins/{name}")
async def uninstall_plugin(name: str):
    try:
        servers = await asyncio.to_thread(plugins.uninstall, name)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from e
    config = mcp_client.load_config()
    removed = [n for n in servers if config["mcpServers"].pop(n, None) is not None]
    if removed:
        await mcp_manager.reload(config)
    return {"ok": True}


# ---------------------------------------------------------------- tool, MCP, permessi, provider
@app.get("/api/tools")
async def tool_catalog():
    return {"groups": tools.GROUPS, "tools": tools.catalog(), "permissions": load_settings()["permissions"]}


@app.get("/api/mcp")
async def mcp_status():
    return {"config": mcp_client.load_config(), "servers": mcp_manager.status()}


@app.get("/api/mcp/servers")
async def mcp_servers():
    statuses = {server["name"]: server["status"] for server in mcp_manager.status()}
    return [{"name": name, "status": statuses.get(name, "disabled" if isinstance(spec, dict) and spec.get("disabled") else "starting")}
            for name, spec in mcp_client.load_config()["mcpServers"].items()]


@app.post("/api/mcp/servers")
async def mcp_configure(body: dict = Body(...)):
    name = body.get("name")
    add, disabled = body.get("config"), body.get("disabled")
    if not isinstance(name, str) or not name.strip() or not (
        (isinstance(add, dict) and "disabled" not in body) or ("config" not in body and type(disabled) is bool)
    ):
        raise HTTPException(400, "Indica il nome e la configurazione del server o il suo stato di attivazione.")
    try:
        await mcp_manager.configure(name, add=add, disabled=disabled)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"servers": mcp_manager.status()}


@app.put("/api/mcp")
async def mcp_save(cfg: dict = Body(...)):
    try:
        await mcp_manager.reload(cfg)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"servers": mcp_manager.status()}


@app.get("/api/connectors")
async def connectors_list():
    statuses = {s["name"]: s for s in mcp_manager.status()}
    return await asyncio.to_thread(connectors.listing, mcp_client.load_config(), statuses)


@app.post("/api/connectors/{connector_id}")
async def connectors_add(connector_id: str, body: dict = Body(default={})):
    try:
        name, spec = await asyncio.to_thread(connectors.build_spec, connector_id, body.get("values") or {})
        existing = next((n for n, s in mcp_client.load_config()["mcpServers"].items()
                         if connectors._installed(connectors.BY_ID[connector_id], s)), None)
        await mcp_manager.configure(existing or name, add=spec)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return await connectors_list()


@app.post("/api/connectors/{connector_id}/login")
async def connectors_login(connector_id: str):
    item = next((c for c in await connectors_list() if c["id"] == connector_id), None)
    if not item or not item["installed"]:
        raise HTTPException(404, "Aggiungi prima il connettore.")
    spec = mcp_client.load_config()["mcpServers"].get(item["server"])
    try:
        await asyncio.to_thread(connectors.start_login, connector_id, spec)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@app.delete("/api/connectors/{connector_id}")
async def connectors_remove(connector_id: str):
    item = next((c for c in await connectors_list() if c["id"] == connector_id), None)
    if not item or not item["installed"]:
        raise HTTPException(404, "Connettore non configurato.")
    config = mcp_client.load_config()
    config["mcpServers"].pop(item["server"], None)
    try:
        await mcp_manager.reload(config)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return await connectors_list()


@app.post("/api/mcp/reload")
async def mcp_reload():
    await mcp_manager.reload(force=True)
    return {"servers": mcp_manager.status()}


@app.get("/api/providers")
async def providers():
    return await asyncio.to_thread(cli_providers.status)


# ---------------------------------------------------------------- endpoint compatibili con Chat Completions
@app.get("/api/endpoints")
async def endpoints():
    return api_endpoints.list_endpoints()


@app.post("/api/endpoints", status_code=201)
async def add_endpoint(config: api_endpoints.EndpointConfig):
    return api_endpoints.save(config)


@app.post("/api/endpoints/discover")
async def discover_endpoint(config: api_endpoints.EndpointConfig, details: bool = False):
    try:
        if details:
            catalog = await api_endpoints.discover_catalog(config)
            return {"models": [item.id for item in catalog],
                    "catalog": [item.model_dump(exclude_none=True) for item in catalog]}
        return {"models": await api_endpoints.discover(config)}
    except api_endpoints.EndpointError as e:
        raise HTTPException(400, str(e)) from e


@app.put("/api/endpoints/{endpoint_id}")
async def update_endpoint(endpoint_id: str, config: api_endpoints.EndpointConfig):
    try:
        return api_endpoints.save(config, endpoint_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@app.delete("/api/endpoints/{endpoint_id}")
async def delete_endpoint(endpoint_id: str):
    db.execute("DELETE FROM api_endpoints WHERE id=?", (endpoint_id,))
    return {"ok": True}


# ---------------------------------------------------------------- browser
@app.get("/api/browser")
async def browser_state():
    return await browser.state()


@app.post("/api/browser/open")
async def browser_open(body: dict = Body(...)):
    try:
        await browser.open(body["url"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))
    return await browser.state()


@app.post("/api/browser/refresh")
async def browser_refresh():
    if browser.page and not browser.page.is_closed():
        await browser.shot()
    return await browser.state()


@app.websocket("/api/shell/link")
async def shell_link_ws(ws: WebSocket):
    """Canale della shell desktop per le viste native del browser (autenticato con HMAC, vedi shell_link)."""
    await shell_link.serve(ws)


@app.get("/api/browser/settings")
async def browser_settings_get():
    return load_settings()["browser"]


@app.put("/api/browser/settings")
async def browser_settings_put(body: dict = Body(...)):
    try:
        patch = browser_policy.clean_patch(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    current = load_settings()["browser"]
    return replace_setting("browser", {**current, **patch})["browser"]


@app.get("/api/browser/stream")
async def browser_stream():
    """Vista dal vivo: frame JPEG dello screencast, navigazioni, download e blocchi."""
    queue = browser.subscribe()

    async def gen():
        try:
            yield {"data": json.dumps({"type": "state", **(await browser.state())}, ensure_ascii=False)}
            while True:
                event = await queue.get()
                yield {"data": json.dumps(event, ensure_ascii=False)}
        finally:
            browser.unsubscribe(queue)
    return EventSourceResponse(gen(), ping=15)


@app.post("/api/browser/input")
async def browser_input(body: dict = Body(...)):
    try:
        await browser.user_input(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(409, f"Il browser non ha accettato l'azione: {e}") from e
    return {"ok": True}


@app.post("/api/browser/selection")
async def browser_selection(body: dict = Body(...)):
    if not browser.page or browser.page.is_closed():
        raise HTTPException(409, "Apri prima una pagina nel browser.")
    return await browser.selection(body)


@app.post("/api/browser/downloads/{did}")
async def browser_download_decide(did: str, body: dict = Body(...)):
    try:
        return await browser.decide_download(did, "allow" if body.get("decision") == "allow" else "deny")
    except KeyError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/api/browser/history")
async def browser_history_list(q: str = "", limit: int = 100):
    return await asyncio.to_thread(browser_module.history, q, limit)


@app.delete("/api/browser/history")
async def browser_history_clear():
    await asyncio.to_thread(browser_module.clear_history)
    return {"ok": True}


@app.post("/api/browser/{action}")
async def browser_action(action: str):
    try:
        if action == "back":
            await browser.back()
        elif action == "forward":
            await browser.forward()
        elif action == "reload":
            await browser.reload()
        elif action == "close":
            await browser.close()
        else:
            raise HTTPException(404, "Azione sconosciuta")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(409, str(e)) from e
    return await browser.state()


# ---------------------------------------------------------------- shell desktop: identità e spegnimento
_server = None  # uvicorn.Server, impostato da run()


@app.get("/api/app/identity")
async def app_identity_get(nonce: str = Query("")):
    try:
        return app_identity.identity(nonce)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/app/shutdown-nonce")
async def app_shutdown_nonce():
    return {"nonce": app_identity.new_shutdown_nonce()}


@app.post("/api/app/shutdown")
async def app_shutdown(body: dict = Body(...)):
    if not app_identity.check_shutdown(str(body.get("nonce", "")), str(body.get("proof", ""))):
        raise HTTPException(403, "Richiesta di spegnimento non autorizzata.")
    if _server is None:
        raise HTTPException(409, "Spegnimento non disponibile in questa modalità.")
    AppStatus.should_exit = True
    _server.should_exit = True
    return {"ok": True}


# ---------------------------------------------------------------- UI statica
if STATIC.exists():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")


@app.get("/{path:path}")
async def spa(path: str):
    f = STATIC / path
    if path and f.is_file():
        return FileResponse(f, headers={"Cache-Control": "no-cache"} if f.suffix == ".html" else None)
    index = STATIC / "index.html"
    if index.exists():
        # index.html va sempre ricontrollato: dopo una ricompilazione punta ai nuovi file in /assets
        # (che hanno l'hash nel nome e possono restare in cache)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"detail": "UI non compilata: esegui 'npm run build' in frontend/"}, status_code=404)


mimetypes.add_type("application/javascript", ".js")


def _port(argv: list[str]) -> int:
    """--port N o LUMEN_PORT hanno la precedenza su app_port (la shell sceglie una porta libera)."""
    if "--port" in argv:
        i = argv.index("--port")
        if i + 1 < len(argv):
            return int(argv[i + 1])
    if os.environ.get("LUMEN_PORT"):
        return int(os.environ["LUMEN_PORT"])
    return int(load_settings().get("app_port", 8890))


def run() -> None:
    """Server nel thread secondario, icona nella tray nel principale (su Windows). Con --no-tray solo il server."""
    import atexit
    import sys

    import uvicorn
    global _server
    port = _port(sys.argv)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           timeout_graceful_shutdown=5))
    _server = server
    app_identity.write_run_file(port)
    atexit.register(app_identity.remove_run_file)
    if "--no-tray" in sys.argv or sys.platform != "win32":
        server.run()
        return
    th = threading.Thread(target=server.run, daemon=True)
    th.start()

    def stop() -> None:
        # La tray non invia un segnale di sistema, quindi avvisa direttamente gli stream SSE.
        AppStatus.should_exit = True
        server.should_exit = True
        th.join(timeout=30)

    try:
        from .tray import Tray
        Tray(port, stop).run()
    except Exception as e:  # senza tray il server resta comunque attivo
        print(f"[lumen] tray non disponibile: {e}", file=sys.stderr)
        th.join()


if __name__ == "__main__":
    run()
