import asyncio
import hashlib
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from lumen import chat, config, db, main, remote_artifacts, remote_jobs, tools, turns, workspace


class RemoteJobs(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", self.data / "lumen.db"))
        self.enterContext(patch.object(config, "SETTINGS_PATH", self.data / "settings.json"))
        self.enterContext(patch.object(tools, "DATA_DIR", self.data))
        db.init()
        workspace.init()
        self.addCleanup(self.close_db)
        self.addAsyncCleanup(turns.shutdown)
        self.cid = (await main.create_chat({}))["id"]
        self.job_id = "1" * 32

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    async def wait_for_approval(self):
        for _ in range(100):
            job = remote_jobs.worker_status(self.job_id)
            if job.get("approval"):
                return job["approval"]
            if job["status"] == "error":
                self.fail(job)
            await asyncio.sleep(.025)
        self.fail("Approval did not arrive")

    async def test_worker_submits_once_and_keeps_remote_approval(self):
        calls = []

        async def model(payload, run):
            calls.append(payload["messages"][-1]["role"])
            names = {tool["function"]["name"] for tool in payload["tools"]}
            self.assertNotIn("run_python", names)
            if calls == ["user"]:
                yield {"choices": [{"delta": {"tool_calls": [
                    {"id": "test_write", "function": {"name": "write_file", "arguments": json.dumps({
                        "path": "prova.txt", "content": "scritto sul remoto",
                    })}},
                ]}}]}
            else:
                yield {"choices": [{"delta": {"content": "Fatto sul remoto."}}]}

        work = remote_jobs.Work(prompt="Salva la prova nella cartella.")
        with (patch.object(chat, "stream_local", model),
              patch.object(chat.manager, "state", {"status": "ready", "served_id": "test"})):
            self.assertEqual(remote_jobs.worker_submit(self.job_id, work)["status"], "running")
            self.assertEqual(remote_jobs.worker_submit(self.job_id, work)["status"], "running")
            with self.assertRaises(remote_jobs.RemoteError):
                remote_jobs.worker_submit(self.job_id, remote_jobs.Work(prompt="Altro testo"))
            approval = await self.wait_for_approval()
            remote_jobs.worker_action(self.job_id, remote_jobs.Interaction(action="allow", approval_id=approval["id"]))
            await turns.JOBS[self.job_id].task
        job = remote_jobs.worker_submit(self.job_id, work)
        self.assertEqual((job["status"], job["text"], job["files"]), ("done", "Fatto sul remoto.", ["prova.txt"]))
        self.assertEqual(calls, ["user", "tool"])
        ctx = tools.Ctx(self.job_id, None)
        items = remote_artifacts.worker_list(self.job_id, ctx)["files"]
        self.assertEqual(len(items), 1)
        result = remote_artifacts.worker_detail(self.job_id, ctx, items[0]["id"])
        self.assertIn("+scritto sul remoto", result["diff"])
        (ctx.root / "prova.txt").write_text("Modifica successiva", encoding="utf-8")
        self.assertEqual(remote_artifacts.worker_bytes(self.job_id, ctx, items[0]["id"])[0], b"scritto sul remoto")

    async def test_worker_only_accepts_loopback(self):
        transport = httpx.ASGITransport(app=main.app, client=("192.0.2.1", 500))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/remote-worker")
        self.assertEqual(response.status_code, 403)

    async def test_client_retries_with_same_id_and_remembers_result(self):
        remote_id = "a" * 32
        requests = []
        lost = True

        def responder(request):
            nonlocal lost
            if request.url.path == "/api/remote-worker":
                return httpx.Response(200, json={"instance_id": remote_id, "protocol": 1})
            requests.append((request.method, request.url.path))
            if lost:
                lost = False
                raise httpx.ReadTimeout("Connessione persa")
            self.assertEqual(json.loads(request.content)["prompt"], "Esegui a distanza")
            return httpx.Response(200, json={"id": self.job_id, "status": "done", "observed": 1, "text": "Finito"})

        @contextmanager
        def tunnel(target):
            with httpx.Client(base_url="http://test", transport=httpx.MockTransport(responder)) as client:
                yield client

        body = remote_jobs.Submission(target=remote_jobs.Target(host="lumen-test"), instance_id=remote_id,
                                      work=remote_jobs.Work(prompt="Esegui a distanza"))
        remote_jobs.local_save(self.cid, self.job_id, body)
        with patch.object(remote_jobs, "tunnel", tunnel):
            with self.assertRaises(remote_jobs.RemoteError):
                remote_jobs.remote_call(self.cid, self.job_id, "submit")
            self.assertTrue(remote_jobs.needs_submission(self.cid, self.job_id))
            result = remote_jobs.remote_call(self.cid, self.job_id, "submit")
        self.assertEqual(result["status"], "done")
        self.assertEqual(requests, [("PUT", f"/api/remote-worker/jobs/{self.job_id}")] * 2)
        self.assertEqual(remote_jobs.local_jobs(self.cid)[0]["text"], "Finito")
        with self.assertRaises(ValidationError):
            remote_jobs.Target(host="-oProxyCommand=foo")

    async def test_client_rejects_self_and_unexpected_instance(self):
        with httpx.Client(base_url="http://test", transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json={"instance_id": "e" * 32, "protocol": 1}))) as client:
            with self.assertRaisesRegex(remote_jobs.RemoteError, "istanza Lumen locale"):
                remote_jobs._verify(client, "e" * 32)
            with self.assertRaisesRegex(remote_jobs.RemoteError, "istanza diversa"):
                remote_jobs._verify(client, "d" * 32, "a" * 32)

    async def test_remote_artifact_original_binary_and_deleted_file(self):
        work = remote_jobs.Work(prompt="Esamina i risultati.")
        other = "2" * 32
        for job in (self.job_id, other):
            db.execute("INSERT INTO chats(id, title) VALUES (?,?)", (job, "Test"))
            db.execute("INSERT INTO remote_worker_jobs(id, request, started) VALUES (?,?,1)", (job, work.model_dump_json()))
        ctx = tools.Ctx(self.job_id, None)
        old = ctx.root / "rimosso.txt"
        old.write_text("Testo precedente", encoding="utf-8")
        before = workspace.snapshot(ctx.root)
        old.unlink()
        binary = ctx.root / "esempio.bin"
        original = b"\x00" * (workspace.MAX_TEXT + 16)
        binary.write_bytes(original)
        workspace.record_changes(self.job_id, ctx.root.resolve(), before, workspace.snapshot(ctx.root),
                                 isolated=True, capture_results=True)
        remote = {item["path"]: item for item in remote_artifacts.worker_list(self.job_id, ctx)["files"]}
        self.assertEqual(remote["rimosso.txt"]["kind"], "deleted")
        deleted = remote["rimosso.txt"]["id"]
        self.assertIn("-Testo precedente", remote_artifacts.worker_detail(self.job_id, ctx, deleted)["diff"])
        with self.assertRaises(remote_jobs.RemoteError):
            remote_artifacts.worker_bytes(self.job_id, ctx, deleted)
        binary.unlink()
        result = remote_artifacts.worker_bytes(self.job_id, ctx, remote["esempio.bin"]["id"])
        self.assertEqual(result, (original, hashlib.sha256(original).hexdigest()))
        with self.assertRaises(LookupError):
            remote_artifacts.worker_bytes(other, tools.Ctx(other, None), remote["esempio.bin"]["id"])

    async def test_import_only_adds_copies_and_respects_local_folder_policy(self):
        ctx = tools.Ctx(self.cid, None)
        data = b"file remoto"
        digest = hashlib.sha256(data).hexdigest()
        with patch.object(remote_artifacts, "download", return_value=(Path("sottocartella/risultato.txt"), data, digest)):
            result = remote_artifacts.import_file(self.cid, self.job_id, "a" * 16, ctx)
            path = ctx.root / result["path"]
            self.assertEqual(path.read_bytes(), data)
            self.assertFalse(result["existing"])
            self.assertTrue(remote_artifacts.import_file(self.cid, self.job_id, "a" * 16, ctx)["existing"])
            path.write_bytes(b"Modifica locale")
            copy = remote_artifacts.import_file(self.cid, self.job_id, "a" * 16, ctx)
            self.assertNotEqual(copy["path"], result["path"])
            self.assertEqual(path.read_bytes(), b"Modifica locale")
            self.assertEqual((ctx.root / copy["path"]).read_bytes(), data)
            restricted = tools.Ctx(self.cid, {"id": self.cid, "folder_policy": {"default_access": "read"}})
            with self.assertRaises(PermissionError):
                remote_artifacts.import_file(self.cid, self.job_id, "a" * 16, restricted)

    async def test_transport_refuses_mismatched_bytes(self):
        change_id = "a" * 16
        expected = hashlib.sha256(b"bytes previsti").hexdigest()

        def responder(request):
            if request.url.path.endswith("/content"):
                return httpx.Response(200, content=b"bytes diversi")
            return httpx.Response(200, json={"id": change_id, "path": "file.txt", "sha256": expected})

        @contextmanager
        def connection(*_):
            with httpx.Client(base_url="http://test", transport=httpx.MockTransport(responder)) as client:
                yield client, None

        with patch.object(remote_jobs, "worker_connection", connection), self.assertRaisesRegex(remote_jobs.RemoteError, "non corrisponde"):
            remote_artifacts.download(self.cid, self.job_id, change_id)
