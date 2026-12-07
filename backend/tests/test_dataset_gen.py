import asyncio
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx

from lumen import dataset_gen, finetune


class Parse(unittest.TestCase):
    def test_extracts_array_from_noise(self):
        content = '<think>bla</think>Ecco:\n```json\n[{"user": "Ciao", "assistant": "Salve"}, {"user": "", "assistant": "x"}, 3,' \
                  ' {"domanda": "D", "risposta": "R", "system": "Sii breve"}]\n```'
        self.assertEqual(dataset_gen.parse(content), [
            {"user": "Ciao", "assistant": "Salve"}, {"user": "D", "assistant": "R", "system": "Sii breve"}])

    def test_errors(self):
        with self.assertRaises(finetune.FinetuneError):
            dataset_gen.parse("non lo so")
        with self.assertRaises(finetune.FinetuneError):
            dataset_gen.parse("[{'user': 1}]")
        with self.assertRaises(finetune.FinetuneError):
            dataset_gen.parse('[{"user": "solo domanda"}]')

    def test_convert_formats(self):
        pair = {"user": "U", "assistant": "A", "system": "S"}
        self.assertEqual(dataset_gen.convert(pair, "chatml")["messages"][0], {"role": "system", "content": "S"})
        self.assertEqual(dataset_gen.convert(pair, "sharegpt")["conversations"][1], {"from": "human", "value": "U"})
        self.assertEqual(dataset_gen.convert(pair, "alpaca"), {"instruction": "U", "input": "", "output": "A"})
        self.assertEqual(dataset_gen.convert(pair, "text"), {"text": "A"})

    def test_prompt_uses_existing_rows(self):
        rows = [{"instruction": f"domanda {i}", "input": "", "output": "r"} for i in range(5)]
        prompt = dataset_gen.build_prompt("Matematica", 3, rows, "Rispondi in italiano")
        self.assertIn("esattamente 3", prompt)
        self.assertIn("domanda 0", prompt)
        self.assertIn("- domanda 4", prompt)
        self.assertIn("Rispondi in italiano", prompt)


class Generate(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(finetune, "DATASETS_DIR", self.data))
        (self.data / "d.jsonl").write_text(json.dumps({"instruction": "a", "input": "", "output": "b"}) + "\n", "utf-8")
        self.requests = []

        def handler(request):
            self.requests.append(json.loads(request.content))
            if getattr(self, "broken", 0):
                self.broken -= 1
                return httpx.Response(200, json={"choices": [{"message": {"content": "[{rotto"}}]})
            body = json.dumps([{"user": f"q{i}", "assistant": f"r{i}"} for i in range(4)])
            return httpx.Response(200, json={"choices": [{"message": {"content": body}}]})

        real = httpx.AsyncClient
        self.enterContext(patch.object(dataset_gen.httpx, "AsyncClient",
                                       lambda **kw: real(transport=httpx.MockTransport(handler), **kw)))
        self.enterContext(patch.object(dataset_gen.manager, "base_url", return_value="http://modello/v1"))

    def borrow(self, state):
        @asynccontextmanager
        async def fake():
            yield state
        return patch.object(dataset_gen.manager, "borrow_ready", fake)

    def test_appends_in_dataset_format(self):
        with self.borrow({"served_id": "m"}):
            res = asyncio.run(dataset_gen.generate("d.jsonl", "Domande di aritmetica", 3))
        self.assertEqual((res["added"], res["total"], res["format"]), (3, 4, "alpaca"))
        rows = finetune.read_rows("d.jsonl")["rows"]
        self.assertEqual(rows[3]["data"], {"instruction": "q2", "input": "", "output": "r2"})
        self.assertIn("aritmetica", self.requests[0]["messages"][1]["content"])

    def test_needs_model_and_brief(self):
        with self.borrow(None), self.assertRaisesRegex(finetune.FinetuneError, "Carica"):
            asyncio.run(dataset_gen.generate("d.jsonl", "x", 2))
        with self.assertRaises(finetune.FinetuneError):
            asyncio.run(dataset_gen.generate("d.jsonl", "  ", 2))

    def test_retries_once_on_bad_json(self):
        self.broken = 1
        with self.borrow({"served_id": "m"}):
            self.assertEqual(asyncio.run(dataset_gen.generate("d.jsonl", "x", 2))["added"], 2)
        self.assertEqual(len(self.requests), 2)
        self.broken = 2
        with self.borrow({"served_id": "m"}), self.assertRaises(finetune.FinetuneError):
            asyncio.run(dataset_gen.generate("d.jsonl", "x", 2))
