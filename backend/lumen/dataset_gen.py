"""Genera esempi di addestramento con il modello locale caricato (come le Data Recipes di Unsloth Studio).

Il modello risponde con coppie semplici {"user", "assistant"} (più un eventuale "system"); qui le
validiamo e le convertiamo nel formato del dataset scelto, così un modello piccolo sbaglia meno.
"""
from __future__ import annotations

import json
import re

import httpx

from . import finetune
from .engines import manager

MAX_BATCH = 8
MAX_BRIEF = 4000

SYSTEM = (
    "Generi esempi per addestrare un modello linguistico. Rispondi SOLO con un array JSON, senza testo prima o dopo. "
    'Ogni elemento è un oggetto {"user": "...", "assistant": "..."} (aggiungi "system" solo se richiesto). '
    "Gli esempi devono essere vari, realistici, diversi tra loro e da quelli già presenti; le risposte complete e corrette, "
    "nello stile richiesto. Scrivi nella lingua della descrizione."
)


def _pair(row) -> dict | None:
    """Riduce un esempio esistente a {system?, user, assistant}, per mostrarlo al modello come stile."""
    fmt = finetune.guess_format(row)
    if fmt in ("chatml", "sharegpt"):
        msgs = row["messages"] if fmt == "chatml" else row["conversations"]
        role = "role" if fmt == "chatml" else "from"
        text = "content" if fmt == "chatml" else "value"
        pick = lambda names: next((str(m.get(text, "")) for m in msgs if isinstance(m, dict) and m.get(role) in names), "")
        out = {"user": pick(("user", "human")), "assistant": pick(("assistant", "gpt"))}
        system = pick(("system",))
        return {**({"system": system} if system else {}), **out} if out["user"] else None
    if fmt == "alpaca":
        user = str(row.get("instruction", "")) + (f"\n\n{row['input']}" if row.get("input") else "")
        return {"user": user, "assistant": str(row.get("output", ""))}
    return None


def build_prompt(brief: str, count: int, samples: list, system: str = "") -> str:
    parts = [f"Descrizione del dataset:\n{brief.strip()[:MAX_BRIEF]}", f"\nGenera esattamente {count} esempi nuovi."]
    if system:
        parts.append(f'Ogni esempio deve avere "system": {json.dumps(system, ensure_ascii=False)}.')
    pairs = [p for p in (_pair(r) for r in samples) if p]
    if pairs:
        shown = json.dumps(pairs[:3], ensure_ascii=False)[:3000]
        parts.append(f"\nEsempi già presenti, da imitare nello stile ma da NON ripetere:\n{shown}")
        others = [p["user"][:100] for p in pairs[3:40]]
        if others:
            parts.append("Altre domande già presenti (evitale):\n" + "\n".join(f"- {o}" for o in others))
    return "\n".join(parts)


def parse(content: str) -> list[dict]:
    """Estrae l'array JSON dalla risposta e tiene solo le coppie valide."""
    text = re.sub(r"<think>.*?</think>", "", content or "", flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        raise finetune.FinetuneError("Il modello non ha restituito un elenco JSON di esempi. Riprova o usa un modello più grande.")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as e:
        raise finetune.FinetuneError(f"Il modello ha restituito JSON non valido ({e.msg}). Riprova.") from e
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        user, assistant = item.get("user") or item.get("domanda"), item.get("assistant") or item.get("risposta")
        if isinstance(user, str) and isinstance(assistant, str) and user.strip() and assistant.strip():
            pair = {"user": user.strip(), "assistant": assistant.strip()}
            if isinstance(item.get("system"), str) and item["system"].strip():
                pair["system"] = item["system"].strip()
            out.append(pair)
    if not out:
        raise finetune.FinetuneError("Nessun esempio valido nella risposta del modello. Riprova.")
    return out


def convert(pair: dict, fmt: str) -> dict:
    system = pair.get("system")
    if fmt == "sharegpt":
        conv = ([{"from": "system", "value": system}] if system else []) + [
            {"from": "human", "value": pair["user"]}, {"from": "gpt", "value": pair["assistant"]}]
        return {"conversations": conv}
    if fmt == "alpaca":
        return {"instruction": pair["user"], "input": "", "output": pair["assistant"]}
    if fmt == "text":
        return {"text": pair["assistant"]}
    msgs = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": pair["user"]}, {"role": "assistant", "content": pair["assistant"]}]
    return {"messages": msgs}


async def generate(name: str, brief: str, count: int = 5, system: str = "", temperature: float = 0.9) -> dict:
    if not brief.strip():
        raise finetune.FinetuneError("Descrivi che esempi vuoi generare.")
    count = max(1, min(int(count), MAX_BATCH))
    page = finetune.read_rows(name, 0, 200)
    fmt = page["format"] if page["total"] else "chatml"
    if fmt == "raw":
        raise finetune.FinetuneError("Il formato di questo dataset non è riconosciuto: la generazione funziona con chat, ShareGPT, istruzione/risposta o testo.")
    samples = [r["data"] for r in page["rows"]][-40:]
    async with manager.borrow_ready() as state:
        if not state:
            raise finetune.FinetuneError("Carica un modello locale per generare gli esempi.")
        async with httpx.AsyncClient(timeout=900) as c:
            for attempt in range(2):  # i modelli piccoli ogni tanto sbagliano il JSON: un secondo tentativo basta quasi sempre
                r = await c.post(f"{manager.base_url()}/chat/completions", json={
                    "model": state.get("served_id") or "local", "stream": False, "temperature": float(temperature),
                    "max_tokens": min(900 * count, 12000),
                    "messages": [{"role": "system", "content": SYSTEM},
                                 {"role": "user", "content": build_prompt(brief, count, samples, system.strip())}],
                    "chat_template_kwargs": {"enable_thinking": False},
                })
                r.raise_for_status()
                try:
                    pairs = parse(r.json()["choices"][0]["message"].get("content", ""))
                    break
                except finetune.FinetuneError:
                    if attempt:
                        raise
    rows = [convert(p, fmt) for p in pairs[:count]]
    res = finetune.edit_rows(name, {"append": rows})
    return {**res, "added": len(rows), "format": fmt}
