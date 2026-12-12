"""Confronti ripetibili attraverso gli stessi adattatori usati dalle chat."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import aclosing
from dataclasses import dataclass
from time import perf_counter
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from . import api_endpoints, chat, db, engines, tool_benchmark


MAX_OUTPUT = 256
MAX_RESPONSE_CHARS = 16_000
SAMPLE_TIMEOUT = 180
log = logging.getLogger(__name__)

LAUNCH_FIELDS = {
    "strata": {"context", "kv", "parallel", "mtp", "drafting", "vision", "tune", "expert_cache", "reserve_vram_mib", "vram_elastic"},
    "extensa": {"ctx", "vram_headroom", "dflash", "spec_window", "tree_spec", "cpu_threads"},
    "llamacpp": {"ctx_size", "cache_type_k", "cache_type_v", "kv_offload", "n_gpu_layers", "parallel", "load_mode", "flash_attn",
                 "cpu_moe", "n_cpu_moe", "moe_cache_mib", "batch_size", "ubatch_size", "threads", "threads_batch", "spec_type", "spec_draft_n_max"},
}


class ComparisonRequest(BaseModel):
    prompt: str = Field(default="", max_length=8_000)
    models: list[str] = Field(min_length=2, max_length=4)
    repetitions: Literal[1, 3] = 1
    mode: Literal["text", "tools"] = "text"
    seed: str | None = Field(default=None, pattern=r"^[a-f0-9]{12}$")

    @model_validator(mode="after")
    def clean_prompt(self):
        self.prompt = self.prompt.strip()
        if self.mode == "text" and not self.prompt:
            raise ValueError("Scrivi il prompt da provare.")
        return self

    @field_validator("models")
    @classmethod
    def unique_models(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("Seleziona modelli distinti.")
        return value


@dataclass(frozen=True, slots=True)
class Target:
    selection: str
    name: str
    local: tuple[str, str] | None = None
    endpoint: tuple[api_endpoints.Endpoint, str] | None = None

    def describe(self) -> dict:
        return {"selection": self.selection, "name": self.name, "kind": "api" if self.endpoint else "local"}


def target_for(selection: str) -> Target:
    if selection.startswith("api:"):
        endpoint, model = api_endpoints.selected(selection)
        return Target(selection, f"{endpoint.name} · {model}", endpoint=(endpoint, model))
    selected = engines.local_selection(selection)
    if selected:
        return Target(selection, selected[1], local=selected)
    if selection == "local" and engines.manager.state.get("status") == "ready":
        state = engines.manager.state
        if state.get("engine") and state.get("model_id"):
            raise ValueError("Seleziona il modello locale con il suo nome.")
        return Target(selection, state.get("model_name") or "Motore locale attivo")
    raise ValueError("Per il confronto scegli un modello locale o API.")


def list_recent() -> list[dict]:
    return db.rows("""SELECT id, created, status, substr(json_extract(report, '$.prompt'), 1, 96) AS prompt,
                             coalesce(json_extract(report, '$.mode'), 'text') AS mode
                      FROM model_comparisons ORDER BY created DESC LIMIT 20""")


def report_for(run_id: str) -> dict:
    row = db.row("SELECT * FROM model_comparisons WHERE id=?", (run_id,))
    if row is None:
        raise LookupError("Confronto non trovato.")
    return {**db.jloads(row.pop("report"), {}), **row}


def _milliseconds(seconds: float) -> float:
    return round(seconds * 1000, 1)


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _recorded_parameter(field: dict, value: object) -> bool:
    if value is None:
        return True
    kind = field["type"]
    if kind == "select":
        return value in field["options"]
    if kind == "int":
        return type(value) is int
    if kind == "bool":
        return type(value) is bool
    return type(value) is int or (isinstance(value, str) and len(value) <= 8 and
                                  (value in ("", "auto", "all") or value.isdecimal()))


def _local_configuration(state: dict, output: int = MAX_OUTPUT) -> dict:
    engine = state.get("engine")
    config = {"context_tokens": _count(state.get("n_ctx")), "output_limit": output,
              "reasoning": "off", "prompt_cache": False}
    raw = state.get("params")
    if engine not in LAUNCH_FIELDS or not isinstance(raw, dict):
        return config
    params = engines.launch_parameters(engine, raw)
    config["engine"] = engine
    for field in engines.ENGINES[engine]["fields"]:
        key = field["key"]
        if key in LAUNCH_FIELDS[engine] and _recorded_parameter(field, params[key]):
            config[key] = params[key]
    config["custom_flags"] = any(params.get(key) for key in ("extra_args", "override_tensor", "chat_template_kwargs", "chat_template_file", "preset"))
    return config


async def _measure(events, run: chat.Run) -> dict:
    start = perf_counter()
    first = None
    text = ""
    stats: dict = {}
    async with aclosing(chat.until_stopped(events, run)) as stream:
        async for chunk in stream:
            chat.update_stream_stats(stats, chunk)
            choices = chunk.get("choices") or []
            if choices:
                delta = choices[0].get("delta") or {}
                part = delta.get("content") or delta.get("refusal")
                if isinstance(part, str):
                    text += part
                    if first is None and part.strip():
                        first = perf_counter()
                    if len(text) > MAX_RESPONSE_CHARS:
                        raise ValueError("Il modello ha superato la dimensione prevista per la risposta della prova.")
    total = perf_counter() - start
    if first is None:
        raise ValueError("Il modello non ha restituito testo visibile con questo budget.")
    input_tokens, output_tokens = map(_count, chat.stream_token_counts(stats))
    return {"text": text, "first_text_ms": _milliseconds(first - start), "total_ms": _milliseconds(total),
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "tokens_per_sec": round(output_tokens / total, 2) if output_tokens is not None and total >= 0.001 else None}


class Comparison:
    def __init__(self, request: ComparisonRequest, targets: list[Target]) -> None:
        self.id = db.new_id()
        self.created = db.now()
        self.targets = targets
        self.run = chat.Run()
        self.task: asyncio.Task | None = None
        self.started = False
        self.interrupting = False
        self.report = {"prompt": request.prompt, "repetitions": request.repetitions,
                       "models": [target.describe() for target in targets], "results": [], "current": None}
        if request.mode == "tools":
            self.report.update(mode="tools", prompt="Prove di utilizzo degli strumenti",
                               suite=tool_benchmark.VERSION, seed=request.seed or db.new_id()[:12],
                               cases=[{"id": case, "label": label} for case, label in tool_benchmark.CASES])
        db.execute("INSERT INTO model_comparisons VALUES (?, ?, 'running', ?)", (self.id, self.created, self._json()))

    def _json(self) -> str:
        return json.dumps(self.report, ensure_ascii=False)

    def save(self, status: str = "running") -> None:
        db.execute("UPDATE model_comparisons SET status=?, report=? WHERE id=?", (status, self._json(), self.id))

    async def sample(self, target: Target, current: dict, case: tool_benchmark.Case | None) -> dict:
        output = tool_benchmark.MAX_OUTPUT if case else MAX_OUTPUT
        messages = [{"role": "user", "content": self.report["prompt"]}]
        payload = {"messages": messages, "stream": True, "max_tokens": output}
        if target.endpoint:
            endpoint, model = target.endpoint
            caps = endpoint.capabilities(model)
            if case and not caps.tools:
                return {"status": "unsupported", "error": "Gli strumenti sono disattivati nel profilo di questo modello API."}
            limit = min(output, caps.max_output_tokens or output)
            current.update(phase="generating", output_limit=limit, configuration={
                "protocol": endpoint.protocol, "api_context_tokens": caps.context_tokens or None,
                "output_limit": limit, "reasoning": "provider",
            })
            self.save()
            payload["model"] = model
            if caps.include_usage and endpoint.protocol == "openai":
                payload["stream_options"] = {"include_usage": True}
            if case:
                def generate(history, tools):
                    return api_endpoints.stream(endpoint, {**payload, "messages": history, "tools": tools},
                                                max_output_tokens=output)
                return await tool_benchmark.run_case(case, generate, self.run, native=endpoint.protocol != "openai")
            return await _measure(api_endpoints.stream(endpoint, payload, max_output_tokens=output), self.run)

        prepare = perf_counter()
        async with engines.manager.lease(target.local) as state:
            if target.local is None and state.get("model_id"):
                raise ValueError("Il modello attivo è cambiato.")
            current.update(phase="generating", name=state.get("model_name") or target.name,
                           engine=state.get("engine"), context=state.get("n_ctx"), output_limit=output,
                           configuration=_local_configuration(state, output),
                           preparation_ms=_milliseconds(perf_counter() - prepare))
            self.save()
            payload.update(model=state.get("served_id") or "local", cache_prompt=False,
                           stream_options={"include_usage": True}, **chat.reasoning_payload({"effort": "off"}, state))
            if case:
                def generate(history, tools):
                    return chat.stream_local({**payload, "messages": history, "tools": tools}, self.run)
                return await tool_benchmark.run_case(case, generate, self.run, native=False)
            return await _measure(chat.stream_local(payload, self.run), self.run)

    def trials(self):
        for trial in range(1, self.report["repetitions"] + 1):
            if "cases" in self.report:
                for case in self.report["cases"]:
                    yield trial, tool_benchmark.case_for(case["id"], self.report["seed"], trial)
            else:
                yield trial, None

    async def work(self) -> None:
        global active
        self.started = True
        status = "done"
        try:
            for target in self.targets:
                for trial, case in self.trials():
                    if self.run.cancel.is_set():
                        return
                    current = {**target.describe(), "trial": trial, "phase": "preparing"}
                    if case:
                        current["case"] = case.id
                    self.report["current"] = current
                    self.save()
                    try:
                        async with asyncio.timeout(SAMPLE_TIMEOUT):
                            result = {"status": "done", **await self.sample(target, current, case)}
                    except TimeoutError:
                        result = {"status": "error", "error": f"Tempo massimo di {SAMPLE_TIMEOUT} secondi superato."}
                    except (LookupError, RuntimeError, ValueError) as e:
                        result = {"status": "error", "error": str(e)[:800]}
                    except Exception:
                        log.exception("Errore in una prova del confronto %s", self.id)
                        result = {"status": "error", "error": "La richiesta al modello è fallita."}
                    self.report["results"].append({**current, **result})
                    self.save()
        except asyncio.CancelledError:
            status = "cancelled"
        except Exception:
            log.exception("Errore nel confronto %s", self.id)
            status = "error"
        finally:
            if self.interrupting:
                status = "interrupted"
            elif self.run.cancel.is_set():
                status = "cancelled"
            self.report["current"] = None
            try:
                self.save(status)
            finally:
                active = None

    def stop(self) -> None:
        if not self.run.cancel.is_set():
            self.run.cancel.set()
            if self.started and self.task is not None:
                self.task.cancel()


active: Comparison | None = None


def start(request: ComparisonRequest) -> str:
    global active
    if active is not None:
        raise chat.BusyChat("C’è già un confronto in corso.")
    job = Comparison(request, [target_for(selection) for selection in request.models])
    active = job
    job.task = asyncio.create_task(job.work())
    return job.id


def stop(run_id: str) -> None:
    report_for(run_id)
    if active is not None and active.id == run_id:
        active.stop()


def recover() -> None:
    db.execute("UPDATE model_comparisons SET status='interrupted', report=json_set(report, '$.current', NULL) WHERE status='running'")


async def shutdown() -> None:
    if active is not None:
        job = active
        job.interrupting = True
        job.stop()
        if job.task is not None:
            await job.task
