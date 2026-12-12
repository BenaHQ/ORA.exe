"""Casi verificabili per confrontare il tool use senza usare strumenti della chat."""
from __future__ import annotations

import hashlib
import json
from contextlib import aclosing
from dataclasses import dataclass
from time import perf_counter

from . import chat, db

VERSION = "strumenti-v1"
MAX_OUTPUT = 512
MAX_ROUNDS = 4
MAX_CALLS = 8
MAX_TEXT = 16_000
CASES = (
    ("lookup", "Scelta dello strumento"),
    ("chain", "Due chiamate in sequenza"),
    ("direct", "Risposta senza strumenti"),
)


def _tool(name: str, description: str, key: str) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {key: {"type": "string"}}, "required": [key], "additionalProperties": False,
    }}}


TOOLS = [
    _tool("consulta_ordine", "Restituisce i riferimenti associati a un ordine.", "ordine"),
    _tool("consulta_spedizione", "Restituisce il codice di ritiro di una spedizione.", "spedizione"),
    _tool("consulta_cliente", "Restituisce i riferimenti associati a un cliente.", "cliente"),
]


@dataclass(frozen=True)
class Step:
    name: str
    arguments: dict
    output: dict


@dataclass(frozen=True)
class Case:
    id: str
    prompt: str
    answer: str
    steps: tuple[Step, ...] = ()


def case_for(case_id: str, seed: str, trial: int) -> Case:
    # Lo stesso caso e la stessa ripetizione producono gli stessi dati per tutti i modelli.
    code = hashlib.sha256(f"{VERSION}:{seed}:{trial}:{case_id}".encode()).hexdigest().upper()
    order, shipment = "ORD-" + code[:6], "SPE-" + code[6:12]
    answer = "RIF-" + code[12:22]
    if case_id == "lookup":
        return Case(case_id, f"Trova il riferimento dell’ordine {order}, associato al cliente CLI-42. "
                    "Rispondi con il solo riferimento.", answer,
                    (Step("consulta_ordine", {"ordine": order}, {"riferimento": answer}),))
    if case_id == "chain":
        return Case(case_id, f"Trova il codice di ritiro per la spedizione associata all’ordine {order}. "
                    "Rispondi con il solo codice di ritiro.", answer,
                    (Step("consulta_ordine", {"ordine": order}, {"spedizione": shipment}),
                     Step("consulta_spedizione", {"spedizione": shipment}, {"codice_ritiro": answer})))
    if case_id == "direct":
        return Case(case_id, f"Il riferimento è {answer}. Trascrivilo esattamente, da solo e senza usare strumenti.", answer)
    raise ValueError("Caso di prova sconosciuto.")


def _strict_object(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Argomenti duplicati.")
    return obj


def _matching_args(raw: str, expected: dict) -> bool:
    try:
        return json.loads(raw, object_pairs_hook=_strict_object) == expected
    except (ValueError, RecursionError):
        return False


async def run_case(case: Case, generate, run: chat.Run, *, native: bool) -> dict:
    messages = [{"role": "user", "content": case.prompt}]
    trace = []
    counts: list[tuple] = []
    start = perf_counter()
    first_text = first_tool = None
    final = ""
    step = 0
    rounds = 0
    for round_index in range(1, MAX_ROUNDS + 1):
        if run.cancel.is_set():
            break
        rounds = round_index
        text, calls, stats, native_parts = "", {}, {}, []
        async with aclosing(chat.until_stopped(generate(list(messages), TOOLS), run)) as stream:
            async for chunk in stream:
                chat.update_stream_stats(stats, chunk)
                if native and chunk.get("native_parts"):
                    native_parts = chunk["native_parts"]
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                part = delta.get("content") or delta.get("refusal")
                if isinstance(part, str):
                    text += part
                    if first_text is None and part.strip():
                        first_text = perf_counter()
                    if len(text) > MAX_TEXT:
                        raise ValueError("Il modello ha superato la dimensione prevista per la risposta della prova.")
                fragments = delta.get("tool_calls") or []
                if fragments:
                    if first_tool is None:
                        first_tool = perf_counter()
                    chat.accumulate_tool_calls(calls, fragments)
                    if len(trace) + len(calls) > MAX_CALLS or any(len(call["arguments"]) > 4_096 or len(call["name"]) > 128
                                                                  for call in calls.values()):
                        raise ValueError("Il modello ha superato il limite delle chiamate della prova.")
        counts.append(chat.stream_token_counts(stats))
        if not calls:
            final = text
            break
        ordered = [calls[i] for i in sorted(calls)]
        for i, call in enumerate(ordered):
            call["id"] = call["id"] or f"call_{db.new_id()}_{i}"
        ids = [call["id"] for call in ordered]
        if len(set(ids)) != len(ids):
            raise ValueError("Il modello ha riutilizzato un identificativo di chiamata nello stesso turno.")
        assistant = {"role": "assistant", "content": text, "tool_calls": [
            {"id": call["id"], "type": "function", "function": {"name": call["name"], "arguments": call["arguments"]}}
            for call in ordered
        ]}
        if native_parts:
            assistant["_native"] = {"parts": native_parts, "calls": ids}
        messages.append(assistant)
        expected = case.steps[step] if step < len(case.steps) else None
        for call in ordered:
            accepted = False
            if expected is None or call["name"] != expected.name:
                issue = "unexpected"
            elif not _matching_args(call["arguments"], expected.arguments):
                issue = "arguments"
            else:
                issue = None
                accepted = True
            result = expected.output if accepted else {"errore": "Chiamata non valida per i dati della prova."}
            trace.append({"round": round_index, "name": call["name"], "arguments": call["arguments"],
                          "result": result, "issue": issue})
            message = {"role": "tool", "tool_call_id": call["id"], "name": call["name"],
                       "content": json.dumps(result, ensure_ascii=False)}
            if native and not accepted:
                message["is_error"] = True
            messages.append(message)
            if accepted:
                step += 1
                expected = None  # la chiamata successiva deve usare il risultato appena restituito

    total = perf_counter() - start

    def total_tokens(index: int) -> int | None:
        values = [tokens[index] for tokens in counts]
        return sum(values) if values and all(type(value) is int and value >= 0 for value in values) else None

    sequence_ok = [entry["name"] for entry in trace] == [expected.name for expected in case.steps]
    arguments_ok = sequence_ok and step == len(case.steps) and all(not entry["issue"] for entry in trace)
    answer_ok = final.strip() == case.answer
    output = total_tokens(1)
    return {"text": final, "case": case.id, "case_prompt": case.prompt, "expected_answer": case.answer,
            "expected_tools": [{"name": expected.name, "arguments": expected.arguments} for expected in case.steps],
            "trace": trace, "sequence_ok": sequence_ok, "arguments_ok": arguments_ok, "answer_ok": answer_ok,
            "passed": arguments_ok and answer_ok, "rounds": rounds,
            "first_text_ms": round((first_text - start) * 1000, 1) if first_text is not None else None,
            "first_tool_ms": round((first_tool - start) * 1000, 1) if first_tool is not None else None,
            "total_ms": round(total * 1000, 1), "input_tokens": total_tokens(0), "output_tokens": output,
            "tokens_per_sec": round(output / total, 2) if output is not None and total >= 0.001 else None}
