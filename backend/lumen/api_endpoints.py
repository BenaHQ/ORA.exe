"""Connessioni chat verso endpoint compatibili con OpenAI, Anthropic, Gemini e Ollama."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, ValidationInfo, field_validator, model_validator

from . import db, native_protocols


ModelId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
ContextTokens = Annotated[int, Field(ge=0, le=10_000_000)]
OutputTokens = Annotated[int, Field(ge=0, le=1_000_000)]
OutputParameter = Literal["max_tokens", "max_completion_tokens"]
ThinkingValue = StrictBool | Annotated[str, StringConstraints(min_length=1, max_length=80)]
ThinkingOptions = Annotated[list[ThinkingValue], Field(max_length=16)]


def is_loopback(url: httpx.URL) -> bool:
    if url.host == "localhost":
        return True
    try:
        return ipaddress.ip_address(url.host).is_loopback
    except ValueError:
        return False


class ModelOverrides(BaseModel):
    model_config = ConfigDict(extra="forbid")

    context_tokens: ContextTokens | None = None
    max_output_tokens: OutputTokens | None = None
    tools: bool | None = None
    vision: bool | None = None
    include_usage: bool | None = None
    thinking_values: ThinkingOptions | None = None


class ModelCapabilities(BaseModel):
    context_tokens: ContextTokens = 0
    tools: bool = True
    vision: bool = False
    include_usage: bool = False
    max_output_tokens: OutputTokens = 0
    thinking_values: ThinkingOptions | None = None


class EndpointConfig(ModelCapabilities):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    protocol: Literal["openai", "anthropic", "gemini", "ollama"] = "openai"
    base_url: str = Field(min_length=1, max_length=1000)
    key_env: str = Field(default="", pattern=r"^(?:[a-zA-Z_][a-zA-Z_0-9]*)?$", max_length=120)
    models: list[ModelId] = Field(default_factory=list, max_length=1000)
    model_overrides: dict[ModelId, ModelOverrides] = Field(default_factory=dict, max_length=1000)
    output_token_parameter: OutputParameter = "max_tokens"

    @field_validator("base_url")
    @classmethod
    def normalize_url(cls, value: str, info: ValidationInfo) -> str:
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL as e:
            raise ValueError("URL di base non valido.") from e
        if (url.scheme not in {"https", "http"} or not url.host or url.userinfo
                or url.query or url.fragment):
            raise ValueError("Inserisci un URL HTTP(S) senza credenziali, query o frammenti.")
        version = {"gemini": "/v1beta", "ollama": "/api"}.get(info.data.get("protocol"), "/v1")
        return str(url).rstrip("/") if url.path.strip("/") else str(url.copy_with(path=version))

    @field_validator("models")
    @classmethod
    def unique_models(cls, models: list[str]) -> list[str]:
        if any("\n" in model or "\r" in model for model in models):
            raise ValueError("Inserisci un ID per riga.")
        return list(dict.fromkeys(models))

    @model_validator(mode="after")
    def check_transport(self) -> EndpointConfig:
        url = httpx.URL(self.base_url)
        if self.key_env and url.scheme != "https" and not is_loopback(url):
            raise ValueError("Usa HTTPS per inviare una chiave fuori da questo computer.")
        if self.protocol == "gemini" and any(not _gemini_model(m) for m in self.models):
            raise ValueError("Inserisci gli ID Gemini nel formato gemini-… o models/gemini-…")
        if self.model_overrides.keys() - set(self.models):
            raise ValueError("Puoi impostare un profilo solo per i modelli presenti nella connessione.")
        return self

    def capabilities(self, model: str) -> ModelCapabilities:
        values = {key: getattr(self, key) for key in ModelCapabilities.model_fields}
        override = self.model_overrides.get(model)
        if override is not None:
            values.update(override.model_dump(exclude_none=True))
        return ModelCapabilities(**values)


class Endpoint(EndpointConfig):
    id: str


class EndpointError(RuntimeError):
    pass


class CatalogModel(BaseModel):
    id: ModelId
    label: str | None = None
    profile: ModelOverrides = Field(default_factory=ModelOverrides)


def _gemini_model(value: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", value.removeprefix("models/")))


def native_key(endpoint: Endpoint, model: str) -> str | None:
    if endpoint.protocol == "openai":
        return None
    selection = (endpoint.protocol, endpoint.id, endpoint.base_url, endpoint.key_env, model)
    return hashlib.sha256(json.dumps(selection).encode()).hexdigest()


def get(endpoint_id: str) -> Endpoint:
    row = db.row("SELECT * FROM api_endpoints WHERE id=?", (endpoint_id,))
    if row is None:
        raise LookupError("Connessione API non trovata.")
    return Endpoint(id=row["id"], **json.loads(row["config"]))


def list_endpoints() -> list[Endpoint]:
    return [Endpoint(id=row["id"], **json.loads(row["config"]))
            for row in db.rows("SELECT * FROM api_endpoints ORDER BY created, id")]


def save(config: EndpointConfig, endpoint_id: str | None = None) -> Endpoint:
    payload = config.model_dump_json()
    if endpoint_id is None:
        endpoint_id = db.new_id()
        db.execute("INSERT INTO api_endpoints (id, config, created) VALUES (?, ?, ?)",
                   (endpoint_id, payload, db.now()))
    else:
        get(endpoint_id)
        db.execute("UPDATE api_endpoints SET config=? WHERE id=?", (payload, endpoint_id))
    return Endpoint(id=endpoint_id, **config.model_dump())


def selected(selection: str) -> tuple[Endpoint, str]:
    parts = selection.split(":", 2)
    if len(parts) != 3 or not all(parts):
        raise LookupError("Selezione del modello API non valida.")
    _, endpoint_id, model = parts
    endpoint = get(endpoint_id)
    if model not in endpoint.models:
        raise LookupError("Modello API non trovato. Scegline uno dal selettore.")
    return endpoint, model


def client(endpoint: EndpointConfig, timeout: httpx.Timeout | float) -> httpx.AsyncClient:
    headers: dict[str, str] = {}
    if endpoint.protocol == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
    if endpoint.key_env:
        key = os.environ.get(endpoint.key_env, "").strip()
        if not key:
            raise EndpointError(f"Variabile {endpoint.key_env} assente. Impostala e riavvia Lumen.")
        try:
            key.encode("ascii")
        except UnicodeEncodeError as e:
            raise EndpointError(f"La variabile {endpoint.key_env} contiene una chiave non valida.") from e
        if any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise EndpointError(f"La variabile {endpoint.key_env} contiene una chiave non valida.")
        if endpoint.protocol == "anthropic":
            headers["x-api-key"] = key
        elif endpoint.protocol == "gemini":
            headers["x-goog-api-key"] = key
        else:
            headers["Authorization"] = f"Bearer {key}"
    return httpx.AsyncClient(headers=headers, timeout=timeout, trust_env=not is_loopback(httpx.URL(endpoint.base_url)))


def _check(response: httpx.Response) -> None:
    status = response.status_code
    if status < 200 or status >= 300:
        hint = {
            400: " Il server ha rifiutato il modello, il contesto o i parametri della richiesta.",
            401: " Controlla la chiave API.",
            403: " Controlla i permessi della chiave e del modello.",
            404: " Controlla l'URL di base e l'ID del modello.",
            429: " Il server ha limitato la richiesta.",
        }.get(status, "")
        raise EndpointError(f"Risposta HTTP {status} dal server API.{hint}")


def _token_limit(value: object, maximum: int) -> int | None:
    return value if type(value) is int and 0 < value <= maximum else None


def _catalog_model(item: dict, protocol: str, openrouter: bool) -> CatalogModel | None:
    label = None
    caps = ModelOverrides()
    if protocol == "gemini":
        name, methods = item.get("name"), item.get("supportedGenerationMethods")
        if not isinstance(name, str) or not isinstance(methods, list) or "generateContent" not in methods:
            return None
        mid = name.removeprefix("models/")
        if not _gemini_model(mid):
            return None
        label = item.get("displayName")
        caps.context_tokens = _token_limit(item.get("inputTokenLimit"), 10_000_000)
        caps.max_output_tokens = _token_limit(item.get("outputTokenLimit"), 1_000_000)
    else:
        mid = (item.get("model") or item.get("name")) if protocol == "ollama" else item.get("id")
        if protocol == "anthropic":
            label = item.get("display_name")
            caps.context_tokens = _token_limit(item.get("max_input_tokens"), 10_000_000)
            caps.max_output_tokens = _token_limit(item.get("max_tokens"), 1_000_000)
            reported = item.get("capabilities")
            image = reported.get("image_input") if isinstance(reported, dict) else None
            if isinstance(image, dict) and isinstance(image.get("supported"), bool):
                caps.vision = image["supported"]
        elif openrouter:
            label = item.get("name")
            top = item.get("top_provider")
            caps.context_tokens = _token_limit(item.get("context_length"), 10_000_000)
            caps.max_output_tokens = _token_limit(top.get("max_completion_tokens"), 1_000_000) if isinstance(top, dict) else None
            architecture = item.get("architecture")
            modalities = architecture.get("input_modalities") if isinstance(architecture, dict) else None
            if isinstance(modalities, list) and modalities:
                caps.vision = "image" in modalities
            parameters = item.get("supported_parameters")
            if isinstance(parameters, list) and parameters:
                caps.tools = "tools" in parameters
    if not isinstance(mid, str) or not 0 < len(mid.strip()) <= 300 or any(c in mid for c in "\r\n"):
        return None
    label = " ".join(label.split())[:128] if isinstance(label, str) else None
    return CatalogModel(id=mid.strip(), label=label or None, profile=caps)


async def _ollama_catalog(http: httpx.AsyncClient, base_url: str) -> list[CatalogModel]:
    response = await http.get(f"{base_url}/tags")
    _check(response)
    items = response.json()["models"]
    if not isinstance(items, list):
        raise TypeError
    found = {}
    for item in items:
        if isinstance(item, dict) and (model := _catalog_model(item, "ollama", False)):
            found.setdefault(model.id, model)
        if len(found) == 1000:
            break
    capacity = asyncio.Semaphore(6)

    async def describe(model: CatalogModel) -> None:
        try:
            async with capacity:
                reply = await http.post(f"{base_url}/show", json={"model": model.id}, timeout=3)
                _check(reply)
                details = reply.json()
        except (EndpointError, httpx.RequestError, ValueError):
            return
        if not isinstance(details, dict):
            return
        capabilities = details.get("capabilities")
        if isinstance(capabilities, list) and capabilities:
            if "completion" not in capabilities and "embedding" in capabilities:
                del found[model.id]
                return
            model.profile.tools = "tools" in capabilities
            model.profile.vision = "vision" in capabilities
        parameters = details.get("parameters")
        if isinstance(parameters, str):
            for name, _, value in (line.strip().partition(" ") for line in parameters.replace("\t", " ").splitlines()):
                value = value.strip()
                if name in {"num_ctx", "num_predict"} and re.fullmatch(r"[0-9]{1,8}", value):
                    if name == "num_ctx":
                        model.profile.context_tokens = _token_limit(int(value), 10_000_000)
                    else:
                        model.profile.max_output_tokens = _token_limit(int(value), 1_000_000)
        thinking = details.get("thinking")
        values = thinking.get("values") if isinstance(thinking, dict) else None
        if isinstance(values, list):
            accepted = [value for value in values[:16] if isinstance(value, bool) or
                        (isinstance(value, str) and value.strip() and len(value) <= 80)]
            model.profile.thinking_values = list(dict.fromkeys(accepted)) or None

    try:
        async with asyncio.timeout(10):
            await asyncio.gather(*(describe(model) for model in tuple(found.values())))
    except TimeoutError:
        pass
    return [found[key] for key in sorted(found)]


async def discover_catalog(endpoint: EndpointConfig) -> list[CatalogModel]:
    url = httpx.URL(endpoint.base_url)
    openrouter = url.host == "openrouter.ai" and url.path.rstrip("/") == "/api/v1"
    try:
        async with client(endpoint, 15) as http:
            if endpoint.protocol == "ollama":
                return await _ollama_catalog(http, endpoint.base_url)
            found: dict[str, CatalogModel] = {}
            params: dict[str, str] = {}
            for _ in range(20):
                r = await http.get(f"{endpoint.base_url}/models", params=params)
                _check(r)
                data = r.json()
                items = data["models"] if endpoint.protocol == "gemini" else data["data"]
                if not isinstance(items, list):
                    raise TypeError
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    model = _catalog_model(item, endpoint.protocol, openrouter)
                    if model:
                        found.setdefault(model.id, model)
                if len(found) >= 1000:
                    break
                if endpoint.protocol == "gemini" and (cursor := data.get("nextPageToken")):
                    following = {"pageToken": cursor}
                elif endpoint.protocol == "anthropic" and data.get("has_more") and (cursor := data.get("last_id")):
                    following = {"after_id": cursor}
                else:
                    break
                if following == params:
                    break
                params = following
    except httpx.RequestError as e:
        raise EndpointError("Impossibile raggiungere il server API.") from e
    except (ValueError, KeyError, TypeError) as e:
        raise EndpointError("Il server non restituisce un catalogo modelli compatibile.") from e
    return [found[key] for key in sorted(found)[:1000]]


async def discover(endpoint: EndpointConfig) -> list[str]:
    return [item.id for item in await discover_catalog(endpoint)]


def _generation_request(endpoint: Endpoint, payload: dict, output: int) -> tuple[str, dict]:
    if endpoint.protocol == "openai" and output:
        payload = {key: value for key, value in payload.items() if key not in ("max_tokens", "max_completion_tokens")}
        payload[endpoint.output_token_parameter] = output
    if endpoint.protocol == "ollama":
        caps = endpoint.capabilities(payload["model"])
        payload = {**payload, "ollama_context": caps.context_tokens}
        if "think" in payload:
            think = payload["think"]
            if not isinstance(think, (bool, str)) or think not in (caps.thinking_values or []):
                del payload["think"]
    return native_protocols.request(endpoint.protocol, endpoint.base_url, payload, output)


async def _events(response: httpx.Response) -> AsyncIterator[dict | None]:
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            yield None
            return
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError as e:
            raise EndpointError("Evento di streaming non valido dal server API.") from e
        if not isinstance(chunk, dict) or chunk.get("error") or chunk.get("type") == "error":
            raise EndpointError("Errore di streaming dal server API.")
        yield chunk


async def _native_events(endpoint: Endpoint, response: httpx.Response) -> AsyncIterator[dict]:
    async def objects():
        async for chunk in _events(response):
            if chunk is not None:
                yield chunk
    decoder = native_protocols.anthropic_events if endpoint.protocol == "anthropic" else native_protocols.gemini_events
    async with aclosing(decoder(objects())) as decoded:
        async for chunk in decoded:
            yield chunk


async def _ollama_objects(response: httpx.Response) -> AsyncIterator[dict]:
    async for line in response.aiter_lines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise EndpointError("Evento di streaming non valido da Ollama.") from e
        if not isinstance(obj, dict) or obj.get("error"):
            raise EndpointError("Errore di streaming da Ollama.")
        yield obj


async def stream(endpoint: Endpoint, payload: dict, *, max_output_tokens: int | None = None) -> AsyncIterator[dict]:
    try:
        caps = endpoint.capabilities(payload["model"])
        limit = caps.max_output_tokens
        if max_output_tokens is not None:
            limit = min(limit or max_output_tokens, max_output_tokens)
        url, body = _generation_request(endpoint, payload, limit)
        async with client(endpoint, httpx.Timeout(30, read=900)) as http:
            async with http.stream("POST", url, json=body) as r:
                _check(r)
                if endpoint.protocol == "ollama":
                    if r.headers.get("content-type", "").split(";", 1)[0].strip().lower() not in {
                        "application/x-ndjson", "application/ndjson",
                    }:
                        raise EndpointError("Ollama non restituisce uno stream NDJSON.")
                    async with aclosing(native_protocols.ollama_events(_ollama_objects(r))) as events:
                        async for chunk in events:
                            yield chunk
                    return
                if "text/event-stream" not in r.headers.get("content-type", "").lower():
                    raise EndpointError("Il server API non restituisce uno stream SSE.")
                if endpoint.protocol != "openai":
                    async with aclosing(_native_events(endpoint, r)) as events:
                        async for chunk in events:
                            yield chunk
                    return
                finished = False
                async for chunk in _events(r):
                    if chunk is None:
                        return
                    if any(choice.get("finish_reason") for choice in chunk.get("choices") or []):
                        finished = True
                    yield chunk
                if not finished:
                    raise EndpointError("Lo stream del server API si è chiuso prima del completamento.")
    except httpx.RequestError as e:
        raise EndpointError("Connessione al server API interrotta o non disponibile.") from e
    except (KeyError, TypeError, AttributeError) as e:
        raise EndpointError("Risposta di streaming incompatibile con il protocollo selezionato.") from e


async def summarize(endpoint: Endpoint, model: str, prompt: str, *, instructions: str = "", max_tokens: int = 900) -> str:
    try:
        messages = [{"role": "system", "content": instructions}] if instructions else []
        messages.append({"role": "user", "content": prompt})
        caps = endpoint.capabilities(model)
        limit = min(caps.max_output_tokens or max_tokens, max_tokens)
        url, body = _generation_request(endpoint, {"model": model, "stream": False, "messages": messages}, limit)
        async with client(endpoint, 600) as http:
            r = await http.post(url, json=body)
            _check(r)
            return native_protocols.summary(endpoint.protocol, r.json())
    except httpx.RequestError as e:
        raise EndpointError("Impossibile raggiungere il server API per la compattazione.") from e
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        raise EndpointError("Il server API ha restituito un riassunto non valido.") from e
