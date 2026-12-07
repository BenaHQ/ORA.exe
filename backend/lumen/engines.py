"""Engine di inferenza: schemi dei parametri (per la UI) e gestione dei processi.

Due engine supportati: llama.cpp (llama-server) e Strata (`strata launch`).
Gira un modello alla volta: caricarne uno nuovo scarica il precedente.
"""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psutil

from . import db, models_hub
from .config import CREATE_NO_WINDOW, DATA_DIR, find_llama_server, find_strata, load_settings
from . import strata

KV_TYPES = ["f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"]


def F(key, label, type, default=None, flag=None, help="", group="", **kw) -> dict:
    d = {"key": key, "label": label, "type": type, "default": default, "flag": flag, "help": help, "group": group}
    d.update(kw)
    return d


# ---------------------------------------------------------------- llama.cpp
LLAMA_GROUPS = [
    {"id": "context", "title": "Contesto e memoria", "icon": "memory"},
    {"id": "moe", "title": "Mixture of Experts", "icon": "layers"},
    {"id": "perf", "title": "Prestazioni", "icon": "gauge"},
    {"id": "reasoning", "title": "Ragionamento e template", "icon": "brain"},
    {"id": "vision", "title": "Visione (multimodale)", "icon": "image"},
    {"id": "spec", "title": "Decodifica speculativa", "icon": "zap"},
    {"id": "rope", "title": "RoPE e contesto esteso", "icon": "ruler", "advanced": True},
    {"id": "advanced", "title": "Avanzate", "icon": "sliders", "advanced": True},
]

LLAMA_FIELDS = [
    F("ctx_size", "Lunghezza contesto", "int", 16384, "-c", "Token di contesto. 0 = valore massimo del modello.", "context",
      min=0, max=262144, step=1024, slider=True, unit="tok"),
    F("n_gpu_layers", "Layer su GPU", "text", "auto", "-ngl",
      "Numero di layer in VRAM: 'auto' (adatta da solo), 'all' o un numero.", "context", choices=["auto", "all", "0", "99"]),
    F("fit", "Adatta alla memoria", "select", "on", "--fit",
      "Regola automaticamente i parametri non impostati per stare nella VRAM.", "context", options=["on", "off"]),
    F("flash_attn", "Flash Attention", "select", "on", "-fa", "Riduce memoria e accelera l'attenzione.", "context",
      options=["auto", "on", "off"]),
    F("cache_type_k", "KV cache K", "select", "q8_0", "-ctk", "Quantizzazione della cache delle chiavi.", "context", options=KV_TYPES),
    F("cache_type_v", "KV cache V", "select", "q8_0", "-ctv", "Quantizzazione della cache dei valori.", "context", options=KV_TYPES),
    F("kv_offload", "KV cache su GPU", "bool", True, None, "Disattiva per tenere la KV cache in RAM.", "context",
      flag_off="-nkvo"),
    F("load_mode", "Modalità di caricamento", "select", "auto", "--load-mode", "mmap / mlock / DirectIO.", "context",
      options=["auto", "none", "mmap", "mlock", "mmap+mlock", "dio"], omit="auto"),

    F("cpu_moe", "Tutti gli expert su CPU", "bool", False, None,
      "Tiene tutti i pesi MoE in RAM: permette modelli grandi con poca VRAM.", "moe", flag_on="-cmoe"),
    F("n_cpu_moe", "Expert su CPU (primi N layer)", "int", 0, "-ncmoe",
      "Sposta in RAM gli expert dei primi N layer. 0 = disattivo.", "moe", min=0, max=128, step=1, slider=True, omit=0),
    F("moe_cache_mib", "Cache expert in VRAM", "text", "", "--moe-cache-mib",
      "MiB di VRAM per gli expert più usati, oppure 'auto'.", "moe", choices=["", "auto", "1024", "2048"]),
    F("moe_cache_cpu_share", "Quota miss calcolata su CPU", "float", 0, "--moe-cache-cpu-share",
      "Quota degli expert non in cache calcolati dalla CPU invece di copiarli in VRAM. 0 = default.", "moe",
      min=0, max=1, step=0.05, slider=True, omit=0),
    F("override_tensor", "Override tensori", "text", "", "-ot",
      "Pattern=buffer, es. 'exps=CPU'. Per utenti esperti.", "moe"),

    F("batch_size", "Batch logico", "int", 2048, "-b", "Dimensione massima del batch logico.", "perf",
      min=64, max=8192, step=64, slider=True),
    F("ubatch_size", "Micro-batch fisico", "int", 512, "-ub", "Più alto = prefill più veloce, più VRAM.", "perf",
      min=64, max=4096, step=64, slider=True),
    F("threads", "Thread CPU (generazione)", "int", -1, "-t", "-1 = automatico.", "perf", min=-1, max=64, step=1, omit=-1),
    F("threads_batch", "Thread CPU (prefill)", "int", -1, "-tb", "-1 = come sopra.", "perf", min=-1, max=64, step=1, omit=-1),
    F("parallel", "Slot paralleli", "int", 1, "-np", "Richieste contemporanee. Il contesto viene diviso tra gli slot.", "perf",
      min=1, max=16, step=1),
    F("cache_reuse", "Riuso cache prompt", "int", 0, "--cache-reuse",
      "Chunk minimo per riusare la cache tramite KV shifting. 0 = off.", "perf", min=0, max=2048, step=64, omit=0),

    F("jinja", "Template Jinja", "bool", True, None, "Necessario per tool calling e ragionamento.", "reasoning",
      flag_on="--jinja", flag_off="--no-jinja"),
    F("reasoning", "Ragionamento", "select", "auto", "-rea", "Attiva o spegne il thinking del modello.", "reasoning",
      options=["auto", "on", "off"], omit="auto"),
    F("reasoning_format", "Formato ragionamento", "select", "deepseek", "--reasoning-format",
      "'deepseek' separa il ragionamento dalla risposta.", "reasoning", options=["deepseek", "deepseek-legacy", "none"]),
    F("reasoning_budget", "Budget ragionamento", "int", -1, "--reasoning-budget", "Token massimi di thinking. -1 = illimitato.",
      "reasoning", min=-1, max=65536, step=256, omit=-1),
    F("chat_template_kwargs", "Parametri template (JSON)", "text", "", "--chat-template-kwargs",
      "Es. {\"enable_thinking\": false}", "reasoning"),
    F("chat_template_file", "File template personalizzato", "path", "", "--chat-template-file", "", "reasoning"),

    F("mmproj", "Proiettore multimodale", "path", "", "-mm", "File mmproj per le immagini (rilevato in automatico).", "vision"),
    F("mmproj_offload", "Proiettore su GPU", "bool", True, None, "Disattiva per risparmiare VRAM.", "vision",
      flag_off="--no-mmproj-offload"),

    F("spec_type", "Tipo", "select", "none", "--spec-type",
      "MTP / DSpark usano il file draft accanto al modello; ngram non richiede file.", "spec",
      options=["none", "draft-mtp", "draft-dspark", "draft-simple", "draft-eagle3", "draft-dflash", "ngram-mod", "ngram-simple"],
      omit="none"),
    F("model_draft", "Modello draft", "path", "", "-md", "File GGUF del draft (MTP, DSpark o modello piccolo).", "spec",
      when=["spec_type", "!=", "none"]),
    F("spec_draft_n_max", "Token di draft", "int", 3, "--spec-draft-n-max", "Token proposti per passo.", "spec",
      min=1, max=16, step=1, when=["spec_type", "!=", "none"]),

    F("rope_scaling", "RoPE scaling", "select", "", "--rope-scaling", "", "rope", options=["", "none", "linear", "yarn"]),
    F("rope_scale", "Fattore RoPE", "float", 0, "--rope-scale", "0 = dal modello.", "rope", min=0, max=8, step=0.25, omit=0),
    F("yarn_orig_ctx", "Contesto originale YaRN", "int", 0, "--yarn-orig-ctx", "0 = dal modello.", "rope", min=0, max=262144,
      step=1024, omit=0),

    F("split_mode", "Split multi-GPU", "select", "", "-sm", "", "advanced", options=["", "none", "layer", "row", "tensor"]),
    F("tensor_split", "Tensor split", "text", "", "-ts", "Frazioni per GPU, es. 3,1", "advanced"),
    F("main_gpu", "GPU principale", "int", 0, "-mg", "", "advanced", min=0, max=8, step=1, omit=0),
    F("warmup", "Warmup all'avvio", "bool", True, None, "", "advanced", flag_off="--no-warmup"),
    F("extra_args", "Argomenti extra", "text", "", None, "Qualsiasi altro flag di llama-server, così come lo scriveresti.",
      "advanced", raw=True),
]

# ---------------------------------------------------------------- Strata
STRATA_GROUPS = [
    {"id": "model", "title": "Modello", "icon": "box"},
    {"id": "context", "title": "Contesto e KV cache", "icon": "memory"},
    {"id": "accel", "title": "Accelerazione", "icon": "zap"},
    {"id": "memory", "title": "Expert e VRAM", "icon": "layers"},
    {"id": "advanced", "title": "Avanzate", "icon": "sliders", "advanced": True},
]

STRATA_FIELDS = [
    F("family", "Famiglia catalogo", "select", "", "--family",
      "Usata solo se non scegli un file locale: Strata scarica il pacchetto ottimizzato.", "model",
      options=["", "qwen", "qwen36", "coder", "swift", "gyro", "nvfp4", "unsloth", "hy4-flash", "inkling", "ornith"]),
    F("model", "Variante", "text", "", "--model", "Quantizzazione del catalogo, es. q2_0, iq3_s, UD-Q4_K_XL.", "model"),
    F("preset", "Preset salvato", "text", "", "--preset", "Nome di un preset di Strata.", "model"),
    F("context", "Contesto", "select", "32k", "--context", "Finestra di contesto.", "context",
      options=["8k", "16k", "32k", "64k", "128k", "256k", "512k"]),
    F("kv", "Formato KV cache", "select", "int8", "--kv", "int8 è il default consigliato.", "context",
      options=["int8", "q4_0", "k8v4", "fp16"]),
    F("parallel", "Richieste parallele", "int", 0, "--parallel", "0 = adatta alla scheda.", "context", min=0, max=64, step=1,
      omit=0),
    F("mtp", "Multi-Token Prediction", "select", "on", "--mtp", "", "accel", options=["on", "off"]),
    F("drafting", "Drafting", "select", "auto", "--drafting", "Strategia di decodifica speculativa.", "accel",
      options=["auto", "mtp", "dflash2", "off"]),
    F("vision", "Visione", "select", "on", "--vision", "Input immagini e dove calcolarlo.", "accel",
      options=["on", "off", "gpu", "cpu"]),
    F("tune", "Calibrazione", "select", "quick", "--tune", "Calibra l'engine sul tuo hardware al primo avvio.", "accel",
      options=["quick", "thorough", "skip"]),
    F("expert_cache", "Cache expert", "text", "auto", None, "Numero di expert in VRAM o 'auto'.", "memory",
      set_key="expert-cache", choices=["auto", "64", "128", "256"], omit="auto"),
    F("vram_reserve_mib", "VRAM riservata (MiB)", "int", 0, None, "VRAM lasciata libera per altre app.", "memory",
      set_key="vram-reserve-mib", min=0, max=8192, step=256, omit=0),
    F("idle_unload", "Scarica dopo inattività (s)", "int", 0, None, "0 = mai.", "memory", set_key="idle-unload",
      min=0, max=7200, step=60, omit=0),
    F("vram_elastic", "VRAM elastica", "bool", False, None, "Libera VRAM quando altre app la chiedono.", "memory",
      set_flag="vram-elastic"),
    F("gpu", "GPU da usare", "text", "", "--gpu", "Indici, es. 0 oppure 0,1", "advanced"),
    F("extra_args", "Argomenti extra", "text", "", None, "Altri flag di `strata launch`.", "advanced", raw=True),
]

ENGINES = {
    "llamacpp": {"name": "llama.cpp", "groups": LLAMA_GROUPS, "fields": LLAMA_FIELDS,
                 "description": "Engine di riferimento per i GGUF. Massimo controllo su VRAM, MoE e speculative decoding."},
    "strata": {"name": "Strata", "groups": STRATA_GROUPS, "fields": STRATA_FIELDS,
               "description": "Engine MoE ottimizzato: expert caching, MTP e calibrazione automatica per GPU consumer."},
}


def defaults(engine: str) -> dict[str, Any]:
    return {f["key"]: f["default"] for f in ENGINES[engine]["fields"]}


def local_selection(value: str) -> tuple[str, str] | None:
    if not value.startswith("local:"):
        return None
    engine, _, model_id = value.removeprefix("local:").partition(":")
    if engine not in ENGINES or not model_id or ":" in model_id:
        raise ValueError("Selezione del modello locale non valida.")
    return engine, model_id


def get_model(engine: str, mid: str) -> dict | None:
    if engine == "strata" and mid.startswith(strata.MODEL_PREFIX):
        tag = mid.removeprefix(strata.MODEL_PREFIX)
        rows = strata.bridge("installed")["models"]
        row = next((row for row in rows if row["id"] == tag), None)
        return {**strata.catalog_model(row), "installed_only": True} if row else None
    return models_hub.get_model(mid)


def profile(model_id: str | None, engine: str, model: dict | None = None) -> dict:
    base = (dict.fromkeys(defaults(engine)) if model and model.get("strata_catalog") else defaults(engine))
    if model and engine == "llamacpp":
        vram = sum(g["vram_total"] for g in models_hub.gpu_info())
        if model.get("mmproj"):
            base["mmproj"] = model["mmproj"]
            base["mmproj_offload"] = model["size"] < vram * 0.7 if vram else True
        meta = model.get("meta") or {}
        base["ctx_size"] = min(32768, meta.get("context_length") or 32768)
        mtp = next((d for d in model.get("drafts") or [] if d.get("type") == "draft-mtp"), None)
        if mtp:
            base["spec_type"] = "draft-mtp"
            base["model_draft"] = mtp["path"]
    if model_id:
        saved = db.row("SELECT params FROM profiles WHERE model_id=? AND engine=?", (model_id, engine))
        if saved:
            base.update(db.jloads(saved["params"], {}))
    return base


def _active(field: dict, params: dict) -> bool:
    cond = field.get("when")
    if not cond:
        return True
    key, op, val = cond
    cur = params.get(key)
    return cur != val if op == "!=" else cur == val


def _fmt(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def build_args(engine: str, params: dict[str, Any]) -> list[str]:
    """Converte i parametri della UI nei flag da riga di comando."""
    args: list[str] = []
    p = {**defaults(engine), **(params or {})}
    for f in ENGINES[engine]["fields"]:
        if not _active(f, p):
            continue
        v = p.get(f["key"])
        if f.get("raw"):
            if v:
                args += shlex.split(str(v), posix=False)
            continue
        if f["type"] == "bool":
            if v and f.get("flag_on"):
                args.append(f["flag_on"])
            elif not v and f.get("flag_off"):
                args.append(f["flag_off"])
            elif v and f.get("set_flag"):
                args += ["--set", f"{f['set_flag']}=1"]
            continue
        if v is None or v == "" or ("omit" in f and v == f["omit"]):
            continue
        if f.get("set_key"):
            args += ["--set", f"{f['set_key']}={_fmt(v)}"]
        elif f.get("flag"):
            args += [f["flag"], _fmt(v)]
    return args


def command_for(engine: str, model: dict | None, params: dict[str, Any], for_preview: bool = False) -> list[str]:
    settings = load_settings()
    port = int(settings["engines"][engine]["port"])
    if engine == "llamacpp":
        binary = find_llama_server() or ("llama-server" if for_preview else None)
        if not binary:
            raise RuntimeError("llama-server non trovato. Imposta il percorso in Impostazioni > Engine.")
        if not model:
            raise RuntimeError("Scegli un modello GGUF.")
        cmd = [binary, "-m", model["path"]]  # gli shard successivi vengono caricati da llama.cpp
        cmd += build_args("llamacpp", params)
        cmd += ["--host", "127.0.0.1", "--port", str(port), "--alias", model.get("name", "local"), "--no-ui"]
        return cmd
    if engine == "strata":
        binary = find_strata() or ("strata" if for_preview else None)
        if not binary:
            raise RuntimeError("Strata non è installato. Installalo dalla pagina Engine.")
        cmd = [binary, "launch", "--no-tui", "--yes", "--access", "local", "--port", str(port), "--no-api-key"]
        p = dict(params or {})
        if model and model.get("strata_catalog"):
            p.update(family=model["family"], model=model["variant"], preset="")
        elif model:
            # Keep the selected variant unambiguous. Strata inspects its sibling shards.
            cmd += ["--model-path", model["path"]]
            p["family"], p["model"] = "", ""
        cmd += [*build_args("strata", p), "--feed", strata.installed_feed()]
        return cmd
    raise ValueError(f"Engine sconosciuto: {engine}")


def preview(engine: str, model: dict | None, params: dict[str, Any]) -> str:
    try:
        cmd = command_for(engine, model, params, for_preview=True)
    except Exception:
        exe = "llama-server" if engine == "llamacpp" else "strata launch"
        cmd = [exe, *(["-m", model["path"]] if model and engine == "llamacpp" else []), *build_args(engine, params)]
    parts = []
    for c in cmd:
        parts.append(f'"{c}"' if (" " in c or c == "") else c)
    return " ".join(parts)


# ---------------------------------------------------------------- ambiente CUDA
def cuda_dll_dirs(binary: str) -> list[str]:
    """Cartelle con cudart/cublas da anteporre al PATH (su Windows llama-server non le trova da solo)."""
    dirs = [str(Path(binary).parent)]
    home = Path.home()
    site_roots = [home / ".unsloth" / "studio" / "unsloth_studio" / "Lib" / "site-packages"]
    for site in site_roots:
        nv = site / "nvidia"
        if nv.is_dir():
            for sub in sorted(nv.iterdir()):
                for b in (sub / "bin" / "x86_64", sub / "bin", sub / "lib"):
                    if b.is_dir() and any(b.glob("*.dll")):
                        dirs.append(str(b))
        if (site / "torch" / "lib").is_dir():
            dirs.append(str(site / "torch" / "lib"))
    cuda = os.environ.get("CUDA_PATH")
    if cuda:
        for b in (Path(cuda) / "bin" / "x64", Path(cuda) / "bin"):
            if b.is_dir():
                dirs.append(str(b))
    return dirs


def engine_env(binary: str) -> dict[str, str]:
    env = dict(os.environ)
    if os.name == "nt":
        env["PATH"] = ";".join(cuda_dll_dirs(binary)) + ";" + env.get("PATH", "")
    return env


# ---------------------------------------------------------------- manager
# Fasi riconoscibili nel log di llama-server durante il caricamento, con l'avanzamento indicativo.
LOAD_STAGES = [
    ("load_model: loading model", 0.05, "Lettura del file"),
    ("llama_model_loader", 0.12, "Lettura dei metadati"),
    ("load_tensors", 0.2, "Caricamento dei pesi"),
    ("threadpool init", 0.78, "Preparazione del contesto"),
    ("llama_context", 0.8, "Preparazione del contesto"),
    ("loaded multimodal", 0.86, "Proiettore visivo"),
    ("n_slots", 0.92, "Avvio del server"),
    ("model loaded", 0.97, "Quasi pronto"),
    ("listening on", 0.99, "Quasi pronto"),
]
_LOAD_TIMES = DATA_DIR / "load_times.json"


def _load_times() -> dict:
    try:
        return json.loads(_LOAD_TIMES.read_text(encoding="utf-8"))
    except Exception:
        return {}


class EngineBusy(RuntimeError):
    pass


class EngineManager:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.logs: deque[str] = deque(maxlen=3000)
        self.state: dict[str, Any] = {"status": "idle"}
        self._access = asyncio.Condition()
        self._users = 0
        self._waiters: deque[object] = deque()
        self._task: asyncio.Task | None = None
        self.strata_updating = False

    # -- helpers
    def base_url(self) -> str | None:
        if self.state.get("status") != "ready":
            return None
        return f"http://127.0.0.1:{self.state['port']}/v1"

    def _log(self, line: str) -> None:
        self.logs.append(line.rstrip("\n"))

    def _reader(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            try:
                self._log(raw.decode("utf-8", errors="replace"))
            except Exception:
                pass

    async def _health(self, port: int) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                r = await c.get(f"http://127.0.0.1:{port}/health")
                return r.status_code == 200
        except Exception:
            return False

    async def _props(self, port: int) -> dict:
        info: dict[str, Any] = {}
        try:
            async with httpx.AsyncClient(timeout=4) as c:
                r = await c.get(f"http://127.0.0.1:{port}/props")
                if r.status_code == 200:
                    j = r.json()
                    gen = j.get("default_generation_settings", {})
                    info["n_ctx"] = gen.get("n_ctx") or j.get("n_ctx")
                    info["modalities"] = j.get("modalities")
                    info["chat_template_caps"] = j.get("chat_template_caps")
                r = await c.get(f"http://127.0.0.1:{port}/v1/models")
                if r.status_code == 200:
                    data = r.json().get("data") or []
                    if data:
                        info["served_id"] = data[0].get("id")
                        meta = data[0].get("meta") or {}
                        info.setdefault("n_ctx", meta.get("n_ctx_train"))
        except Exception:
            pass
        return info

    # -- lifecycle
    def matches(self, selection: tuple[str, str] | None) -> bool:
        return self.state.get("status") in ("ready", "starting") and (
            selection is None or selection == (self.state.get("engine"), self.state.get("model_id"))
        )

    @asynccontextmanager
    async def lease(self, selection: tuple[str, str] | None = None):
        """Stabilizza il modello locale fino alla fine della richiesta."""
        turn = object()
        async with self._access:
            self._waiters.append(turn)
            try:
                await self._access.wait_for(
                    lambda: self._waiters[0] is turn and (not self._users or self.matches(selection)),
                )
                if selection and not self.matches(selection):
                    engine, mid = selection
                    model = await asyncio.to_thread(get_model, engine, mid)
                    if model and model.get("load_error"):
                        raise ValueError(model["load_error"])
                    if not model or not (model.get("strata_catalog") or (model.get("meta") or {}).get("architecture")):
                        raise LookupError("Modello locale non trovato nel catalogo o GGUF non leggibile.")
                    await self._change(self._load_locked(engine, model, profile(mid, engine, model)))
                if not self.matches(selection):
                    raise RuntimeError(self.state.get("error") or "Nessun modello locale pronto. Scegline uno dal selettore.")
                loading = self._task if self.state["status"] == "starting" else None
                self._users += 1
            finally:
                self._waiters.remove(turn)
                self._access.notify_all()
        try:
            if loading:
                await asyncio.shield(loading)
            if self.state["status"] != "ready":
                raise RuntimeError(self.state.get("error") or "Il modello locale non è pronto.")
            yield self.state.copy()
        finally:
            async with self._access:
                self._users -= 1
                self._access.notify_all()

    @asynccontextmanager
    async def borrow_ready(self):
        """Usa il modello già pronto, anche dal giudice di un turno che lo sta usando."""
        async with self._access:
            state = self.state.copy() if self.state.get("status") == "ready" else None
            if state:
                self._users += 1
        try:
            yield state
        finally:
            if state:
                async with self._access:
                    self._users -= 1
                    self._access.notify_all()

    async def _change(self, operation) -> None:
        task = asyncio.create_task(operation)
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Lo stop e l'avvio del processo devono finire sotto il lock anche se il client si scollega.
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def _load_locked(self, engine: str, model: dict | None, params: dict[str, Any]) -> None:
        if model and model.get("load_error"):
            raise ValueError(model["load_error"])
        if model and model.get("kind") in ("audio", "transcription"):
            raise ValueError("Per questo modello audio usa Trascrivi nella pagina Modelli.")
        if model and model.get("kind") == "image":
            raise ValueError("Per questo modello di immagini usa Genera nella pagina Modelli.")
        if model and model.get("kind") == "embedding":
            raise ValueError("Questo modello produce embedding per la ricerca.")
        cmd = command_for(engine, model, params)
        if engine == "strata":
            if self.strata_updating:
                raise EngineBusy("Attendi che finisca l’aggiornamento di Strata.")
            await asyncio.to_thread(strata.validate, cmd[0], cmd[1:], model,
                                    installed_only=bool(model and model.get("installed_only")))
        port = int(load_settings()["engines"][engine]["port"])
        await self._stop_locked()
        self.logs.clear()
        self._log("$ " + preview(engine, model, params))
        self.state = {
            "status": "starting", "engine": engine, "port": port, "started_at": time.time(),
            "model_id": model["id"] if model else None,
            "model_name": model["name"] if model else (params.get("model") or params.get("family") or "Strata"),
            "reasoning": (model.get("meta") or {}).get("reasoning") if model else None,
            "size": model.get("size") if model else None,
            "catalog": [model["family"], model["variant"]] if model and model.get("strata_catalog") else None,
            "params": params, "error": None,
        }
        try:
            self.proc = subprocess.Popen(
                strata.argv(cmd[0], *cmd[1:]) if engine == "strata" else cmd,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW, cwd=str(Path(cmd[0]).parent), env=engine_env(cmd[0]),
            )
        except Exception as e:
            self.state.update(status="error", error=str(e))
            raise
        self.state["pid"] = self.proc.pid
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self._task = asyncio.create_task(self._wait_ready(engine, port))

    def _ensure_idle(self) -> None:
        if self._users or self._waiters:
            raise EngineBusy("L’engine è in uso da una chat o da una misurazione. Attendi che finisca.")

    async def load(self, engine: str, model: dict | None, params: dict[str, Any]) -> dict:
        async with self._access:
            self._ensure_idle()
            await self._change(self._load_locked(engine, model, params))
            return self.status()

    async def _wait_ready(self, engine: str, port: int) -> None:
        deadline = time.time() + (1800 if engine == "strata" else 900)
        proc = self.proc
        while time.time() < deadline:
            if self.state.get("status") != "starting":
                return
            if await self._health(port):
                info = await self._props(port)
                self.state.update(status="ready", ready_at=time.time(), **info)
                mid = self.state.get("model_id")
                if mid:
                    times = _load_times()
                    times[mid] = round(time.time() - self.state["started_at"], 1)
                    try:
                        _LOAD_TIMES.write_text(json.dumps(times), encoding="utf-8")
                    except OSError:
                        pass
                self._log(f"[lumen] Modello pronto su http://127.0.0.1:{port}")
                return
            # llama-server terminato prima di essere pronto = errore.
            # strata launch --no-tui termina dopo aver avviato il server: per lui aspettiamo l'health.
            if proc and proc.poll() is not None and engine == "llamacpp":
                tail = "\n".join(list(self.logs)[-12:])
                self.state.update(status="error", error=f"llama-server si è chiuso (codice {proc.returncode}).\n{tail}")
                return
            if proc and proc.poll() not in (None, 0) and engine == "strata":
                tail = "\n".join(list(self.logs)[-12:])
                self.state.update(status="error", error=f"strata launch ha restituito {proc.returncode}.\n{tail}")
                return
            await asyncio.sleep(1)
        self.state.update(status="error", error="Timeout: il modello non è diventato pronto.")

    async def _stop_locked(self) -> None:
        engine = self.state.get("engine")
        if self._task and not self._task.done():
            self._task.cancel()
        if engine == "strata":
            binary = find_strata()
            if binary:
                try:
                    await asyncio.to_thread(
                        subprocess.run, strata.argv(binary, "launch", "--stop"), capture_output=True, timeout=60,
                        creationflags=CREATE_NO_WINDOW,
                    )
                except Exception as e:
                    self._log(f"[lumen] errore stop strata: {e}")
        if self.proc and self.proc.poll() is None:
            try:
                parent = psutil.Process(self.proc.pid)
                for ch in parent.children(recursive=True):
                    ch.kill()
                parent.terminate()
                try:
                    self.proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    parent.kill()
            except psutil.NoSuchProcess:
                pass
        self.proc = None
        if self.state.get("status") not in ("idle",):
            self._log("[lumen] Modello scaricato")
        self.state = {"status": "idle"}

    async def unload(self) -> dict:
        async with self._access:
            self._ensure_idle()
            await self._change(self._stop_locked())
            return self.status()

    def progress(self) -> dict:
        """Avanzamento del caricamento: fase letta dal log, tempo stimato dai caricamenti precedenti."""
        elapsed = time.time() - self.state.get("started_at", time.time())
        stage, label = 0.02, "Avvio dell'engine"
        for line in list(self.logs)[-400:]:
            for key, pct, lab in LOAD_STAGES:
                if key in line and pct > stage:
                    stage, label = pct, lab
        expected = _load_times().get(self.state.get("model_id") or "")
        if not expected:
            expected = 4 + (self.state.get("size") or 0) / 2**30 * 1.2  # ~1 GB/s dal disco
        by_time = min(0.95, elapsed / max(1.0, expected))
        pct = max(stage, by_time) if stage < 0.78 else stage
        return {"pct": round(min(0.99, pct), 3), "stage": label, "elapsed": round(elapsed, 1),
                "eta": round(max(0.0, expected - elapsed), 1), "known": bool(_load_times().get(self.state.get("model_id") or ""))}

    def status(self) -> dict:
        s = dict(self.state)
        if s.get("status") in ("starting", "ready") and s.get("started_at"):
            s["uptime"] = time.time() - s["started_at"]
        if s.get("status") == "starting":
            s["progress"] = self.progress()
        return s


manager = EngineManager()
