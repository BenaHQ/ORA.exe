"""Traduzione dei messaggi e degli stream nativi Anthropic e Gemini."""
from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

from . import db


class ProtocolError(RuntimeError):
    pass


_INLINE_IMAGE = re.compile(r"data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=\r\n]+)", re.I)


def _content(msg: dict, protocol: str) -> list[dict]:
    raw = msg.get("content") or ""
    entries = raw if isinstance(raw, list) else [{"type": "text", "text": raw}]
    parts = []
    for entry in entries:
        if entry.get("type") == "text" and entry.get("text", "").strip():
            parts.append({"type": "text", "text": entry["text"]} if protocol == "anthropic" else {"text": entry["text"]})
        elif entry.get("type") == "image_url":
            match = _INLINE_IMAGE.fullmatch(entry["image_url"]["url"])
            if not match:
                raise ProtocolError("Usa immagini PNG, JPEG, GIF o WebP allegate alla chat per questo modello.")
            mime, data = match.groups()
            if protocol == "anthropic":
                parts.append({"type": "image", "source": {"type": "base64", "media_type": mime.lower(), "data": data}})
            else:
                parts.append({"inlineData": {"mimeType": mime.lower(), "data": data}})
    return parts


def _native_calls(parts: list[dict], protocol: str) -> list[dict]:
    if protocol == "anthropic":
        return [part for part in parts if part.get("type") == "tool_use"]
    return [part["functionCall"] for part in parts if isinstance(part.get("functionCall"), dict)]


def _conversation(messages: list[dict], protocol: str) -> tuple[str, list[dict]]:
    system = []
    out: list[dict] = []
    model_role = "assistant" if protocol == "anthropic" else "model"
    key = "content" if protocol == "anthropic" else "parts"
    calls: dict[str, dict] = {}

    def append(role: str, parts: list[dict]) -> None:
        if not parts:
            return
        if out and out[-1]["role"] == role:
            out[-1][key].extend(parts)
        else:
            out.append({"role": role, key: list(parts)})

    for msg in messages:
        role = msg["role"]
        if role == "system":
            system.append(msg["content"])
        elif role == "user":
            append("user", _content(msg, protocol))
        elif role == "assistant":
            wire = msg.get("_native") or {}
            parts = wire.get("parts") or []
            raw_calls = _native_calls(parts, protocol)
            ids = [tool["id"] for tool in msg.get("tool_calls", [])]
            calls.clear()
            if parts and wire.get("calls") == ids and len(raw_calls) == len(ids):
                calls.update(zip(ids, raw_calls))
                append(model_role, parts)
            else:
                append(model_role, _content(msg, protocol))
        elif role == "tool":
            call = calls.get(msg["tool_call_id"])
            text = msg.get("content") or "Nessun output."
            if call and protocol == "anthropic":
                append("user", [{"type": "tool_result", "tool_use_id": call["id"], "content": text,
                                 **({"is_error": True} if msg.get("is_error") else {})}])
            elif call:
                status = "error" if msg.get("is_error") else "output"
                result: dict[str, Any] = {"name": call["name"], "response": {status: text}}
                if call.get("id"):
                    result["id"] = call["id"]
                append("user", [{"functionResponse": result}])
            else:
                name = msg.get("name") or "strumento"
                append(model_role, _content({"content": f"[Risultato precedente di {name}]\n{text}"}, protocol))
    # Un turno interrotto può lasciare anche più messaggi utente consecutivi.
    # I provider nativi completano un turno utente e non accettano il prefill del modello.
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", key: _content({"content": "[Inizio della cronologia disponibile.]"}, protocol)})
    if not out or out[-1]["role"] != "user":
        append("user", _content({"content": "Continua la conversazione."}, protocol))
    return "\n\n".join(system), out


def request(protocol: str, base_url: str, payload: dict, max_tokens: int) -> tuple[str, dict]:
    model = payload["model"]
    stream = payload.get("stream", False)
    if protocol == "openai":
        return f"{base_url}/chat/completions", payload
    system, messages = _conversation(payload["messages"], protocol)
    tools = [spec["function"] for spec in payload.get("tools") or []]
    if protocol == "anthropic":
        body = {"model": model, "messages": messages, "max_tokens": max_tokens or 4096, "stream": stream}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [{"name": t["name"], "description": t.get("description", ""),
                              "input_schema": t["parameters"]} for t in tools]
        return f"{base_url}/messages", body
    model = quote(model.removeprefix("models/"), safe="")
    method = "streamGenerateContent?alt=sse" if stream else "generateContent"
    body = {"contents": messages}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if max_tokens:
        body["generationConfig"] = {"maxOutputTokens": max_tokens}
    if tools:
        body["tools"] = [{"functionDeclarations": [{"name": t["name"], "description": t.get("description", ""),
                                                    "parametersJsonSchema": t["parameters"]} for t in tools]}]
    return f"{base_url}/models/{model}:{method}", body


def summary(protocol: str, data: dict) -> str:
    if protocol == "anthropic":
        content = data["content"]
        return "".join(p["text"] for p in content if p.get("type") == "text").strip()
    if protocol == "gemini":
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    return (data["choices"][0]["message"]["content"] or "").strip()


def _delta(**parts) -> dict:
    return {"choices": [{"delta": parts}]}


def _tool(index: int, tool_id: str, name: str, args: dict) -> dict:
    return _delta(tool_calls=[{"index": index, "id": tool_id,
                               "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}])


async def anthropic_events(events: AsyncIterator[dict]) -> AsyncIterator[dict]:
    blocks: dict[int, dict] = {}
    tool_args: dict[int, list[str]] = {}
    closed: set[int] = set()
    usage: dict[str, int] = {}
    complete = False
    reason = ""
    async for event in events:
        kind = event.get("type")
        if kind == "message_start":
            tokens = (event.get("message") or {}).get("usage") or {}
            values = [tokens.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
            if any(isinstance(v, int) for v in values):
                usage["prompt_tokens"] = sum(v for v in values if isinstance(v, int))
        elif kind == "content_block_start":
            index = event["index"]
            block = event["content_block"].copy()
            if block["type"] not in ("text", "tool_use", "thinking", "redacted_thinking"):
                continue
            blocks[index] = block
            if block.get("text"):
                yield _delta(content=block["text"])
            if block.get("thinking"):
                yield _delta(reasoning_content=block["thinking"])
        elif kind == "content_block_delta":
            index = event["index"]
            block = blocks.get(index)
            if block is None:
                continue
            d = event["delta"]
            if d["type"] == "text_delta":
                block["text"] = block.get("text", "") + d["text"]
                yield _delta(content=d["text"])
            elif d["type"] == "thinking_delta":
                block["thinking"] = block.get("thinking", "") + d["thinking"]
                yield _delta(reasoning_content=d["thinking"])
            elif d["type"] == "signature_delta":
                block["signature"] = block.get("signature", "") + d["signature"]
            elif d["type"] == "input_json_delta":
                tool_args.setdefault(index, []).append(d["partial_json"])
        elif kind == "content_block_stop":
            index = event["index"]
            block = blocks.get(index)
            closed.add(index)
            if block and block["type"] == "tool_use":
                parts = tool_args.pop(index, [])
                if parts:
                    try:
                        block["input"] = json.loads("".join(parts))
                    except json.JSONDecodeError as e:
                        raise ProtocolError("Anthropic ha restituito argomenti incompleti per uno strumento.") from e
                if not isinstance(block.get("input"), dict):
                    raise ProtocolError("Argomenti dello strumento Anthropic non validi.")
        elif kind == "message_delta":
            reason = (event.get("delta") or {}).get("stop_reason") or reason
            tokens = (event.get("usage") or {}).get("output_tokens")
            if isinstance(tokens, int):
                usage["completion_tokens"] = tokens
        elif kind == "message_stop":
            complete = True
            break
    if not complete or tool_args or set(blocks) - closed:
        raise ProtocolError("Lo stream Anthropic si è chiuso prima del completamento.")
    if reason == "tool_use":
        for index, block in sorted(blocks.items()):
            if block["type"] == "tool_use":
                yield _tool(index, block["id"], block["name"], block["input"])
    yield {"native_parts": [b for _, b in sorted(blocks.items())], "usage": usage}


def _add_gemini_part(parts: list[dict], part: dict) -> None:
    # Le parti firmate mantengono posizione e contenuto originali.
    last = parts[-1] if parts else {}
    if ("text" in part and "text" in last and "thoughtSignature" not in part and "thoughtSignature" not in last
            and {k: v for k, v in part.items() if k != "text"} == {k: v for k, v in last.items() if k != "text"}):
        last["text"] += part["text"]
    else:
        parts.append(part.copy())


async def gemini_events(events: AsyncIterator[dict]) -> AsyncIterator[dict]:
    parts: list[dict] = []
    usage: dict[str, int] = {}
    reason = ""
    async for event in events:
        feedback = event.get("promptFeedback") or {}
        if feedback.get("blockReason"):
            raise ProtocolError(f"Gemini ha bloccato la richiesta ({feedback['blockReason']}).")
        tokens = event.get("usageMetadata") or {}
        if isinstance(tokens.get("promptTokenCount"), int):
            usage["prompt_tokens"] = tokens["promptTokenCount"]
        visible = tokens.get("candidatesTokenCount") or 0
        thinking = tokens.get("thoughtsTokenCount") or 0
        if visible or thinking:
            usage["completion_tokens"] = visible + thinking
        candidates = event.get("candidates") or []
        if not candidates:
            continue
        candidate = candidates[0]
        reason = candidate.get("finishReason") or reason
        for part in (candidate.get("content") or {}).get("parts", []):
            if "text" in part or "functionCall" in part or "thoughtSignature" in part:
                _add_gemini_part(parts, part)
            if part.get("text"):
                yield _delta(**({"reasoning_content": part["text"]} if part.get("thought") else {"content": part["text"]}))
    if not reason:
        raise ProtocolError("Lo stream Gemini si è chiuso prima del completamento.")
    if reason not in ("STOP", "MAX_TOKENS"):
        raise ProtocolError(f"Gemini ha interrotto la risposta ({reason}).")
    if reason == "MAX_TOKENS" and not any(part.get("text") and not part.get("thought") for part in parts):
        raise ProtocolError("Gemini ha raggiunto il limite di token prima di produrre una risposta. Aumenta il limite nella connessione API.")
    if reason == "STOP":
        for index, part in enumerate(parts):
            call = part.get("functionCall")
            if call:
                args = call.get("args", {})
                if call.get("willContinue") or "partialArgs" in call or not isinstance(args, dict):
                    raise ProtocolError("Gemini ha restituito argomenti incompleti per uno strumento.")
                yield _tool(index, f"call_{db.new_id()}", call["name"], args)
    yield {"native_parts": parts, "usage": usage}
