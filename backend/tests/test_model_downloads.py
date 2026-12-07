import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from lumen import db, models_hub
from lumen.model_downloads import Downloads

REVISION = "1" * 40
REPO = "catalogo/modello"


class Body(httpx.AsyncByteStream):
    def __init__(self, chunks, *, wait=None):
        self.chunks, self.wait = chunks, wait

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.wait:
            self.wait.set()
            await asyncio.Future()


class ModelDownloads(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", self.root / "download.db"))
        db.init()
        self.addCleanup(self.close_db)

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    @staticmethod
    def head(body):
        return httpx.Response(200, headers={"content-length": str(len(body)),
                                             "etag": '"' + hashlib.sha256(body).hexdigest() + '"'})

    async def test_pause_survives_restart_and_full_response_replaces_partial_bytes(self):
        body = b"GGUF-model-data" * 256
        ready = asyncio.Event()
        requests = []

        async def handler(request):
            if request.url.path.endswith("/revision/main"):
                return httpx.Response(200, json={"sha": REVISION})
            self.assertIn(f"/resolve/{REVISION}/", request.url.path)
            if request.method == "HEAD":
                return self.head(body)
            requests.append(request.headers.get("Range"))
            if len(requests) == 1:
                return httpx.Response(200, stream=Body([body[:512]], wait=ready))
            return httpx.Response(200, stream=Body([body]))

        transport = httpx.MockTransport(handler)
        downloader = Downloads(data_dir=self.root, transport=transport)
        job = downloader.start(REPO, ["Q4/modello.gguf"])
        await asyncio.wait_for(ready.wait(), timeout=3)
        await downloader.close()
        stage, = (self.root / "hub-partials").glob("*.part")
        self.assertEqual(stage.read_bytes(), body[:512])
        self.assertFalse((Path(job["dest"]) / job["files"][0]).exists())

        reopened = Downloads(data_dir=self.root, transport=transport)
        reopened.restore()
        self.assertEqual(reopened.list()[0]["status"], "paused")
        self.assertEqual(reopened.list()[0]["revision"], REVISION)
        reopened.resume(job["id"])
        await asyncio.wait_for(reopened.tasks[job["id"]], timeout=3)
        self.assertEqual(requests, [None, "bytes=512-"])
        complete = reopened.list()[0]
        self.assertEqual((complete["status"], complete["done"]), ("done", len(body)))
        self.assertEqual((Path(complete["dest"]) / "Q4/modello.gguf").read_bytes(), body)

    async def test_invalid_ranges_and_bad_hashes_stay_out_of_the_model_catalog(self):
        body = b"GGUF 1234567890"
        count = 0

        async def handler(request):
            nonlocal count
            if request.url.path.endswith("/revision/main"):
                return httpx.Response(200, json={"sha": REVISION})
            if request.method == "HEAD":
                return self.head(body)
            count += 1
            if count == 1:
                return httpx.Response(206, headers={"content-range": f"bytes 1-3/{len(body)}"},
                                      stream=Body([body[:3]]))
            content = body[:-1] + b"!" if count == 2 else body
            return httpx.Response(200, stream=Body([content]))

        downloader = Downloads(data_dir=self.root, transport=httpx.MockTransport(handler))
        job = downloader.start(REPO, ["modello.gguf"])
        await asyncio.wait_for(downloader.tasks[job["id"]], timeout=3)
        target = Path(job["dest"]) / "modello.gguf"
        self.assertFalse(target.exists())
        self.assertIn("intervallo", job["error"])
        downloader.resume(job["id"])
        await asyncio.wait_for(downloader.tasks[job["id"]], timeout=3)
        self.assertIn("Verifica", job["error"])
        self.assertFalse(target.exists())
        downloader.resume(job["id"])
        await asyncio.wait_for(downloader.tasks[job["id"]], timeout=3)
        self.assertEqual(job["status"], "done")
        self.assertEqual(target.read_bytes(), body)

    async def test_concurrent_jobs_keep_subfolders_and_download_shared_projection_once(self):
        payloads = {"A/pesi.gguf": b"GGUF modello A", "B/pesi.gguf": b"GGUF modello B", "mmproj.gguf": b"GGUF proiezione"}
        requests = []

        async def handler(request):
            if request.url.path.endswith("/revision/main"):
                return httpx.Response(200, json={"sha": REVISION})
            name = request.url.path.split(f"/resolve/{REVISION}/")[1]
            body = payloads[name]
            if request.method == "HEAD":
                return self.head(body)
            requests.append(name)
            return httpx.Response(200, stream=Body([body]))

        downloader = Downloads(data_dir=self.root, transport=httpx.MockTransport(handler))
        with self.assertRaises(ValueError):
            downloader.start(REPO, ["../estraneo.gguf"])
        with self.assertRaises(ValueError):
            downloader.start(REPO, ["A.gguf", "a.gguf"])
        a = downloader.start(REPO, ["A/pesi.gguf", "mmproj.gguf"])
        b = downloader.start(REPO, ["B/pesi.gguf", "mmproj.gguf"])
        await asyncio.wait_for(asyncio.gather(downloader.tasks[a["id"]], downloader.tasks[b["id"]]), timeout=3)
        self.assertEqual((a["status"], b["status"]), ("done", "done"))
        self.assertEqual(requests.count("mmproj.gguf"), 1)
        for filepath, body in payloads.items():
            self.assertEqual((Path(a["dest"]) / filepath).read_bytes(), body)

    async def test_hub_catalog_fetches_remaining_pages_and_keeps_shard_groups_separate(self):
        def file(path):
            return {"type": "file", "path": path, "size": 20}

        def handler(request):
            if request.url.path.endswith("README.md"):
                return httpx.Response(200, text="Scheda")
            if "cursor" in request.url.params:
                return httpx.Response(200, json=[file("Q4/Orion-Q4_K_M-00002-of-00002.gguf"), file("mmproj-F16.gguf")])
            return httpx.Response(200, headers={"link": f'<https://huggingface.co/api/models/{REPO}/tree/main?cursor=2>; rel="next"'},
                                  json=[file("Q4/Orion-Q4_K_M-00001-of-00002.gguf"), file("Q4/Orion-Q4_K_M-00002-of-00003.gguf")])

        factory = httpx.AsyncClient
        with (patch.object(models_hub.httpx, "AsyncClient",
                           side_effect=lambda **kw: factory(transport=httpx.MockTransport(handler), **kw)),
              patch.object(models_hub, "fit_label", return_value={"level": "gpu", "label": "GPU"})):
            listed = await models_hub.hf_files(REPO)
        by_count = {variant["expected_parts"]: variant for variant in listed["variants"]}
        self.assertEqual(by_count[2]["missing_parts"], [])
        self.assertEqual(by_count[3]["missing_parts"], [1, 3])
        self.assertEqual(by_count[2]["projector"], "mmproj-F16.gguf")
