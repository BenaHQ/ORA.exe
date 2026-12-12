import asyncio
import hashlib
import json
import sqlite3
import stat
import struct
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from collections import deque
from contextlib import aclosing, closing
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from httpx import ASGITransport, AsyncClient, MockTransport, Response

from lumen import api_endpoints, attachment_context, audio_transcription, chat, codex_app_server, config, db, engines, image_generation, main, mcp_client, memory, memory_files, memory_private, models_hub, native_protocols, rag, skills, tools, turn_journal, turns, versions, web_tools, workspace
from lumen import embeddings, media_clips, model_comparison, semantic_index, tool_benchmark


class ChatFlows(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = data
        self.enterContext(patch.object(db, "DB_PATH", data / "test.db"))
        self.enterContext(patch.object(config, "SETTINGS_PATH", data / "settings.json"))
        # Titoli automatici spenti: niente modello piccolo avviato dai test (provati in test_chat_titles).
        self.enterContext(patch("lumen.chat_titles.settings", return_value={"auto_title": False, "title_model": ""}))
        self.enterContext(patch.object(tools, "DATA_DIR", data))
        self.enterContext(patch.object(memory_files, "ROOT", data / "memory"))
        self.enterContext(patch.object(skills, "SKILLS_DIR", data / "skills"))
        self.enterContext(patch.object(rag, "UPLOADS_DIR", data / "uploads"))
        skills.SKILLS_DIR.mkdir()
        db.init()
        workspace.init()
        self.addCleanup(self.close_db)
        self.cid = (await main.create_chat({}))["id"]

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    async def turn(self, text, model="cli:codex", **opts):
        return [ev async for ev in chat.run_turn(self.cid, text, [], {"model": model, **opts})]

    async def test_catalog_matches_exact_shard_sets_and_projectors(self):
        catalog = self.data / "modelli"
        snapshot = catalog / "models--prova--orion" / "snapshots" / "test-revisione"
        quant = snapshot / "Q4_K_M"
        quant.mkdir(parents=True)

        def gguf(path, *, arch="", index=None, count=None):
            def string(value):
                value = value.encode()
                return struct.pack("<Q", len(value)) + value
            metadata = []
            if arch:
                metadata.append(string("general.architecture") + struct.pack("<I", 8) + string(arch))
            if index is not None:
                metadata.append(string("split.no") + struct.pack("<IH", 2, index))
                metadata.append(string("split.count") + struct.pack("<IH", 2, count))
            path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 0, len(metadata)) + b"".join(metadata))
            return path.stat().st_size

        first = quant / "Orion-4B-Q4_K_M-00001-of-00002.gguf"
        second = quant / "Orion-4B-Q4_K_M-00002-of-00002.gguf"
        wrong_total = quant / "Orion-4B-Q4_K_M-00002-of-00003.gguf"
        projector = snapshot / "mmproj-F16.gguf"
        gguf(wrong_total, index=1, count=3)
        gguf(second, index=1, count=2)
        gguf(projector, arch="clip")
        gguf(catalog / "Sole-4B-Q4_K_M.gguf", arch="qwen35")
        gguf(catalog / "Luna-4B-Q4_K_M.gguf", arch="qwen35")
        gguf(catalog / "mmproj-F16.gguf", arch="clip")
        named = catalog / "mmproj-Sole-4B-Q8_0.gguf"
        gguf(named, arch="clip")

        mid = models_hub.model_id(first)
        settings = {"model_dirs": [str(catalog)]}
        with patch.object(models_hub, "load_settings", return_value=settings):
            missing = models_hub.get_model(mid)
            self.assertEqual(missing["id"], mid)
            self.assertEqual(missing["shards"]["missing"], [1])
            self.assertEqual(missing["size"], second.stat().st_size)
            self.assertEqual(missing["mmproj"], str(projector))
            independent = {model["name"]: model for model in models_hub.scan_local()}
            self.assertEqual(independent["Sole-4B-Q4_K_M"]["mmproj"], str(named))
            self.assertEqual(independent["Luna-4B-Q4_K_M"]["mmproj"], "")
            self.assertTrue(independent["Luna-4B-Q4_K_M"]["projector_needs_choice"])
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                with patch.object(engines.manager, "_stop_locked") as stop:
                    reply = await api.post("/api/engine/load", json={"engine": "llamacpp", "model_id": mid})
                    self.assertEqual(reply.status_code, 400, reply.text)
                    self.assertIn("00001", reply.json()["detail"])
                    stop.assert_not_called()
            first_size = gguf(first, arch="qwen35", index=0, count=2)
            completed = models_hub.get_model(mid)
            self.assertIsNone(completed["load_error"])
            self.assertEqual(completed["size"], first_size + second.stat().st_size)
            self.assertEqual(completed["shards"]["files"], [str(first), str(second)])
            gguf(second, index=0, count=2)
            self.assertIn(second.name, models_hub.get_model(mid)["load_error"])

    async def test_cli_resume_switch_and_regeneration(self):
        calls = []

        async def provider(pid, prompt, model, session, *args):
            calls.append((prompt, session))
            yield {"type": "session", "id": session or str(len(calls))}
            yield {"type": "token", "text": "risposta"}
            yield {"type": "done", "ok": True}

        async def local(*args):
            chat.save_message(self.cid, "assistant", "risposta locale")
            yield {"type": "token", "text": "risposta locale"}

        with (patch.object(chat.cli_providers, "stream", provider), patch.object(chat, "_turn_model", local),
              patch.object(chat.manager, "state", {"status": "ready"})):
            await self.turn("primo messaggio")
            await self.turn("secondo messaggio")
            self.assertEqual(calls[-1], ("secondo messaggio", "1"))
            self.assertEqual(chat.history(self.cid)[-1]["meta"]["context"], {
                "model": "ChatGPT · Codex", "selection": "cli:codex", "cli": True,
                "handoff_chars": len("secondo messaggio"), "session_reused": True,
            })
            await self.turn("turno locale", "local")
            await self.turn("torno al cloud")
            prompt, session = calls[-1]
            self.assertIsNone(session)
            self.assertIn("risposta locale", prompt)
            last_reply = chat.history(self.cid)[-1]
            await main.truncate_chat(self.cid, last_reply["id"])
            await self.turn("")
            prompt, session = calls[-1]
            self.assertIsNone(session)
            self.assertTrue(prompt.endswith("torno al cloud"))
            self.assertEqual(sum(m["content"] == "torno al cloud" for m in chat.history(self.cid)), 1)

    async def test_codex_approval_adapter_scopes_requests_and_handles_revocation(self):
        thread, turn = "thread", "turn"
        actions = asyncio.Queue()
        sent = []

        def frame(method, params=None, *, rid=None, scoped=True):
            payload = {**({"threadId": thread, "turnId": turn} if scoped else {}), **(params or {})}
            result = {"method": method, "params": payload}
            if rid is not None:
                result["id"] = rid
            return result

        class FakeConnection:
            async def receive(self):
                return await actions.get()

            async def reply(self, rid, result):
                sent.append((rid, result))
                if rid == "patch":
                    actions.put_nowait(frame("turn/completed", {"turn": {"id": turn, "status": "completed"}}))

            async def send(self, message):
                sent.append((message["id"], message["error"]))

        early = deque([
            frame("item/started", {"item": {
                "type": "commandExecution", "id": "c", "command": "Write-Output 'prova'", "cwd": str(self.data),
            }}),
            frame(codex_app_server.COMMAND_APPROVAL, {"itemId": "c"}, rid="cleared"),
            frame("serverRequest/resolved", {"requestId": "cleared"}),
            frame(codex_app_server.COMMAND_APPROVAL, {"itemId": "c", "availableDecisions": ["accept", "decline"]}, rid=17),
            frame(codex_app_server.COMMAND_APPROVAL, {"itemId": "c", "threadId": "other"}, rid="other"),
            frame("item/permissions/requestApproval", rid="broad"),
            frame("item/started", {"item": {"type": "fileChange", "id": "f", "changes": [
                {"path": "bozza.txt", "kind": {"type": "update", "move_path": "nota.txt"}, "diff": "-prima\n+dopo"},
            ]}}),
            frame(codex_app_server.FILE_APPROVAL, {"itemId": "f"}, rid="patch"),
            frame(codex_app_server.FILE_APPROVAL, {"itemId": "f", "grantRoot": str(self.data)}, rid="directory"),
        ])
        prompts, closed = [], []
        async for event in codex_app_server.turn_events(FakeConnection(), thread, turn, early, self.data, asyncio.Event()):
            if event["type"] == "native_approval":
                prompts.append(event)
                if len(prompts) == 2:
                    event["decision"].set_result("deny")
                elif len(prompts) == 3:
                    event["decision"].set_result("allow")
            elif event["type"] == "approval_closed":
                closed.append(event["id"])
        self.assertEqual([p["name"] for p in prompts], ["codex_command", "codex_command", "codex_file_change"])
        self.assertIn("nota.txt", prompts[2]["args"]["file"][0])
        self.assertIn("+dopo", prompts[2]["args"]["code"])
        self.assertEqual(closed, [p["id"] for p in prompts])
        self.assertEqual(dict(sent), {
            "other": {"decision": "decline"}, "directory": {"decision": "decline"},
            "broad": {"permissions": {}, "scope": "turn"},
            17: {"decision": "decline"}, "patch": {"decision": "accept"},
        })

    async def test_codex_chat_bridge_exposes_only_one_time_approval_and_remembers_session(self):
        config.save_settings({"cli": {"codex_approvals_in_chat": True}})
        decisions = []
        sessions = []

        async def interactive(prompt, model, session, cwd, effort, fresh, cancel, memory_mode=None):
            sessions.append((session, prompt, fresh()))
            decision = asyncio.get_running_loop().create_future()
            yield {"type": "native_approval", "id": "request-123", "name": "codex_command",
                   "label": "Esecuzione comando", "args": {"code": "Write-Output 'prova'"}, "decision": decision}
            decisions.append(await decision)
            yield {"type": "approval_closed", "id": "request-123"}
            yield {"type": "tool", "name": "commandExecution", "args": {"command": "prova"}, "status": "declined"}
            yield {"type": "session", "id": "native-session"}
            yield {"type": "token", "text": "Operazione terminata."}
            yield {"type": "done", "ok": True}

        url = f"/api/chats/{self.cid}/approve"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with (patch.object(chat.cli_providers, "stream_interactive_codex", interactive),
                  patch.object(chat.cli_providers, "stream") as legacy):
                for prompt in ("Messaggio iniziale.", "Messaggio successivo."):
                    async for event in chat.run_turn(self.cid, prompt, [], {"model": "cli:codex", "permission_mode": "ask"}):
                        if event["type"] != "approval":
                            continue
                        self.assertTrue(event["single_use"])
                        self.assertEqual(event["provider"], "codex")
                        denied = await api.post(url, json={"id": event["id"], "decision": "always"})
                        self.assertFalse(denied.json()["ok"])
                        reply = await api.post(url, json={"id": event["id"], "decision": "deny"})
                        self.assertTrue(reply.json()["ok"])
                legacy.assert_not_called()
        self.assertEqual(decisions, ["deny", "deny"])
        self.assertIsNone(sessions[0][0])
        self.assertEqual(sessions[1][:2], ("native-session", "Messaggio successivo."))
        self.assertIn("Messaggio iniziale.", sessions[1][2])
        self.assertEqual(chat.history(self.cid)[-1]["meta"]["cli_tools"][0]["status"], "denied")

    async def test_truncating_compacted_history_discards_obsolete_summary(self):
        first = chat.save_message(self.cid, "user", "da conservare")
        second = chat.save_message(self.cid, "user", "da eliminare")
        db.execute("UPDATE messages SET compacted=1 WHERE chat_id=?", (self.cid,))
        db.execute("UPDATE chats SET summary='riassunto' WHERE id=?", (self.cid,))
        await main.truncate_chat(self.cid, second["id"])
        self.assertEqual([m["id"] for m in chat.history(self.cid)], [first["id"]])
        self.assertEqual(db.row("SELECT summary FROM chats WHERE id=?", (self.cid,))["summary"], "")

    async def test_compaction_batches_include_attached_text_and_tool_results(self):
        first = chat.save_message(self.cid, "user", "Analizza il documento", meta={
            "extra": "<file percorso='registro.txt'>" + "dati di progetto " * 480 + "DECISIONE_FINALE_431</file>",
        })
        chat.save_message(self.cid, "tool", "verifica " * 350 + "EVIDENZA_201", name="read_file",
                          meta={"args": {"path": "foglio.txt"}})
        for i in range(5):
            chat.save_message(self.cid, "user", f"domanda {i}")
            chat.save_message(self.cid, "assistant", f"risposta {i}")
        endpoint = api_endpoints.Endpoint(id="test-summary", name="Compatta", base_url="http://127.0.0.1:1234/v1",
                                         models=["test"], context_tokens=2048)
        route = f"/api/chats/{self.cid}/compact"
        before = chat.active_messages(self.cid)
        rows = []

        async def accumulate(endpoint, model, prompt, *, instructions, max_tokens):
            self.assertIn("materiale da riassumere", instructions)
            self.assertLessEqual(max_tokens, 900)
            self.assertLess(len(prompt), 3800)
            rows.append(prompt)
            return f"Riassunto cumulativo {len(rows)}"

        broken = AsyncMock(side_effect=["primo blocco", RuntimeError("errore nel secondo blocco")])
        with patch.object(api_endpoints, "summarize", broken):
            with self.assertRaisesRegex(RuntimeError, "secondo blocco"):
                await chat.compact(self.cid, api_model=(endpoint, "test"))
        self.assertEqual(chat.active_messages(self.cid), before)
        self.assertEqual(db.row("SELECT summary FROM chats WHERE id=?", (self.cid,))["summary"], "")
        with patch.object(api_endpoints, "summarize", accumulate):
            summary = await chat.compact(self.cid, api_model=(endpoint, "test"))
        self.assertGreater(len(rows), 2)
        self.assertIn("registro.txt", rows[0])
        self.assertIn("Riassunto cumulativo 1", rows[1])
        self.assertTrue(any("DECISIONE_FINALE_431" in prompt for prompt in rows))
        self.assertTrue(any("EVIDENZA_201" in prompt for prompt in rows))
        self.assertTrue(any("foglio.txt" in prompt for prompt in rows))
        self.assertEqual(summary, f"Riassunto cumulativo {len(rows)}")
        self.assertNotIn(first["id"], {m["id"] for m in chat.history(self.cid)})
        db.execute("UPDATE chats SET model='cli:codex', meta=? WHERE id=?",
                   (json.dumps({"pinned": True, "session_codex": {"id": "test"}}), self.cid))
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = await api.post(route)
            self.assertEqual(response.status_code, 400)
            self.assertIn("locale o API", response.json()["detail"])
            self.assertEqual((await api.delete(route)).json(), {"ok": True})
        self.assertEqual(chat.active_messages(self.cid), before)
        stored = db.row("SELECT summary, model, meta FROM chats WHERE id=?", (self.cid,))
        self.assertEqual(stored["summary"], "")
        self.assertEqual(stored["model"], "cli:codex")
        self.assertEqual(db.jloads(stored["meta"]), {"pinned": True})

    async def test_automatic_compaction_keeps_generation_and_can_be_stopped(self):
        for i in range(4):
            chat.save_message(self.cid, "user", "dati " * 700 + str(i))
            chat.save_message(self.cid, "assistant", f"risposta {i}")
        config.save_settings({"chat": {"max_tool_rounds": 1, "compaction_threshold": 0.6}})
        entered = asyncio.Event()
        requests = []

        async def slow(prompt, max_tokens):
            entered.set()
            await asyncio.Event().wait()

        async def stream(payload, run):
            requests.append(payload)
            yield {"choices": [{"delta": {"content": "ho risposto dopo la compattazione"}}]}

        with (patch.object(chat.manager, "state", {"status": "ready", "port": 1234, "n_ctx": 4096}),
              patch.object(chat, "stream_local", stream)):
            with patch.object(chat, "summarize_local", slow):
                turn = asyncio.create_task(self.turn("Prima domanda", "local"))
                await asyncio.wait_for(entered.wait(), 3)
                chat.stop(self.cid)
                events = await asyncio.wait_for(turn, 3)
            self.assertFalse(any(ev["type"] == "compaction" for ev in events))
            self.assertEqual(requests, [])
            self.assertFalse(any(m["compacted"] for m in chat.active_messages(self.cid)))
            with patch.object(chat, "summarize_local", AsyncMock(return_value="EVIDENZA_DEL_RIASSUNTO")):
                events = await self.turn("Seconda domanda", "local")
        self.assertTrue(any(ev["type"] == "compaction" for ev in events))
        self.assertTrue(any(ev["type"] == "assistant_saved" for ev in events))
        self.assertNotIn("EVIDENZA_DEL_RIASSUNTO", requests[-1]["messages"][0]["content"])
        self.assertIn("EVIDENZA_DEL_RIASSUNTO", requests[-1]["messages"][1]["content"])
        self.assertEqual(requests[-1]["messages"][-1]["content"], "Seconda domanda")

    async def test_cli_handoff_keeps_older_messages_and_workspace_evidence(self):
        chat.save_message(self.cid, "user", "domanda iniziale", meta={"extra": "allegato: CODICE_45"})
        chat.save_message(self.cid, "tool", "Risultato precedente: totale 123", name="read_file")
        for i in range(12):
            chat.save_message(self.cid, "user", f"domanda {i}")
            chat.save_message(self.cid, "assistant", f"risposta {i}")
        inputs = []

        async def cli(pid, prompt, model, session, *args):
            inputs.append(prompt)
            yield {"type": "session", "id": "handoff"}
            yield {"type": "token", "text": "Letto."}
            yield {"type": "done", "ok": True}

        with patch.object(chat.cli_providers, "stream", cli):
            events = await self.turn("Controlla il totale.")
        self.assertFalse(any(ev["type"] == "error" for ev in events))
        self.assertIn("CODICE_45", inputs[0])
        self.assertIn("Risultato precedente: totale 123", inputs[0])
        self.assertTrue(inputs[0].endswith("Controlla il totale."))

    async def test_optional_project_instructions_reach_local_api_and_cli_turns(self):
        root = self.data / "project"
        root.mkdir()
        agents = root / "AGENTS.md"
        agents.write_text("Convenzione AG-41", encoding="utf-8-sig")
        (root / "CLAUDE.md").write_text("Convenzione CL-57", encoding="utf-8")
        project = await main.create_project({"folder": str(root), "instructions": "Istruzione salvata nell’app"})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        sent = []

        async def local_stream(payload, run):
            sent.append(payload["messages"][0]["content"])
            yield {"choices": [{"delta": {"content": "Risposta locale."}}]}

        def fake_api(request):
            sent.append(json.loads(request.content)["messages"][0]["content"])
            chunk = {"choices": [{"delta": {"content": "Risposta API."}, "finish_reason": "stop"}]}
            return Response(200, headers={"content-type": "text/event-stream"},
                            text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        cli_calls = []

        async def fake_cli(provider, prompt, model, session, *args):
            cli_calls.append((session, prompt))
            yield {"type": "session", "id": session or str(len(cli_calls))}
            yield {"type": "token", "text": "Risposta CLI."}
            yield {"type": "done", "ok": True}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            await self.turn("Prima richiesta", "local", use_memory=False)
            self.assertNotIn("AG-41", sent[-1])
            await main.update_project(project["id"], {"instructions_file": "AGENTS.md"})
            await self.turn("Usa le convenzioni", "local", use_memory=False)
            self.assertIn("Istruzione salvata nell’app", sent[-1])
            self.assertIn("AG-41", sent[-1])
            self.assertNotIn("CL-57", sent[-1])

        attached = api_endpoints.save(api_endpoints.EndpointConfig(
            name="API prova", base_url="http://127.0.0.1:1234", models=["prova"],
        ))
        agents.write_text("Convenzione AG-42", encoding="utf-8")
        with patch.object(api_endpoints.httpx, "AsyncClient",
                          side_effect=lambda **opts: AsyncClient(transport=MockTransport(fake_api), **opts)):
            await self.turn("Richiesta API", f"api:{attached.id}:prova", use_memory=False)
            self.assertIn("AG-42", sent[-1])
            self.assertNotIn("AG-41", sent[-1])

        with patch.object(chat.cli_providers, "stream", fake_cli):
            await self.turn("Richiesta CLI", use_memory=False)
            await self.turn("Continua", use_memory=False)
            self.assertIn("AG-42", cli_calls[0][1])
            self.assertEqual(cli_calls[1], ("1", "Continua"))
            await main.update_project(project["id"], {"instructions_file": "CLAUDE.md"})
            await self.turn("Passa alle nuove convenzioni", use_memory=False)
            self.assertIsNone(cli_calls[2][0])
            self.assertIn("CL-57", cli_calls[2][1])
            self.assertNotIn("AG-42", cli_calls[2][1])

    async def test_project_instructions_preview_respects_read_policy_and_rejects_aliases(self):
        root = self.data / "project"
        root.mkdir()
        agents = root / "AGENTS.md"
        source = self.data / "private.md"
        source.write_text("Testo esterno di prova", encoding="utf-8")
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            invalid = await api.post("/api/projects", json={"instructions_file": "../private.md"})
            self.assertEqual(invalid.status_code, 400)
            project = (await api.post("/api/projects", json={"folder": str(root), "instructions_file": "AGENTS.md"})).json()
            url = f"/api/projects/{project['id']}"

            async def preview(status, text=""):
                response = await api.get(f"{url}/instructions-file")
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(response.json()["status"], status, response.text)
                self.assertEqual(response.json()["text"], text)

            await preview("missing")
            agents.hardlink_to(source)
            await preview("forbidden")
            agents.unlink()
            agents.write_bytes(b"x" * (16 * 1024 + 1))
            await preview("too_large")
            agents.write_bytes(b"\xffinvalido")
            await preview("unreadable")
            agents.write_text("Formato del progetto", encoding="utf-8-sig")
            await api.put(url, json={"folder_policy": {"default_access": "none"}})
            await preview("forbidden")

            await main.update_chat(self.cid, {"project_id": project["id"]})

            async def local_stream(payload, run):
                self.assertNotIn("Formato del progetto", payload["messages"][0]["content"])
                yield {"choices": [{"delta": {"content": "Risposta locale."}}]}

            with (patch.object(chat, "stream_local", local_stream),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                events = await self.turn("Prova con permessi attivi", "local")
            self.assertTrue(any(event["type"] == "context_warning" for event in events), events)
            self.assertTrue(any(event["type"] == "assistant_saved" for event in events), events)
            await api.put(url, json={"folder_policy": {
                "default_access": "none", "rules": [{"path": "AGENTS.md", "access": "read"}],
            }})
            await preview("ready", "Formato del progetto")

    async def test_project_folder_rules_apply_to_tools_and_attachment_mentions(self):
        root = self.data / "controlled"
        project = await main.create_project({"folder": str(root), "folder_policy": {
            "default_access": "read",
            "rules": [{"path": "privato", "access": "none"}, {"path": "risultati", "access": "write"},
                      {"path": "risultati/sola-lettura", "access": "read"},
                      {"path": "nuovo/gen", "access": "write"}],
        }})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        ctx = tools.Ctx(self.cid, project)
        (root / "privato").mkdir()
        (root / "privato" / "segreto.txt").write_text("contenuto riservato", encoding="utf-8")
        (root / "pubblico.txt").write_text("contenuto leggibile", encoding="utf-8")
        (root / "alias.txt").hardlink_to(root / "privato" / "segreto.txt")

        listing = await tools.execute("list_files", {}, ctx)
        self.assertIn("pubblico.txt", listing)
        self.assertNotIn("privato", listing)
        self.assertNotIn("alias.txt", listing)
        self.assertEqual(await tools.execute("read_file", {"path": "./pubblico.txt"}, ctx), "contenuto leggibile")
        for path in ("privato/segreto.txt", "alias.txt", "pubblico.txt:segreto", "../fuori.txt"):
            with self.assertRaises((PermissionError, ValueError)):
                await tools.execute("read_file", {"path": path}, ctx)
        for path in ("pubblico.txt", "risultati/sola-lettura/a.txt", "nuovo/gen/bozza.txt"):
            with self.assertRaises(PermissionError):
                await tools.execute("write_file", {"path": path, "content": "bloccato"}, ctx)
        self.assertFalse((root / "nuovo").exists())
        await tools.execute("write_file", {"path": "risultati/bozza.txt", "content": "consentito"}, ctx)
        self.assertEqual((root / "risultati" / "bozza.txt").read_text("utf-8"), "consentito")

        text, shown, _ = chat.build_extras("@privato/segreto.txt @pubblico.txt @alias.txt", [], root, project=project)
        self.assertEqual([a["path"] for a in shown], ["pubblico.txt"])
        self.assertNotIn("contenuto riservato", text)
        with self.assertRaises(PermissionError):
            chat.build_extras("", [{"path": "privato/segreto.txt"}], root, project=project)

        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            path = f"/api/chats/{self.cid}/workspace"
            files = (await api.get(path, params={"assistant": True})).json()["files"]
            self.assertEqual({f["path"] for f in files}, {"pubblico.txt", "risultati/bozza.txt"})
            files = (await api.get(path)).json()["files"]
            self.assertIn("privato/segreto.txt", [f["path"] for f in files])

    async def test_controlled_project_omits_unmanaged_tools_and_rejects_cli(self):
        project = await main.create_project({"folder_policy": {"default_access": "write"}})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        ctx = tools.Ctx(self.cid, project)
        mcp_spec = {"type": "function", "function": {"name": "mcp__test__modifica"}}
        with patch.object(tools.mcp_manager, "tool_specs", return_value=[mcp_spec]):
            specs = tools.available_specs(["files", "mcp", "browser", "web"], "full", project=project)
        names = {s["function"]["name"] for s in specs}
        self.assertTrue({"read_file", "write_file", "delete_file", "fetch_url"}.issubset(names))
        self.assertFalse({"run_python", "mcp__test__modifica", "browser_open"}.intersection(names))
        for name, args in (("run_python", {"code": "print(1)"}), ("mcp__test__modifica", {}),
                           ("browser_snapshot", {}), ("fetch_url", {"url": "http://127.0.0.1:8890"})):
            with self.assertRaises(PermissionError):
                await tools.execute(name, args, ctx)
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            reply = await api.post(f"/api/chats/{self.cid}/turn", json={"content": "prova",
                                                                       "options": {"model": "cli:codex"}})
            self.assertEqual(reply.status_code, 400)
            self.assertIn("permessi cartella", reply.json()["detail"])
            self.assertEqual(chat.active_messages(self.cid), [])

    async def test_folder_policy_validation_and_upload(self):
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            for rules in ([{"path": "../fuori", "access": "write"}],
                          [{"path": "C:/riservato", "access": "read"}],
                          [{"path": "doc/aux.txt", "access": "read"}],
                          [{"path": "doc\\sub", "access": "write"}, {"path": "doc/sub", "access": "none"}]):
                invalid = await api.post("/api/projects", json={"folder_policy": {"rules": rules}})
                self.assertEqual(invalid.status_code, 400)
            project = (await api.post("/api/projects", json={"folder_policy": {"default_access": "none"}})).json()
            await api.put(f"/api/chats/{self.cid}", json={"project_id": project["id"]})
            url = f"/api/chats/{self.cid}/upload"
            self.assertEqual((await api.post(url, files={"file": ("dati.txt", b"test")})).status_code, 403)
            update = await api.put(f"/api/projects/{project['id']}", json={"folder_policy": {
                "default_access": "none", "rules": [{"path": "allegati", "access": "read"}],
            }})
            self.assertEqual(update.status_code, 200)
            self.assertEqual((await api.post(url, files={"file": ("dati.txt", b"test")})).status_code, 200)
            prompt = chat.system_prompt({}, update.json(), {}, tool_names={"read_file"})
            self.assertIn('Sottocartelle con accesso esplicito: ["allegati"]', prompt)

    async def test_delete_approval_is_single_use_and_rechecks_file_identity(self):
        project = await main.create_project({"folder_policy": {"default_access": "write"}})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        ctx = tools.Ctx(self.cid, project)
        file = ctx.root / "prova.txt"
        file.write_text("originale", encoding="utf-8")
        config.save_settings({"permissions": {"mode": "full", "tools": {"delete_file": "allow"}}})
        turns_seen = 0
        last_approval = None

        async def stream(payload, run):
            nonlocal turns_seen
            turns_seen += 1
            delta = {"content": "Fine."} if turns_seen % 2 == 0 else {"tool_calls": [
                {"id": "stesso-id-provider", "function": {"name": "delete_file", "arguments": '{"path":"prova.txt"}'}},
            ]}
            yield {"choices": [{"delta": delta}]}

        url = f"/api/chats/{self.cid}"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with (patch.object(chat, "stream_local", stream), patch.object(chat.manager, "state", {"status": "ready"})):
                for scenario in ("denied", "changed", "allowed"):
                    events = []
                    async for event in chat.run_turn(self.cid, "Elimina il file di prova", [], {"tools": ["files"]}):
                        events.append(event)
                        if event["type"] != "approval":
                            continue
                        self.assertTrue(event["single_use"])
                        self.assertEqual(event["args"]["path"], str(file))
                        self.assertTrue(file.is_file())
                        if last_approval:
                            stale = await api.post(f"{url}/approve", json={"id": last_approval, "decision": "allow"})
                            self.assertFalse(stale.json()["ok"])
                        last_approval = event["id"]
                        always = await api.post(f"{url}/approve", json={"id": last_approval, "decision": "always"})
                        self.assertFalse(always.json()["ok"])
                        settings = await api.put(f"/api/projects/{project['id']}", json={"folder_policy": None})
                        self.assertEqual(settings.status_code, 409)
                        if scenario == "changed":
                            file.write_text("versione cambiata", encoding="utf-8")
                        decision = "deny" if scenario == "denied" else "allow"
                        once = await api.post(f"{url}/approve", json={"id": last_approval, "decision": decision})
                        self.assertTrue(once.json()["ok"])
                    self.assertEqual(len([e for e in events if e["type"] == "approval"]), 1)
                    result = next(e["message"] for e in events if e["type"] == "tool_result")
                    self.assertEqual(result["meta"]["status"], "ok" if scenario == "allowed" else "denied")
                    self.assertEqual(file.exists(), scenario != "allowed")
                    if scenario == "changed":
                        self.assertIn("è cambiato", result["content"])
        deleted = workspace.changes(self.cid, ctx.root)
        self.assertTrue(any(change["kind"] == "deleted" and change["path"] == "prova.txt" for change in deleted))

    async def test_mcp_stdio_pagination_scope_and_per_call_approval(self):
        manager = mcp_client.MCPManager()
        self.addAsyncCleanup(manager.close)
        path = self.data / "mcp.json"
        script = self.data / "stdio_fixture.py"
        tool_prefix = "strumento_" + "x" * 70
        script.write_text("""
import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    params = request.get("params", {})
    if request["method"] == "initialize":
        result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "fixture", "version": "1"}}
    elif request["method"] == "tools/list":
        second = params.get("cursor") == "page-2"
        result = {"tools": [{"name": sys.argv[1] + ("b" if second else "a"),
                             "inputSchema": {"type": "object"}}]}
        if not second:
            result["nextCursor"] = "page-2"
    elif request["method"] == "tools/call":
        result = {"content": [], "structuredContent": {"chiamato": params["name"]},
                  "isError": params["name"].endswith("a")}
    else:
        raise ValueError(request["method"])
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
""", encoding="utf-8")
        spec = {"command": sys.executable, "args": ["-B", str(script), tool_prefix]}
        server = "fixture__stdio"
        alias_a = mcp_client.tool_alias(server, tool_prefix + "a")
        alias_b = mcp_client.tool_alias(server, tool_prefix + "b")
        self.assertNotEqual(alias_a, alias_b)
        self.assertNotEqual(mcp_client.tool_alias("test_", "tool"), mcp_client.tool_alias("test", "_tool"))
        self.assertRegex(alias_b, r"^[A-Za-z0-9_-]{1,64}$")
        self.assertEqual(mcp_client.tool_alias("test", "tool"), "mcp__test__tool")

        with (patch.object(mcp_client, "MCP_PATH", path), patch.object(tools, "mcp_manager", manager),
              patch.object(main, "mcp_manager", manager), patch.object(chat.manager, "state", {"status": "ready"})):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                status = await api.post("/api/mcp/servers", json={"name": server, "config": spec})
                self.assertEqual(status.status_code, 200)
                self.assertEqual(status.json()["servers"][0]["status"], "running", status.text)
                self.assertEqual({s["function"]["name"] for s in manager.tool_specs()}, {alias_a, alias_b})
                self.assertTrue((await manager.call(alias_a, {})).startswith("ERRORE: "))
                self.assertEqual(await manager.call(alias_b, {}), json.dumps({"chiamato": tool_prefix + "b"}))
                config_before = path.read_bytes()
                invalid = await api.put("/api/mcp", json={"mcpServers": {"invalid": {"args": ["x"]}}})
                self.assertEqual(invalid.status_code, 400)
                self.assertEqual(path.read_bytes(), config_before)
                self.assertEqual((await api.get("/api/mcp/servers")).json(), [{"name": server, "status": "running"}])
                duplicate = await api.post("/api/mcp/servers", json={"name": server, "config": spec})
                self.assertEqual(duplicate.status_code, 400)

                project = (await api.post("/api/projects", json={"name": "MCP", "mcp_servers": []})).json()
                await main.update_chat(self.cid, {"project_id": project["id"]})
                url = f"/api/projects/{project['id']}"
                self.assertEqual((await api.put(url, json={"mcp_servers": "tutti"})).status_code, 400)
                self.assertNotIn(alias_b, {s["function"]["name"] for s in tools.available_specs(["mcp"], project=project)})
                with self.assertRaises(PermissionError):
                    await tools.execute(alias_b, {}, tools.Ctx(self.cid, project))
                await api.put(url, json={"mcp_servers": [server, server]})
                self.assertEqual((await api.get("/api/projects")).json()[0]["mcp_servers"], [server])
                config.save_settings({"permissions": {"mode": "full", "tools": {alias_b: "allow"}}})

                calls = 0

                async def stream(payload, run):
                    nonlocal calls
                    calls += 1
                    self.assertIn(alias_b, {s["function"]["name"] for s in payload["tools"]})
                    if calls % 2:
                        delta = {"tool_calls": [{"id": "mcp-test", "function": {"name": alias_b, "arguments": "{}"}}]}
                    else:
                        delta = {"content": "Fine"}
                    yield {"choices": [{"delta": delta}]}

                with patch.object(chat, "stream_local", stream):
                    for scenario in ("deny", "allow", "replace"):
                        events = []
                        async for event in chat.run_turn(self.cid, "Chiama lo strumento", [], {"tools": ["mcp"]}):
                            events.append(event)
                            if event["type"] != "approval":
                                continue
                            self.assertTrue(event["single_use"])
                            self.assertIn(tool_prefix + "b", event["label"])
                            self.assertFalse(chat.resolve_approval(self.cid, event["id"], "always"))
                            self.assertEqual((await api.put(url, json={"mcp_servers": []})).status_code, 409)
                            if scenario == "replace":
                                for disabled in (True, False):
                                    update = await api.post("/api/mcp/servers", json={"name": server, "disabled": disabled})
                                    self.assertEqual(update.status_code, 200, update.text)
                            self.assertTrue(chat.resolve_approval(self.cid, event["id"], "deny" if scenario == "deny" else "allow"))
                        self.assertEqual(sum(event["type"] == "approval" for event in events), 1)
                        result = next(e["message"] for e in events if e["type"] == "tool_result")
                        self.assertEqual(result["meta"]["status"], "ok" if scenario == "allow" else "denied")
                        if scenario == "allow":
                            self.assertIn(tool_prefix + "b", result["content"])
                        if scenario == "replace":
                            self.assertIn("connessione MCP è cambiata", result["content"])

    async def test_selected_local_engine_waits_for_active_chat_and_reuses_history(self):
        manager = engines.EngineManager()
        second = (await main.create_chat({}))["id"]
        loads, requests = [], []
        loading, ready, generating, finish = (asyncio.Event() for _ in range(4))

        def find(mid):
            return {"id": mid, "name": f"Modello {mid}", "meta": {"architecture": "test"}}

        async def load(engine, model, params):
            mid = model["id"]
            loads.append((engine, mid, params.get("ctx_size")))
            manager.state = {"status": "starting", "engine": engine, "model_id": mid,
                             "model_name": model["name"], "served_id": f"alias-{mid}"}

            async def boot():
                if mid == "uno" and len(loads) == 1:
                    loading.set()
                    await ready.wait()
                manager.state["status"] = "ready"

            manager._task = asyncio.create_task(boot())

        async def stream(payload, run):
            requests.append((payload["model"], payload["messages"]))
            if len(requests) == 1:
                generating.set()
                await finish.wait()
            yield {"choices": [{"delta": {"content": f"risposta di {payload['model']}"}}]}

        db.execute("INSERT INTO profiles VALUES (?,?,?,?)", ("uno", "llamacpp", '{"ctx_size":4096}', db.now()))
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            with (patch.object(chat, "manager", manager), patch.object(main, "manager", manager),
                  patch.object(manager, "_load_locked", load), patch.object(engines.models_hub, "get_model", find),
                  patch.object(engines.models_hub, "gpu_info", return_value=[]), patch.object(chat, "stream_local", stream)):
                async def submit(cid, model, content):
                    response = await client.post(f"/api/chats/{cid}/turn", json={"content": content, "options": {"model": model}})
                    self.assertEqual(response.status_code, 202)
                    return turns.JOBS[cid].task

                first = await submit(self.cid, "local:llamacpp:uno", "Primo documento")
                await asyncio.wait_for(loading.wait(), 3)
                self.assertEqual(requests, [])
                ready.set()
                await asyncio.wait_for(generating.wait(), 3)
                waiting = await submit(second, "local:strata:due", "Richiesta da interrompere")
                self.assertEqual((await client.post("/api/engine/unload")).status_code, 409)
                self.assertEqual((await client.post("/api/engine/load",
                                                   json={"engine": "strata", "model_id": "due"})).status_code, 409)
                await client.post(f"/api/chats/{second}/stop")
                await asyncio.wait_for(waiting, 3)
                self.assertEqual(len(loads), 1)

                next_turn = await submit(second, "local:strata:due", "Richiesta in coda")
                finish.set()
                await asyncio.wait_for(asyncio.gather(first, next_turn), 3)
                self.assertEqual(loads, [("llamacpp", "uno", 4096), ("strata", "due", None)])
                saved = (await client.get(f"/api/chats/{self.cid}")).json()
                self.assertEqual(saved["chat"]["model"], "local:llamacpp:uno")
                self.assertEqual(saved["messages"][-1]["meta"]["selection"], "local:llamacpp:uno")

                continued = await submit(self.cid, saved["chat"]["model"], "Continua la verifica")
                await asyncio.wait_for(continued, 3)
                self.assertEqual(loads[-1], ("llamacpp", "uno", 4096))
                alias, messages = requests[-1]
                self.assertEqual(alias, "alias-uno")
                self.assertTrue(any("Primo documento" in m["content"] for m in messages if m["role"] == "user"))
                self.assertTrue(any("risposta di alias-uno" in m["content"] for m in messages if m["role"] == "assistant"))

    async def test_edit_preserves_attachments_and_versions_restore_each_history(self):
        image = "data:image/png;base64,abc"
        root = tools.Ctx(self.cid, None).root
        root.mkdir(parents=True, exist_ok=True)
        (root / "appunti.txt").write_text("contenuto allegato", encoding="utf-8")
        (root / "citato.txt").write_text("da escludere", encoding="utf-8")
        old = chat.save_message(self.cid, "user", "richiesta originale @citato.txt", meta={
            "images": [image],
            "attachments": [{"path": "appunti.txt", "how": "allegato"}, {"path": "citato.txt", "how": "citato"}],
        })
        chat.save_message(self.cid, "assistant", "prima risposta")
        chat.save_message(self.cid, "user", "seguito archiviato")
        chat.save_message(self.cid, "assistant", "ultima risposta originale")
        old_ids = [m["id"] for m in chat.active_messages(self.cid)]
        db.execute("UPDATE messages SET compacted=1 WHERE id=?", (old["id"],))
        db.execute("UPDATE chats SET summary='riassunto originale', meta=? WHERE id=?",
                   (json.dumps({"options": {"effort": "low"}, "plan": [{"text": "old"}], "pinned": True}), self.cid))
        prompts = []

        async def stream(payload, run):
            prompts.append(payload["messages"])
            yield {"choices": [{"delta": {"content": f"risposta nuova {len(prompts)}"}}]}

        url = f"/api/chats/{self.cid}"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            with (patch.object(chat, "stream_local", stream), patch.object(chat.manager, "state", {"status": "ready"})):
                response = await client.post(f"{url}/turn", json={"content": "richiesta corretta", "options": {"effort": "high"},
                                                                  "revision": {"kind": "edit", "message_id": old["id"]}})
                self.assertEqual(response.status_code, 202)
                await client.get(f"{url}/events")
                edited = (await client.get(url)).json()
                self.assertEqual([m["content"] for m in edited["messages"]], ["richiesta corretta", "risposta nuova 1"])
                self.assertEqual(edited["chat"]["summary"], "")
                revised = edited["messages"][0]
                self.assertEqual(revised["meta"]["images"], [image])
                self.assertEqual([a["path"] for a in revised["meta"]["attachments"]], ["appunti.txt"])
                self.assertIn("contenuto allegato", str(prompts[0]))
                self.assertNotIn("da escludere", str(prompts[0]))
                self.assertNotIn("riassunto originale", str(prompts[0]))
                self.assertEqual((await client.get("/api/chats", params={"q": "seguito archiviato"})).json(), [])
                body = {"revision": {"kind": "regenerate", "message_id": revised["id"]}}
                self.assertEqual((await client.post(f"{url}/turn", json=body)).status_code, 202)
                await client.get(f"{url}/events")
            latest = (await client.get(url)).json()["messages"]
            self.assertEqual([m["content"] for m in latest], ["richiesta corretta", "risposta nuova 2"])
            self.assertEqual(latest[0]["id"], revised["id"])
            saved = (await client.get(f"{url}/versions")).json()
            self.assertEqual([v["kind"] for v in saved], ["regenerate", "edit"])
            self.assertEqual((await client.post(f"{url}/versions/{saved[1]['id']}/restore")).status_code, 200)
            restored = (await client.get(url)).json()
            self.assertEqual([m["id"] for m in restored["messages"]], old_ids)
            self.assertTrue(restored["messages"][0]["compacted"])
            self.assertEqual(restored["chat"]["summary"], "riassunto originale")
            self.assertTrue(restored["chat"]["meta"]["pinned"])
            self.assertEqual(restored["chat"]["meta"]["plan"], [{"text": "old"}])
            self.assertEqual(restored["chat"]["meta"]["options"], {"effort": "low"})
            versions_after = (await client.get(f"{url}/versions")).json()
            self.assertEqual([v["kind"] for v in versions_after], ["restore", "regenerate"])

    async def test_failed_or_stopped_revision_restores_original_messages(self):
        user = chat.save_message(self.cid, "user", "richiesta")
        original = chat.save_message(self.cid, "assistant", "risposta originale")
        started = asyncio.Event()

        async def failed(payload, run):
            yield {"choices": [{"delta": {"content": "parziale"}}]}
            raise RuntimeError("connessione persa")

        async def slow(payload, run):
            yield {"choices": [{"delta": {"content": "parziale"}}]}
            started.set()
            await asyncio.Event().wait()

        body = {"revision": {"kind": "regenerate", "message_id": user["id"]}}
        url = f"/api/chats/{self.cid}"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            with patch.object(chat.manager, "state", {"status": "ready"}):
                for stream in (failed, slow):
                    with patch.object(chat, "stream_local", stream):
                        self.assertEqual((await client.post(f"{url}/turn", json=body)).status_code, 202)
                        if stream is slow:
                            await asyncio.wait_for(started.wait(), timeout=3)
                            queued = await client.post(f"{url}/turn", json={"content": "altro", "enqueue": True})
                            self.assertEqual(queued.status_code, 409)
                            await client.post(f"{url}/stop")
                        await client.get(f"{url}/events")
                    snapshot = (await client.get(f"{url}/events")).text
                    self.assertIn('"revision_failed": "regenerate"', snapshot)
                    state = (await client.get(url)).json()
                    self.assertEqual([m["id"] for m in state["messages"]], [user["id"], original["id"]])
                    self.assertEqual((await client.get(f"{url}/versions")).json(), [])
                    self.assertEqual(db.row("SELECT count(*) AS n FROM messages WHERE chat_id=?", (self.cid,))["n"], 2)

    async def test_interrupted_revision_recovery_and_stale_anchor_checks(self):
        first = chat.save_message(self.cid, "user", "precedente")
        latest = chat.save_message(self.cid, "user", "ultimo")
        original = chat.save_message(self.cid, "assistant", "da conservare")
        url = f"/api/chats/{self.cid}"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
            invalid = await client.post(f"{url}/turn", json={"revision": {"kind": "regenerate", "message_id": first["id"]}})
            self.assertEqual(invalid.status_code, 400)
            invalid = await client.post(f"{url}/turn", json={"revision": {"kind": "edit", "message_id": original["id"]}})
            self.assertEqual(invalid.status_code, 404)
            vid = versions.stage(self.cid, versions.RevisionRequest(kind="edit", message_id=latest["id"]))
            chat.save_message(self.cid, "user", "turno interrotto dal riavvio")
            self.assertEqual((await client.get(f"{url}/versions")).json(), [])
            self.assertEqual((await client.post(f"{url}/versions/{vid}/restore")).status_code, 404)
            versions.recover()
            versions.recover()
            self.assertEqual([m["id"] for m in chat.active_messages(self.cid)], [first["id"], latest["id"], original["id"]])

    async def test_disabled_tool_cannot_run(self):
        async def stream(payload, run):
            if "tools" not in payload:
                yield {"choices": [{"delta": {"tool_calls": [
                    {"id": "test", "function": {"name": "read_file", "arguments": "{}"}},
                ]}}]}

        with (patch.object(chat, "stream_local", stream),
              patch.object(chat.manager, "state", {"status": "ready"}),
              patch.object(tools, "execute") as execute):
            events = await self.turn("ciao", "local", tools=[], permission_mode="full")
        execute.assert_not_called()
        result = next(ev["message"] for ev in events if ev["type"] == "tool_result")
        self.assertEqual(result["meta"]["status"], "denied")

    async def test_active_turn_rejects_duplicate_and_stop_closes_stream(self):
        waiting = asyncio.Event()
        closed = asyncio.Event()

        async def stream(payload, run):
            try:
                waiting.set()
                await asyncio.Future()
                yield {}
            finally:
                closed.set()

        with (patch.object(chat, "stream_local", stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            active = asyncio.create_task(self.turn("primo", "local"))
            try:
                await asyncio.wait_for(waiting.wait(), timeout=3)
                duplicate = await self.turn("doppio", "local")
                self.assertEqual(duplicate[0]["type"], "error")
                async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
                    reply = await client.delete(f"/api/chats/{self.cid}")
                    self.assertEqual(reply.status_code, 409)
                    reply = await client.post(f"/api/chats/{self.cid}/stop")
                    self.assertEqual(reply.status_code, 200)
                await asyncio.wait_for(active, timeout=3)
            finally:
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
        self.assertTrue(closed.is_set())
        self.assertNotIn(self.cid, chat.RUNS)
        self.assertEqual([m["content"] for m in chat.history(self.cid)], ["primo"])

    async def test_knowledge_search_is_scoped_but_library_search_is_global(self):
        for project in (None, "A", "B"):
            file = self.data / f"{project}.txt"
            file.write_text("quaderno", encoding="utf-8")
            rag.ingest(file, file.name, project)
        self.assertEqual([r["name"] for r in rag.search("quaderno")], ["None.txt"])
        self.assertEqual({r["name"] for r in rag.search("quaderno", "A")}, {"None.txt", "A.txt"})
        self.assertEqual(len(await main.search_documents("quaderno")), 3)

    async def test_semantic_citations_keep_project_scope_page_and_lexical_fallback(self):
        project = (await main.create_project({"name": "Progetto privato"}))["id"]
        private = rag.ingest_upload(BytesIO(self.text_pdf("Prima pagina.", "Indennizzo delle missioni.")), "trasferte.pdf", project)
        global_doc = rag.ingest_upload(BytesIO(b"Note operative."), "note.txt", None)
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", None, "test-model")
        match = embeddings.VECTOR.pack(1, *([0] * 255))
        miss = embeddings.VECTOR.pack(0, 1, *([0] * 254))

        def encode(_, texts):
            return [match if "Indennizzo" in text or "rimborso" in text else miss for text in texts]

        with patch.object(embeddings, "installed", return_value=model), patch.object(embeddings.encoder, "encode", side_effect=encode):
            semantic_index._update_batch(model)
            self.assertEqual(rag.search("rimborso", project)[0]["page"], 2)
            self.assertEqual(rag.search("rimborso"), [])
            self.assertEqual(rag.search("rimborso", all_projects=True)[0]["doc_id"], private["id"])
            self.assertEqual(rag.search("rimborso", project, lexical_only=True), [])
            with patch.object(embeddings.encoder, "encode", side_effect=embeddings.Unavailable):
                self.assertEqual(rag.search("operative")[0]["doc_id"], global_doc["id"])
            rag.delete(private["id"])
            self.assertEqual(rag.search("rimborso", project), [])
            self.assertIsNone(db.row("SELECT 1 FROM document_vectors WHERE doc_id=?", (private["id"],)))

    async def test_image_embeddings_preserve_the_original_and_clear_on_reindex(self):
        from PIL import Image

        png = BytesIO()
        Image.new("RGB", (20, 20), "red").save(png, "PNG")
        png.seek(0)
        image = rag.ingest_upload(png, "foto.png", None)
        projector = self.data / "mmproj-Q8_0.gguf"
        projector.write_bytes(b"fixture")
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", projector, "test-model")
        vector = embeddings.VECTOR.pack(1, *([0] * 255))
        with patch.object(embeddings, "installed", return_value=model), patch.object(embeddings.encoder, "encode", return_value=[vector]) as encode:
            self.assertTrue(semantic_index._update_batch(model, modality="image"))
            self.assertTrue(encode.call_args.args[1][0]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
            hit = rag.search("rosso")[0]
            self.assertEqual((hit["doc_id"], hit["media_type"]), (image["id"], "image/png"))
            self.assertEqual(rag.original(image).read_bytes(), png.getvalue())
            rag.reindex(image["id"])
            self.assertEqual(rag.search("rosso"), [])
            self.assertTrue(semantic_index._update_batch(model, modality="image"))
            self.assertEqual(rag.search("rosso")[0]["doc_id"], image["id"])

    async def test_reference_image_search_respects_media_filter_and_project_without_importing_query(self):
        from PIL import Image

        png = BytesIO()
        Image.new("RGB", (20, 20), "red").save(png, "PNG")
        query = png.getvalue()
        project = (await main.create_project({"name": "Progetto A"}))["id"]
        private_project = (await main.create_project({"name": "Progetto B"}))["id"]
        image = rag.ingest_upload(BytesIO(query), "schema.png", project)
        private = rag.ingest_upload(BytesIO(query), "privato.png", private_project)
        text = rag.ingest_upload(BytesIO(b"Cerchio rosso."), "scheda.txt", project)
        projector = self.data / "mmproj-Q8_0.gguf"
        projector.write_bytes(b"fixture")
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", projector, "test-model")
        vector = embeddings.VECTOR.pack(1, *([0] * 255))
        with (patch.object(embeddings, "installed", return_value=model),
              patch.object(embeddings.encoder, "encode", return_value=[vector]) as encode):
            self.assertTrue(semantic_index._update_batch(model))
            self.assertTrue(semantic_index._update_batch(model, modality="image"))
            self.assertTrue(semantic_index._update_batch(model, modality="image"))
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                url = "/api/documents/search/image"
                files = {"file": ("esempio.png", query, "image/png")}
                one = (await api.post(url, params={"project_id": project, "media": "image"}, files=files)).json()
                self.assertEqual((one["method"], one["semantic"]), ("image", "ready"))
                self.assertEqual([hit["doc_id"] for hit in one["hits"]], [image["id"]])
                self.assertTrue(encode.call_args.args[1][0]["content"][0]["image_url"]["url"].startswith("data:image/jpeg"))
                cross = (await api.post(url, params={"project_id": project, "media": "text"}, files=files)).json()
                self.assertEqual([hit["doc_id"] for hit in cross["hits"]], [text["id"]])
                both = (await api.post(url, params={"media": "image"}, files=files)).json()
                self.assertEqual({hit["doc_id"] for hit in both["hits"]}, {image["id"], private["id"]})
                audio = (await api.post(url, params={"media": "audio"}, files=files)).json()
                self.assertEqual((audio["semantic"], audio["hits"]), ("empty_index", []))
                invalid = await api.post(url, files={"file": ("falso.png", b"non immagine", "image/png")})
                self.assertEqual(invalid.status_code, 400)
                self.assertEqual(db.row("SELECT count(*) AS n FROM documents")["n"], 3)

    async def test_reference_clip_search_uses_the_selected_video_track_and_releases_the_upload(self):
        project = (await main.create_project({"name": "Progetto A"}))["id"]
        other = (await main.create_project({"name": "Progetto B"}))["id"]
        text = rag.ingest_upload(BytesIO(b"Campanello e pannello di controllo."), "scheda.txt", project)
        rag.ingest_upload(BytesIO(b"Campanello privato."), "privato.txt", other)
        projector = self.data / "mmproj-Q8_0.gguf"
        projector.touch()
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", projector, "test-model")
        vector = embeddings.VECTOR.pack(1, *([0] * 255))
        payload = b"video di riferimento"

        def part(path, start, end, mime, sha, *, soundtrack):
            self.assertEqual((start, end, mime), (2000, 5000, "video/mp4"))
            self.assertEqual((path.read_bytes(), sha), (payload, hashlib.sha256(payload).hexdigest()))
            return {"content": [{"type": "input_audio" if soundtrack else "input_video"}]}

        with (patch.object(embeddings, "installed", return_value=model),
              patch.object(embeddings.encoder, "encode", side_effect=lambda _, items: [vector] * len(items)) as encode,
              patch.object(media_clips, "_duration_ms", return_value=5000) as duration,
              patch.object(media_clips, "input_part", side_effect=part) as decode):
            self.assertTrue(semantic_index._update_batch(model))
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                url = "/api/documents/search/clip"
                files = {"file": ("esempio.mp4", payload, "video/mp4")}
                params = {"project_id": project, "media": "text", "start_ms": 2000, "duration_ms": 8000}
                for track, modality in (("visual", "video"), ("soundtrack", "audio")):
                    response = await api.post(url, params={**params, "track": track}, files=files)
                    self.assertEqual(response.status_code, 200, response.text)
                    report = response.json()
                    self.assertEqual((report["method"], report["semantic"]), (modality, "ready"))
                    self.assertEqual(report["query_clip"], {"track": track, "start_ms": 2000, "end_ms": 5000})
                    self.assertEqual([hit["doc_id"] for hit in report["hits"]], [text["id"]])
                    self.assertEqual(encode.call_args.args[1][0]["content"][0]["type"], f"input_{modality}")
                    self.assertEqual(duration.call_args.kwargs["soundtrack"], track == "soundtrack")
                    self.assertFalse(decode.call_args.args[0].exists())
                encode.side_effect = embeddings.RejectedMedia
                report = (await api.post(url, params=params, files=files)).json()
                self.assertEqual((report["method"], report["semantic"], report["hits"]),
                                 ("video", "unsupported_clip", []))
                self.assertEqual(db.row("SELECT count(*) AS n FROM documents")["n"], 2)

    async def test_reference_clip_rejects_bad_formats_sizes_and_intervals_before_encoding(self):
        with (patch.object(media_clips, "MAX_REFERENCE_BYTES", 16),
              patch.object(media_clips, "_duration_ms", return_value=1000),
              patch.object(media_clips, "input_part") as decode):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                url = "/api/documents/search/clip"
                for name, payload, params, expected in (
                    ("foto.png", b"fixture", {}, 400),
                    ("video.mp4", b"x" * 17, {}, 413),
                    ("video.mp4", b"fixture", {"duration_ms": 13000}, 400),
                    ("audio.wav", b"fixture", {"start_ms": 1000}, 400),
                    ("audio.wav", b"fixture", {"track": "soundtrack"}, 400),
                    ("audio.wav", b"fixture", {"start_ms": -1}, 422),
                ):
                    with self.subTest(name=name, params=params):
                        response = await api.post(url, params=params, files={"file": (name, payload)})
                        self.assertEqual(response.status_code, expected, response.text)
            decode.assert_not_called()

    async def test_text_search_report_explains_fallback_without_changing_list_response(self):
        document = rag.ingest_upload(BytesIO(b"Cerchio rosso."), "esempio.txt", None)
        with patch.object(embeddings, "installed", return_value=None):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                url = "/api/documents/search"
                plain = (await api.get(url, params={"q": "rosso"})).json()
                report = (await api.get(url, params={"q": "rosso", "report": True})).json()
                self.assertEqual([row["doc_id"] for row in plain], [document["id"]])
                self.assertEqual(report, {"hits": plain, "method": "lexical", "semantic": "missing_model"})
                explicit = (await api.get(url, params={"q": "rosso", "report": True, "mode": "lexical", "media": "image"})).json()
                self.assertEqual(explicit, {"hits": [], "method": "lexical", "semantic": "not_requested"})

    async def test_embedding_model_selection_prefers_available_multimodal_package(self):
        old = self.data / "models"
        old.mkdir()
        multimodal = self.data / "secondo"
        multimodal.mkdir()
        for folder in (old, multimodal):
            with (folder / "embeddinggemma-2-Q8_0.gguf").open("wb") as file:
                file.truncate(1_100_000)
        (multimodal / "mmproj-Q8_0.gguf").touch()
        with (patch.object(embeddings, "DATA_DIR", self.data),
              patch.object(embeddings, "load_settings", return_value={"model_dirs": [str(multimodal)]})):
            self.assertEqual(embeddings.installed().path.parent, multimodal)
            self.assertIsNotNone(embeddings.installed().projector)

    async def test_media_search_returns_the_matching_interval_with_project_scope(self):
        project = (await main.create_project({"name": "Registrazioni"}))["id"]
        await main.update_chat(self.cid, {"project_id": project})
        other = (await main.create_chat({}))["id"]
        model_path = self.data / "embeddinggemma-2-Q8_0.gguf"
        projector = self.data / "mmproj-Q8_0.gguf"
        projector.touch()
        model = embeddings.Model(model_path, projector, "test-model")
        match = embeddings.VECTOR.pack(1, *([0] * 255))
        miss = embeddings.VECTOR.pack(0, 1, *([0] * 254))
        intervals = [(0, 20_000), (17_000, 32_000)]
        with (patch.object(embeddings, "installed", return_value=model),
              patch.object(embeddings.encoder, "encode", side_effect=[[miss], [match], [match], [match], [match]]),
              patch.object(media_clips, "segments", return_value=("audio/wav", intervals)),
              patch.object(media_clips, "binaries", return_value=("ffmpeg", "ffprobe")),
              patch.object(media_clips, "input_part", return_value={"content": []}) as decode):
            audio = rag.ingest_upload(BytesIO(b"media-test"), "riunione.wav", project)
            self.assertTrue(semantic_index._update_batch(model, modality="clip"))
            self.assertTrue(semantic_index._update_batch(model, modality="clip"))
            self.assertEqual(decode.call_args.args[1:3], (17_000, 32_000))
            self.assertEqual(rag.search("tessere"), [])
            result = rag.search("tessere", project)[0]
            self.assertEqual((result["doc_id"], result["start_ms"], result["end_ms"]), (audio["id"], 17_000, 32_000))
            self.assertEqual(rag.search("riunione", project, lexical_only=True)[0]["start_ms"], 0)
            evidence = await tools.knowledge_search(tools.Ctx(chat_id=self.cid, project={"id": project}), "tessere")
            source = evidence.sources[0]
            self.assertEqual((source["start_ms"], source["end_ms"]), (17_000, 32_000))
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                url = f"/api/documents/{audio['id']}/original"
                response = await api.get(url, params={"chat_id": self.cid}, headers={"Range": "bytes=0-4"})
                self.assertEqual((response.status_code, response.content, response.headers["content-type"]), (206, b"media", "audio/wav"))
                self.assertEqual((await api.get(url, params={"chat_id": other})).status_code, 404)
            rag.reindex(audio["id"])
            self.assertEqual(db.rows("SELECT * FROM document_vectors WHERE doc_id=?", (audio["id"],)), [])
            rag.delete(audio["id"])
            self.assertEqual(db.rows("SELECT * FROM document_media WHERE doc_id=?", (audio["id"],)), [])

    async def test_video_can_add_sound_to_an_existing_index_and_rank_both_tracks(self):
        project = (await main.create_project({"name": "Archivio video"}))["id"]
        projector = self.data / "mmproj-Q8_0.gguf"
        projector.touch()
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", projector, "test-model")
        scene = embeddings.VECTOR.pack(1, *([0] * 255))
        sound = embeddings.VECTOR.pack(0, 1, *([0] * 254))
        video_segment = {"content": [{"type": "input_video"}]}
        audio_segment = {"content": [{"type": "input_audio"}]}

        def encode(_, inputs):
            return [sound if item == audio_segment or "campanello" in item else scene for item in inputs]

        with (patch.object(embeddings, "installed", return_value=model),
              patch.object(embeddings.encoder, "encode", side_effect=encode),
              patch.object(semantic_index, "find_llama_server", return_value="llama-server"),
              patch.object(media_clips, "segments", return_value=("video/mp4", [(0, 12_000)])),
              patch.object(media_clips, "binaries", return_value=("ffmpeg", "ffprobe")),
              patch.object(media_clips, "soundtrack_present", side_effect=[True, False]),
              patch.object(media_clips, "input_part", side_effect=[video_segment, audio_segment]) as decode):
            video = rag.ingest_upload(BytesIO(b"video-con-audio"), "filmato.mp4", project)
            silent = rag.ingest_upload(BytesIO(b"video-muto"), "muto.mp4", project)
            self.assertTrue(semantic_index._update_batch(model, modality="clip"))
            self.assertEqual(rag.search("immagine", project)[0]["matched_track"], "visual")
            self.assertEqual(semantic_index.status()["probing"], 2)
            self.assertTrue(semantic_index._discover_soundtrack())
            self.assertTrue(semantic_index._discover_soundtrack())
            self.assertEqual(db.row("SELECT media_soundtrack FROM documents WHERE id=?", (silent["id"],))["media_soundtrack"], 0)
            self.assertTrue(semantic_index._update_batch(model, modality="soundtrack"))
            self.assertTrue(decode.call_args.kwargs["soundtrack"])
            self.assertFalse(semantic_index._update_batch(model, modality="soundtrack"))
            self.assertEqual(semantic_index.status()["probing"], 0)
            self.assertEqual(rag.search("campanello"), [])
            result = rag.search("campanello", project)
            self.assertEqual([hit["doc_id"] for hit in result], [video["id"]])
            self.assertEqual((result[0]["matched_track"], result[0]["end_ms"]), ("soundtrack", 12_000))
            self.assertEqual(rag.search("immagine", project)[0]["matched_track"], "visual")
            evidence = await tools.knowledge_search(tools.Ctx(chat_id=self.cid, project={"id": project}), "campanello")
            self.assertIn("audio del video 00:00–00:12", evidence.text)
            self.assertEqual(evidence.sources[0]["matched_track"], "soundtrack")
            rag.reindex(video["id"])
            self.assertIsNone(db.row("SELECT media_soundtrack FROM documents WHERE id=?", (video["id"],))["media_soundtrack"])
            self.assertIsNone(db.row("SELECT 1 FROM document_soundtrack_vectors WHERE doc_id=?", (video["id"],)))

    @staticmethod
    def text_pdf(*lines) -> bytes:
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        writer = PdfWriter()
        font = writer._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }))
        for line in lines:
            page = writer.add_blank_page(width=595, height=842)
            page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 16 Tf 50 740 Td ({line}) Tj ET".encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(stream)
        data = BytesIO()
        writer.write(data)
        return data.getvalue()

    async def test_document_upload_keeps_same_names_separate_and_scopes_original(self):
        project = await main.create_project({"name": "Prova"})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        other = (await main.create_chat({}))["id"]
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            doc_ids = []
            for content in (b"VERSIONE-UNO", b"VERSIONE-DUE"):
                response = await api.post("/api/documents", data={"project_id": project["id"]},
                                          files={"file": ("memoria.txt", content)})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["name"], "memoria.txt")
                doc_ids.append(response.json()["id"])
            first, second = doc_ids
            for did, content in zip(doc_ids, (b"VERSIONE-UNO", b"VERSIONE-DUE"), strict=True):
                read = await api.get(f"/api/documents/{did}/original", params={"chat_id": self.cid})
                self.assertEqual(read.content, content)
                self.assertIn("attachment", read.headers["content-disposition"])
                self.assertEqual((await api.get(f"/api/documents/{did}/original", params={"chat_id": other})).status_code, 404)
            self.assertEqual((await api.post("/api/documents", data={"project_id": "inesistente"},
                                            files={"file": ("dati.txt", b"IGNORATO")})).status_code, 404)
            self.assertNotEqual(db.row("SELECT path FROM documents WHERE id=?", (first,)),
                                db.row("SELECT path FROM documents WHERE id=?", (second,)))
            await api.delete(f"/api/documents/{first}")
            self.assertEqual((await api.get(f"/api/documents/{second}/original")).content, b"VERSIONE-DUE")
            path = Path(db.row("SELECT path FROM documents WHERE id=?", (second,))["path"])
            path.write_bytes(b"MODIFICATO")
            self.assertEqual((await api.get(f"/api/documents/{second}/original")).status_code, 409)

    async def test_pdf_source_has_verified_page_and_stays_in_history(self):
        pdf = self.text_pdf("Frontespizio della guida", "TERMOSTATO K6: soglia 42 gradi", "Convalida conclusa")
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            uploaded = await api.post("/api/documents", files={"file": ("guida.pdf", pdf)})
            self.assertEqual(uploaded.status_code, 200, uploaded.text)
            did = uploaded.json()["id"]
            original = await api.get(f"/api/documents/{did}/original", params={"chat_id": self.cid})
            self.assertEqual(original.content, pdf)
            self.assertIn("inline", original.headers["content-disposition"])
            self.assertEqual(original.headers["content-type"], "application/pdf")

            async def local_stream(payload, run):
                last = payload["messages"][-1]
                if last["role"] == "user":
                    delta = {"tool_calls": [{"id": "call_docs", "function": {
                        "name": "knowledge_search", "arguments": '{"query":"termóstatO"}',
                    }}]}
                else:
                    self.assertIn("guida.pdf · pagina 2", last["content"])
                    self.assertNotIn("Frontespizio", last["content"])
                    self.assertIn("#doc-", last["content"])
                    delta = {"content": "La soglia è 42 gradi."}
                yield {"choices": [{"delta": delta}]}

            with (patch.object(chat, "stream_local", local_stream),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                await self.turn("Qual è la soglia del termostato?", "local", tools=["knowledge"])
            study = next(m for m in chat.history(self.cid) if m["name"] == "knowledge_search")
            source = study["meta"]["sources"][0]
            self.assertEqual((source["doc_id"], source["page"], source["snippet"]), (did, 2, "TERMOSTATO K6: soglia 42 gradi"))
            self.assertTrue(source["has_original"])
            await api.delete(f"/api/documents/{did}")
            self.assertEqual((await api.get(f"/api/documents/{did}/original")).status_code, 404)
            self.assertEqual(next(m for m in chat.history(self.cid) if m["id"] == study["id"])["meta"]["sources"], [source])

    async def test_reindex_legacy_pdf_requires_identical_contents(self):
        rag.UPLOADS_DIR.mkdir()
        path = rag.UPLOADS_DIR / "originale.pdf"
        path.write_bytes(self.text_pdf("FRONTE", "Soglia dello strumento"))
        indexed = rag.chunk(rag.extract_text(path))
        ids = ("originale-valido", "indice-slegato")
        c = db.conn()
        with c:
            for did in ids:
                c.execute("INSERT INTO documents(id,name,path,size,chunks) VALUES(?,?,?,?,?)",
                          (did, "originale.pdf", str(path), path.stat().st_size, 1))
            c.execute("INSERT INTO chunks(text,doc_id,project_id,ord) VALUES(?,?,?,?)", (indexed[0], ids[0], "", 0))
            c.execute("INSERT INTO chunks(text,doc_id,project_id,ord) VALUES(?,?,?,?)", ("Altro documento", ids[1], "", 0))
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            rejected = await api.post(f"/api/documents/{ids[1]}/reindex")
            self.assertEqual(rejected.status_code, 400, rejected.text)
            self.assertIsNone(db.row("SELECT sha256 FROM documents WHERE id=?", (ids[1],))["sha256"])
            good = await api.post(f"/api/documents/{ids[0]}/reindex")
            self.assertEqual(good.status_code, 200, good.text)
            self.assertEqual(rag.search("soglia")[0]["page"], 2)
            await api.delete(f"/api/documents/{ids[1]}")
            self.assertTrue(path.exists())

    async def test_pdf_reindex_retries_ocr_and_preserves_a_working_index_on_failure(self):
        pdf = self.text_pdf("Testo incorporato Zafferano", "", "")
        recognized = "Il regolatore richiede 42 bar"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with patch.object(rag.pdf_ocr, "recognize", return_value={}) as offline:
                uploaded = await api.post("/api/documents", files={"file": ("misto.pdf", pdf)})
            self.assertEqual(uploaded.status_code, 200, uploaded.text)
            self.assertEqual(offline.call_args.args[1], [2, 3])
            doc = uploaded.json()
            self.assertEqual((doc["ocr_pages"], doc["ocr_pending"], doc["chunks"]), (0, 2, 1))
            self.assertFalse(rag.search("zafferano")[0]["ocr"])

            path = f"/api/documents/{doc['id']}/reindex"
            with patch.object(rag.pdf_ocr, "recognize", return_value={2: recognized, 3: ""}):
                updated = await api.post(path)
            self.assertEqual(updated.status_code, 200, updated.text)
            self.assertEqual((updated.json()["ocr_pages"], updated.json()["ocr_pending"]), (1, 0))
            hit = rag.search("regolatore")[0]
            self.assertEqual((hit["page"], hit["ocr"], hit["text"]), (2, 1, recognized))
            evidence = await tools.knowledge_search(tools.Ctx(chat_id=self.cid, project=None), "regolatore")
            self.assertEqual((evidence.sources[0]["page"], evidence.sources[0]["ocr"]), (2, True))
            self.assertIn("testo riconosciuto con OCR", evidence.text)

            with patch.object(rag.pdf_ocr, "recognize", return_value={}):
                failed = await api.post(path)
            self.assertEqual(failed.status_code, 400, failed.text)
            self.assertEqual(rag.search("regolatore"), [hit])

    async def test_workspace_pdf_ocr_passes_authorized_text_to_chat_and_reads_one_page(self):
        project = await main.create_project({"folder_policy": {
            "default_access": "none", "rules": [{"path": "allegati", "access": "read"}],
        }})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        ctx = tools.Ctx(self.cid, project)
        pdf = self.text_pdf("Indice incorporato", "")
        path = workspace.save_upload(ctx.root, "scansione.pdf", pdf)
        (ctx.root / "privato.pdf").write_bytes(pdf)
        recognized = "Il regolatore richiede 42 bar"

        def recognize(snapshot, pages, *, cancelled):
            self.assertNotEqual(snapshot, ctx.root / path)
            self.assertEqual(snapshot.read_bytes(), pdf)
            self.assertEqual(pages, [2])
            return {2: recognized}

        async def local_stream(payload, run):
            text = payload["messages"][-1]["content"]
            self.assertIn("[pagina 2 · OCR]\n" + recognized, text)
            self.assertNotIn("privato.pdf", text)
            yield {"choices": [{"delta": {"content": "42 bar"}}]}

        with (patch.object(rag.pdf_ocr, "recognize", side_effect=recognize) as ocr,
              patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            events = [ev async for ev in chat.run_turn(
                self.cid, "Leggi il PDF", [], {"model": "local"}, [{"path": path}],
            )]
            self.assertFalse(any(ev["type"] == "error" for ev in events))
            stored = chat.history(self.cid)[0]
            self.assertIn(recognized, stored["meta"]["extra"])
            source = next(item for item in stored["meta"]["sources"] if item["page"] == 2)
            self.assertIn(source["ref"], stored["meta"]["extra"])
            self.assertEqual(source["snippet"], recognized)
            self.assertTrue(source["ocr"])
            selected = await tools.execute("read_file", {"path": path, "page": 2}, ctx)
            self.assertIn("[PDF di 2 pagine]", selected.text)
            self.assertIn(recognized, selected.text)
            self.assertNotIn("Indice incorporato", selected.text)
            self.assertEqual(selected.sources[0]["ref"], source["ref"])
            with self.assertRaises(PermissionError):
                await tools.execute("read_file", {"path": "privato.pdf", "page": 2}, ctx)
            with self.assertRaises(ValueError):
                await tools.execute("read_file", {"path": path, "page": 3}, ctx)
            with self.assertRaises(PermissionError):
                chat.build_extras("", [{"path": "privato.pdf"}], ctx.root, project=project)
            self.assertEqual(ocr.call_count, 2)
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                url = f"/api/chats/{self.cid}/workspace/file"
                params = {"path": path, "page": 2, "sha256": source["sha256"]}
                preview = await api.get(url, params=params)
                self.assertEqual(preview.json()["text"], recognized)
                await main.update_project(project["id"], {"folder_policy": {"default_access": "none"}})
                self.assertEqual((await api.get(url, params=params)).status_code, 404)
                self.assertEqual(ocr.call_count, 3)
                await main.update_project(project["id"], {"folder_policy": {"default_access": "read"}})
                (ctx.root / path).write_bytes(self.text_pdf("Indice incorporato", "Contenuto successivo"))
                self.assertEqual((await api.get(url, params=params)).status_code, 409)
                self.assertEqual(ocr.call_count, 3)
                self.assertEqual(chat.history(self.cid)[0]["meta"]["sources"][1]["snippet"], recognized)

    async def test_large_attachment_keeps_later_pages_available_after_compaction_and_branching(self):
        project = await main.create_project({"folder_policy": {
            "default_access": "none", "rules": [{"path": "allegati", "access": "read"}],
        }})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        root = tools.Ctx(self.cid, project).root
        prefix = "Registrazione periodica della macchina senza modifiche " * 12
        pdf = self.text_pdf(*([prefix] * 71), "Pagina finale. Matricola ZEBRA-7804.")
        path = workspace.save_upload(root, "inventario.pdf", pdf)
        prompts = []

        async def local_stream(payload, run):
            prompts.append(payload["messages"][-1]["content"])
            yield {"choices": [{"delta": {"content": "Risposta di prova."}}]}

        options = {"model": "local", "tools": []}
        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready", "n_ctx": 4096})):
            events = [ev async for ev in chat.run_turn(self.cid, "Leggi pagina 72 di inventario.pdf", [],
                                                       options, [{"path": path}])]
            self.assertFalse(any(ev["type"] == "error" for ev in events))
            self.assertIn(f"{path} · pagina 72", prompts[-1])
            self.assertIn("ZEBRA-7804", prompts[-1])
            self.assertNotIn(prefix, prompts[-1])
            message = chat.history(self.cid)[0]
            source = chat.history(self.cid)[-1]["meta"]["sources"][0]
            self.assertEqual((source["page"], source["snippet"]), (72, "Pagina finale. Matricola ZEBRA-7804."))
            self.assertIn(source["ref"], prompts[-1])
            self.assertNotIn("ZEBRA-7804", message["meta"]["extra"])
            db.execute("UPDATE messages SET compacted=1 WHERE chat_id=?", (self.cid,))
            await self.turn("Quale matricola si trova nell'inventario.pdf?", "local", tools=[])
            self.assertIn("ZEBRA-7804", prompts[-1])

            other = (await main.create_chat({}))["id"]
            self.assertFalse(attachment_context.retrieve(other, "ZEBRA", message["id"]))
            await main.update_project(project["id"], {"folder_policy": {"default_access": "none"}})
            await self.turn("Leggi pagina 72 di inventario.pdf", "local", tools=[])
            self.assertNotIn("ZEBRA-7804", prompts[-1])
            await main.update_project(project["id"], {"folder_policy": {"default_access": "read"}})

            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                branch = await api.post(f"/api/chats/{self.cid}/branch", json={"copy_workspace": False})
                self.assertEqual(branch.status_code, 201, branch.text)
                branch_id = branch.json()["id"]
                response = await api.delete(f"/api/chats/{self.cid}")
                self.assertEqual(response.status_code, 200, response.text)
                copied = attachment_context.retrieve(branch_id, "pagina 72", "")
                self.assertIn("ZEBRA-7804", copied[0]["text"])
                response = await api.delete(f"/api/chats/{branch_id}")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(db.rows("SELECT * FROM attachment_passages"), [])

    async def test_attachment_semantic_recall_uses_active_scope_and_latest_folder_permissions(self):
        project = await main.create_project({"folder_policy": {"default_access": "read"}})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        boilerplate = "Controllo periodico della macchina prima della chiusura. " * 4
        passage = "Gli indennizzi delle missioni richiedono giustificativi."
        pdf = rag.PdfText(48, {**dict.fromkeys(range(1, 48), boilerplate), 48: passage}, {}, set(), "a" * 64)
        attached = chat.save_message(self.cid, "user", "Archivia il documento", passages=attachment_context.passages("manuale.pdf", pdf))
        question = "Come farmi restituire i soldi del viaggio?"
        latest = chat.save_message(self.cid, "user", question)
        db.execute("UPDATE messages SET compacted=1 WHERE id=?", (attached["id"],))
        other = (await main.create_chat({}))["id"]
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", None, "test-model")
        match = embeddings.VECTOR.pack(1, *([0] * 255))
        miss = embeddings.VECTOR.pack(0, 1, *([0] * 254))

        def encode(_, texts):
            return [match if "indennizzi" in text or "soldi" in text else miss for text in texts]

        with patch.object(embeddings, "installed", return_value=model), patch.object(embeddings.encoder, "encode", side_effect=encode):
            hits = attachment_context.retrieve(self.cid, question, latest["id"])
            source = attachment_context.render(hits, 16_000).sources[0]
            self.assertEqual((source["page"], source["snippet"], source["sha256"]), (48, passage, pdf.sha256))
            self.assertFalse(attachment_context.retrieve(other, question, latest["id"]))
            db.execute("UPDATE messages SET active=0 WHERE id=?", (attached["id"],))
            self.assertFalse(attachment_context.retrieve(self.cid, question, latest["id"]))
            db.execute("UPDATE messages SET active=1 WHERE id=?", (attached["id"],))
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                branch = await api.post(f"/api/chats/{self.cid}/branch", json={"copy_workspace": False})
                self.assertEqual(branch.status_code, 201)
                branch_id = branch.json()["id"]
                await api.delete(f"/api/chats/{self.cid}")
                self.assertEqual(attachment_context.retrieve(branch_id, question, "")[0]["page"], 48)
                await api.delete(f"/api/chats/{branch_id}")
                self.assertFalse(db.rows("SELECT * FROM attachment_vectors"))

    async def test_inline_attachment_recall_after_compaction_and_revocation_during_lookup(self):
        project = await main.create_project({"folder_policy": {"default_access": "read"}})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        pdf = rag.PdfText(1, {1: "I giustificativi delle missioni servono per richiedere indennità."}, {}, set(), "b" * 64)
        attached = chat.save_message(self.cid, "user", "Leggi", passages=attachment_context.passages("breve.pdf", pdf, inline=True))
        user = chat.save_message(self.cid, "user", "Farmi restituire i soldi del viaggio")
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", None, "test-model")
        vector = embeddings.VECTOR.pack(1, *([0] * 255))
        with patch.object(embeddings, "installed", return_value=model), patch.object(embeddings.encoder, "encode", return_value=[vector]) as encode:
            self.assertEqual(attachment_context.retrieve(self.cid, user["content"], user["id"]), [])
            encode.assert_not_called()
            db.execute("UPDATE messages SET compacted=1 WHERE id=?", (attached["id"],))
            self.assertEqual(attachment_context.retrieve(self.cid, user["content"], user["id"])[0]["page"], 1)

            def revoke(_, inputs):
                db.execute("UPDATE projects SET folder_policy=? WHERE id=?", (json.dumps({"default_access": "none"}), project["id"]))
                return [vector] * len(inputs)

            encode.side_effect = revoke
            self.assertEqual(attachment_context.retrieve(self.cid, user["content"], user["id"]), [])
            self.assertEqual(attachment_context.retrieve(self.cid, "pagina 1 di breve.pdf", user["id"]), [])

    async def test_audio_attachment_transcript_reaches_chat_and_respects_folder_permissions(self):
        project = await main.create_project({"folder_policy": {
            "default_access": "none", "rules": [{"path": "allegati", "access": "read"}],
        }})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        ctx = tools.Ctx(self.cid, project)
        path = workspace.save_upload(ctx.root, "riunione.wav", b"fixture")
        (ctx.root / "privato.wav").write_bytes(b"fixture")
        segment = audio_transcription.Segment(1, 3.25, "Riunione Aurora alle 9:30.", "S01")
        transcript = audio_transcription.Transcript("MOSS di prova", segment.text, [segment])

        async def local_stream(payload, run):
            user = payload["messages"][-1]["content"]
            self.assertIn("[00:01.00–00:03.25 · S01] Riunione Aurora alle 9:30.", user)
            self.assertNotIn('<file percorso="privato.wav">', user)
            yield {"choices": [{"delta": {"content": "La riunione Aurora è alle 9:30."}}]}

        with (patch.object(audio_transcription, "transcribe_file", return_value=transcript) as asr,
              patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            events = [ev async for ev in chat.run_turn(
                self.cid, "Leggi l'audio. @privato.wav", [], {"model": "local"}, [{"path": path}],
            )]
            self.assertFalse(any(ev["type"] == "error" for ev in events))
            stored = chat.history(self.cid)[0]
            self.assertEqual(stored["meta"]["attachments"][0]["transcribed_by"], "MOSS di prova")
            self.assertIn(segment.text, stored["meta"]["sources"][0]["snippet"])
            selected = await tools.execute("read_file", {"path": path}, ctx)
            self.assertIn(segment.text, selected.text)
            with self.assertRaises(PermissionError):
                await tools.execute("read_file", {"path": "privato.wav"}, ctx)
            with self.assertRaises(PermissionError):
                chat.build_extras("", [{"path": "privato.wav"}], ctx.root, project=project)
            self.assertEqual(asr.call_count, 2)

            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                with patch.object(audio_transcription, "transcribe", return_value=transcript) as direct:
                    result = await api.post("/api/audio/transcribe", files={"file": ("prova.wav", b"fixture")},
                                            data={"model_id": "test-asr"})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["formatted"], segment.render())
                self.assertEqual(direct.call_args.kwargs["model_id"], "test-asr")

    async def test_image_generation_publishes_only_to_allowed_new_project_paths(self):
        project = await main.create_project({"folder_policy": {
            "default_access": "none", "rules": [{"path": "immagini", "access": "write"}],
        }})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        ctx = tools.Ctx(self.cid, project)
        from PIL import Image
        image = BytesIO()
        Image.new("RGB", (256, 256), "red").save(image, "PNG")
        artifact = image_generation.GeneratedImage(image.getvalue(), 42, 256, 256, "Qwen Image di prova")
        args = {
            "prompt": "Tazza rossa", "destination": "immagini/tazza.png",
            "width": 256, "height": 256, "steps": 4,
        }
        self.assertEqual(tools.decision("generate_image", "ask"), "ask")
        self.assertFalse(any(spec["function"]["name"] == "generate_image"
                             for spec in tools.available_specs(["images"], planning=True)))
        with patch.object(image_generation, "generate", return_value=artifact) as generate:
            with self.assertRaises(PermissionError):
                await tools.execute("generate_image", {**args, "destination": "privato.png"}, ctx)
            generate.assert_not_called()
            result = await tools.execute("generate_image", args, ctx)
            self.assertEqual(result.artifacts[0]["path"], "immagini/tazza.png")
            self.assertEqual((ctx.root / "immagini/tazza.png").read_bytes(), artifact.data)
            with self.assertRaises(FileExistsError):
                await tools.execute("generate_image", args, ctx)
            generate.assert_called_once()

            async def local_stream(payload, run):
                if payload["messages"][-1]["role"] == "user":
                    delta = {"tool_calls": [{"id": "image42", "function": {
                        "name": "generate_image", "arguments": json.dumps({**args, "destination": "immagini/risposta.png"}),
                    }}]}
                else:
                    self.assertIn("immagini/risposta.png", payload["messages"][-1]["content"])
                    delta = {"content": "Immagine pronta."}
                yield {"choices": [{"delta": delta}]}

            with (patch.object(chat, "stream_local", local_stream),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                await self.turn("Genera una tazza rossa", "local", tools=["images"], permission_mode="full")
            receipt = next(message for message in chat.history(self.cid) if message["name"] == "generate_image")
            self.assertEqual(receipt["meta"]["artifacts"][0]["name"], "risposta.png")
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                reply = await api.post("/api/images/generate", json={k: v for k, v in args.items() if k != "destination"})
                self.assertEqual(reply.status_code, 200, reply.text)
                self.assertTrue(reply.json()["image"].startswith("data:image/png;base64,"))

    async def test_workspace_uses_path_components_for_files_and_uploads(self):
        root = self.data / "workspace"
        root.mkdir()
        other = self.data / "workspace-2"
        other.mkdir()
        file = other / "quaderno.txt"
        file.write_text("due", encoding="utf-8")
        with self.assertRaises(PermissionError):
            workspace.resolve_path(root, file)
        with self.assertRaises(FileNotFoundError):
            workspace.read_preview(root, str(file))
        self.assertIsNone(workspace.attachment_text(root, str(file)))
        first = workspace.save_upload(root, "quaderno.txt", b"prima versione")
        second = workspace.save_upload(root, "quaderno.txt", b"seconda versione")
        self.assertNotEqual(first, second)
        self.assertEqual(workspace.attachment_text(root, first), "prima versione")
        self.assertEqual(workspace.attachment_text(root, second), "seconda versione")

    async def test_context_breakdown_matches_prompt_and_returns_in_live_snapshots(self):
        started = asyncio.Event()
        finish = asyncio.Event()
        prompts = []
        db.execute("UPDATE chats SET summary=? WHERE id=?", ("Riassunto delle richieste precedenti", self.cid))

        async def local_stream(payload, run):
            prompts.append(payload)
            if len(prompts) == 1:
                yield {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "context_tools", "function": {
                    "name": "list_files", "arguments": "{}",
                }}]}}]}
            else:
                started.set()
                await finish.wait()
                yield {"usage": {"prompt_tokens": 640}}
                yield {"choices": [{"delta": {"content": "Risposta pronta."}}],
                       "usage": {"prompt_tokens": 650, "completion_tokens": 13}}
                yield {"timings": {"predicted_per_second": 8.5}}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready", "n_ctx": 8192, "model_name": "Test locale"}),
              patch.object(memory, "prompt", return_value=chat.Evidence("Promemoria richiamato dalla memoria", [])),
              patch.object(attachment_context, "render", return_value=chat.Evidence("Estratto pertinente dall’allegato.", []))):
            job, _ = turns.submit(self.cid, turns.TurnRequest(
                content="Controlla i documenti", options={"tools": ["files", "memory"], "permission_mode": "ask"},
            ), allow_queue=True)
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                async with aclosing(job.listen(lambda: main._chat_state(self.cid), snapshot=True)) as stream:
                    snapshot = await anext(stream)
                    self.assertTrue(snapshot["running"])
                    report = snapshot["live"]["context"]
                    self.assertEqual(report["round"], 2)
                    self.assertEqual(report["limit"], 8192)
                    self.assertEqual(report["model"], "Test locale")
                    self.assertEqual(report["estimated_input"], sum(report["parts"].values()))
                    actual_prompt = prompts[-1]
                    independently_estimated = sum(chat.estimate_message_tokens(m) for m in actual_prompt["messages"])
                    independently_estimated += len(json.dumps(actual_prompt["tools"], ensure_ascii=False)) // 3
                    self.assertEqual(report["estimated_input"], independently_estimated)
                    self.assertTrue(all(tokens > 0 for tokens in report["parts"].values()), report)
                    finish.set()
                    await asyncio.wait_for(job.task, timeout=3)
                saved = chat.active_messages(self.cid)[-1]["meta"]
                self.assertEqual(saved["context"], report)
                self.assertEqual(saved["stats"]["prompt_tokens"], 650)
                self.assertEqual(saved["stats"]["tokens"], 13)
            finally:
                finish.set()
                await turns.shutdown()

    async def test_model_comparison_sends_same_prompt_clamps_api_budget_and_counts_failures(self):
        sent = []
        endpoint = api_endpoints.save(api_endpoints.EndpointConfig(
            name="API prova", base_url="http://127.0.0.1:1234", models=["good", "fail"],
            include_usage=True, max_output_tokens=800,
        ))

        async def local_stream(payload, run):
            sent.append(payload)
            yield {"choices": [{"delta": {"reasoning": "ragionamento"}}]}
            yield {"choices": [{"delta": {"content": "Risposta locale."}}], "timings": {"prompt_n": 25, "predicted_n": 7}}

        def fake_server(request):
            payload = json.loads(request.content)
            sent.append(payload)
            if payload["model"] == "fail":
                return Response(503, json={"error": "sensibile"})
            chunk = {"choices": [{"delta": {"content": "Risposta API."}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 30, "completion_tokens": 9}}
            return Response(200, headers={"content-type": "text/event-stream"},
                            text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        state = {"status": "ready", "engine": "strata", "model_id": "test", "model_name": "Test locale", "n_ctx": 131072,
                 "params": {"context": "128k", "mtp": "on", "reserve_vram_mib": 0, "kv": "int8",
                            "extra_args": "valore privato", "expert_cache": "altro valore privato"}}
        body = {"prompt": "  Confronta il testo.  ", "models": [
            "local:strata:test", f"api:{endpoint.id}:fail", f"api:{endpoint.id}:good",
        ], "repetitions": 3}
        with (patch.object(chat, "stream_local", local_stream), patch.object(chat.manager, "state", state),
              patch.object(api_endpoints.httpx, "AsyncClient",
                           side_effect=lambda **opts: AsyncClient(transport=MockTransport(fake_server), **opts))):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                path = "/api/model-comparisons"
                invalid = await api.post(path, json={**body, "models": ["cli:codex", body["models"][2]]})
                self.assertEqual(invalid.status_code, 400)
                accepted = await api.post(path, json=body)
                self.assertEqual(accepted.status_code, 202, accepted.text)
                job = model_comparison.active
                await asyncio.wait_for(job.task, timeout=5)
                report = (await api.get(f"{path}/{job.id}")).json()
                self.assertEqual(report["status"], "done")
                self.assertEqual((await api.get(path)).json()[0]["id"], job.id)
                state["params"]["mtp"] = "off"
                saved = (await api.get(f"{path}/{job.id}")).json()
                self.assertEqual(saved, report)
        self.assertEqual(len(sent), 9)
        self.assertTrue(all(payload["messages"] == [{"role": "user", "content": "Confronta il testo."}] for payload in sent))
        self.assertTrue(all("tools" not in payload and payload["max_tokens"] == 256 for payload in sent))
        self.assertEqual([attempt["status"] for attempt in report["results"]], ["done"] * 3 + ["error"] * 3 + ["done"] * 3)
        self.assertNotIn("sensibile", json.dumps(report))
        local, remote = report["results"][0], report["results"][-1]
        self.assertEqual((local["text"], local["output_tokens"]), ("Risposta locale.", 7))
        self.assertEqual((remote["text"], remote["output_tokens"]), ("Risposta API.", 9))
        config = local["configuration"]
        self.assertEqual((config["engine"], config["context_tokens"], config["kv"]), ("strata", 131072, "int8"))
        self.assertEqual((config["mtp"], config["reserve_vram_mib"], config["reasoning"]), ("on", 0, "off"))
        self.assertTrue(config["custom_flags"])
        self.assertNotIn("expert_cache", config)
        self.assertNotIn("valore privato", json.dumps(report))
        self.assertEqual(remote["configuration"], {"protocol": "openai", "api_context_tokens": None,
                                                    "output_limit": 256, "reasoning": "provider"})
        self.assertLessEqual(remote["first_text_ms"], remote["total_ms"])
        self.assertEqual(chat.active_messages(self.cid), [])

    async def test_model_comparison_stop_preserves_finished_samples(self):
        endpoint = api_endpoints.save(api_endpoints.EndpointConfig(
            name="API prova", base_url="http://127.0.0.1:1234", models=["primo", "secondo"],
        ))
        waiting, closed = asyncio.Event(), asyncio.Event()

        async def stream(endpoint, payload, **kwargs):
            if payload["model"] == "primo":
                yield {"choices": [{"delta": {"content": "Prima prova."}}]}
            else:
                try:
                    waiting.set()
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        path = "/api/model-comparisons"
        body = {"prompt": "Rispondi brevemente.", "models": [f"api:{endpoint.id}:primo", f"api:{endpoint.id}:secondo"]}
        with patch.object(api_endpoints, "stream", stream):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                accepted = await api.post(path, json=body)
                run_id = accepted.json()["id"]
                job = model_comparison.active
                try:
                    await asyncio.wait_for(waiting.wait(), timeout=3)
                    self.assertEqual((await api.post(path, json=body)).status_code, 409)
                    self.assertEqual((await api.post(f"{path}/{run_id}/stop")).status_code, 200)
                    await asyncio.wait_for(job.task, timeout=3)
                    self.assertTrue(closed.is_set())
                    report = (await api.get(f"{path}/{run_id}")).json()
                    self.assertEqual(report["status"], "cancelled")
                    self.assertEqual([sample["text"] for sample in report["results"]], ["Prima prova."])
                    self.assertIsNone(report["results"][0]["output_tokens"])
                finally:
                    await model_comparison.shutdown()
        db.execute("UPDATE model_comparisons SET status='running' WHERE id=?", (run_id,))
        model_comparison.recover()
        self.assertEqual(model_comparison.report_for(run_id)["status"], "interrupted")

    async def test_tool_benchmark_uses_same_cases_and_round_trips_native_tool_results(self):
        seed = "001122334455"
        cases = {test.prompt: test for case, _ in tool_benchmark.CASES
                 for test in (tool_benchmark.case_for(case, seed, 1),)}
        seen = {"local": [], "api": []}
        endpoint = api_endpoints.save(api_endpoints.EndpointConfig(
            name="API strumenti", base_url="https://test.example", protocol="anthropic",
            models=["strumenti", "senza"], model_overrides={"senza": {"tools": False}}, max_output_tokens=350,
        ))

        async def local_stream(payload, run):
            messages = payload["messages"]
            test = cases[messages[0]["content"]]
            step = sum(message["role"] == "tool" for message in messages)
            if not step:
                seen["local"].append(test.prompt)
            self.assertEqual(payload["max_tokens"], 512)
            self.assertEqual(len(payload["tools"]), 3)
            if step < len(test.steps):
                tool = test.steps[step]
                args = json.dumps(tool.arguments)
                yield {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": f"local_{step}",
                        "function": {"name": tool.name, "arguments": args[:7]}}]}}]}
                yield {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": args[7:]}}]}}]}
            else:
                yield {"choices": [{"delta": {"content": test.answer}}]}
            yield {"usage": {"prompt_tokens": 30, "completion_tokens": 8}}

        def fake_server(request):
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "strumenti")
            self.assertEqual(payload["max_tokens"], 350)
            self.assertEqual(len(payload["tools"]), 3)
            messages = payload["messages"]
            test = cases[messages[0]["content"][0]["text"]]
            returned = [block for message in messages for block in message["content"] if block["type"] == "tool_result"]
            step = len(returned)
            if not step:
                seen["api"].append(test.prompt)
            else:
                self.assertEqual(returned[-1]["tool_use_id"], f"native_{step - 1}")
                self.assertEqual(json.loads(returned[-1]["content"]), test.steps[step - 1].output)
            stopped = {"type": "content_block_stop", "index": 0}
            if step < len(test.steps):
                tool = test.steps[step]
                return self.sse(
                    {"type": "content_block_start", "index": 0, "content_block": {
                        "type": "tool_use", "id": f"native_{step}", "name": tool.name, "input": tool.arguments,
                    }},
                    stopped, {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, {"type": "message_stop"},
                )
            return self.sse(
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": test.answer}},
                stopped, {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, {"type": "message_stop"},
            )

        body = {"mode": "tools", "seed": seed,
                "models": ["local:strata:test", f"api:{endpoint.id}:strumenti", f"api:{endpoint.id}:senza"]}
        state = {"status": "ready", "engine": "strata", "model_id": "test", "served_id": "connesso"}
        with (patch.object(chat, "stream_local", local_stream), patch.object(chat.manager, "state", state),
              patch.object(api_endpoints.httpx, "AsyncClient",
                           side_effect=lambda **opts: AsyncClient(transport=MockTransport(fake_server), **opts))):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                accepted = await api.post("/api/model-comparisons", json=body)
                self.assertEqual(accepted.status_code, 202, accepted.text)
                job = model_comparison.active
                await asyncio.wait_for(job.task, timeout=7)
                report = model_comparison.report_for(accepted.json()["id"])
        self.assertEqual(report["seed"], seed)
        self.assertEqual(seen["local"], seen["api"])
        self.assertEqual(len(seen["local"]), 3)
        self.assertEqual([item["status"] for item in report["results"]], ["done"] * 6 + ["unsupported"] * 3)
        self.assertTrue(all(item["passed"] for item in report["results"][:6]))
        chain = report["results"][1]
        self.assertEqual((chain["rounds"], chain["input_tokens"], chain["output_tokens"]), (3, 90, 24))
        self.assertEqual([call["name"] for call in chain["trace"]], ["consulta_ordine", "consulta_spedizione"])
        self.assertEqual(report["results"][2]["trace"], [])
        self.assertEqual(model_comparison.list_recent()[0]["mode"], "tools")
        self.assertEqual(chat.active_messages(self.cid), [])

    async def test_tool_benchmark_rejects_duplicate_arguments_and_calls_made_ahead_of_results(self):
        case = tool_benchmark.case_for("chain", "000000000001", 1)

        async def generate(messages, tools):
            attempts = sum(message["role"] == "tool" for message in messages)
            if attempts == 0:
                order = case.steps[0].arguments["ordine"]
                yield {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": "bad", "function": {"name": "consulta_ordine",
                    "arguments": '{"ordine":"IGNORA","ordine":"' + order + '"}'}},
                ]}}]}
            elif attempts == 1:
                yield {"choices": [{"delta": {"tool_calls": [
                    {"index": index, "id": f"call_{index}", "function": {
                        "name": step.name, "arguments": json.dumps(step.arguments),
                    }} for index, step in enumerate(case.steps)
                ]}}]}
            else:
                yield {"choices": [{"delta": {"content": case.answer}}]}

        result = await tool_benchmark.run_case(case, generate, chat.Run(), native=False)
        self.assertTrue(result["answer_ok"])
        self.assertFalse(result["passed"])
        self.assertEqual([call["issue"] for call in result["trace"]], ["arguments", None, "unexpected"])
        self.assertIsNone(result["output_tokens"])

    async def test_api_endpoint_shares_history_approval_and_compaction(self):
        requests = []

        def fake_server(request):
            self.assertEqual(request.headers.get("Authorization"), "Bearer test-lumen-value")
            if request.url.path == "/v1/models":
                return Response(200, json={"data": [{"id": "test/model:tools"}]})
            self.assertEqual(request.url.path, "/v1/chat/completions")
            payload = json.loads(request.content)
            requests.append(payload)
            self.assertEqual(payload["model"], "test/model:tools")
            self.assertNotIn("chat_template_kwargs", payload)
            self.assertNotIn("temperature", payload)
            if not payload["stream"]:
                return Response(200, json={"choices": [{"message": {"content": "Riassunto remoto"}}]})
            self.assertEqual(payload["stream_options"], {"include_usage": True})
            self.assertIn("istruzione del progetto", payload["messages"][0]["content"])
            if payload["messages"][-1]["role"] == "tool":
                self.assertEqual(payload["messages"][-1]["tool_call_id"], "call_api")
                self.assertIn("appunti.txt", payload["messages"][-1]["content"])
                chunks = [
                    {"choices": [{"delta": {"content": "Appunti salvati."}, "finish_reason": "stop"}]},
                    {"choices": [], "usage": {"prompt_tokens": 44, "completion_tokens": 4}},
                ]
            else:
                self.assertIn("contesto precedente", [m["content"] for m in payload["messages"]])
                self.assertIn("write_file", [s["function"]["name"] for s in payload["tools"]])
                chunks = [{
                    "choices": [{"delta": {"tool_calls": [
                        {"index": 0, "id": "call_api", "function": {
                            "name": "write_file", "arguments": '{"path":"appunti.txt","content":"prova"}',
                        }},
                    ]}, "finish_reason": "tool_calls"}],
                }]
            return Response(200, headers={"content-type": "text/event-stream"}, text=(
                "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            ))

        transport = MockTransport(fake_server)
        project = await main.create_project({"name": "Appunti", "instructions": "istruzione del progetto"})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        chat.save_message(self.cid, "user", "contesto precedente")
        for i in range(5):
            chat.save_message(self.cid, "assistant", f"risposta {i}")
            chat.save_message(self.cid, "user", f"domanda {i}")

        provider = {
            "name": "Server prova", "base_url": "http://127.0.0.1:1234",
            "key_env": "LUMEN_TEST_KEY", "models": ["test/model:tools"], "include_usage": True,
        }
        with (patch.dict("os.environ", {"LUMEN_TEST_KEY": "test-lumen-value"}),
              patch.object(api_endpoints.httpx, "AsyncClient",
                           side_effect=lambda **opts: AsyncClient(transport=transport, **opts))):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                created = await api.post("/api/endpoints", json=provider)
                self.assertEqual(created.status_code, 201)
                self.assertNotIn("test-lumen-value", created.text)
                endpoint = created.json()
                self.assertEqual(endpoint["base_url"], "http://127.0.0.1:1234/v1")
                reply = await api.post("/api/endpoints/discover", json=provider)
                self.assertEqual(reply.json(), {"models": ["test/model:tools"]})
                model = f"api:{endpoint['id']}:test/model:tools"
                output = []
                opts = {"model": model, "tools": ["files"], "permission_mode": "ask"}
                async for event in chat.run_turn(self.cid, "Crea gli appunti.", [], opts):
                    if event["type"] == "approval":
                        root = tools.Ctx(self.cid, project).root
                        self.assertFalse((root / "appunti.txt").exists())
                        reply = await api.post(f"/api/chats/{self.cid}/approve",
                                               json={"id": event["id"], "decision": "allow"})
                        self.assertTrue(reply.json()["ok"])
                    output.append(event)
                self.assertEqual([e["type"] for e in output].count("approval"), 1)
                self.assertEqual((root / "appunti.txt").read_text("utf-8"), "prova")
                self.assertFalse(any(e["type"] == "error" for e in output), output)
                summary = await api.post(f"/api/chats/{self.cid}/compact", json={"model": model})
                self.assertEqual(summary.json(), {"summary": "Riassunto remoto"})
        self.assertEqual(len(requests), 3)
        msg = chat.history(self.cid)[-1]
        self.assertEqual(msg["content"], "Appunti salvati.")
        self.assertEqual(msg["meta"]["stats"]["prompt_tokens"], 44)

    async def test_api_model_profiles_control_wire_payload_and_inherit_connection(self):
        requests = []

        def fake_server(request):
            payload = json.loads(request.content)
            requests.append(payload)
            if not payload["stream"]:
                return Response(200, json={"choices": [{"message": {"content": "Riassunto."}}]})
            delta = {"content": f"Risposta da {payload['model']}"}
            if payload["model"] == "testo":
                delta["tool_calls"] = [{"index": 0, "id": "tentativo", "function": {
                    "name": "read_file", "arguments": '{"path":"prova.txt"}',
                }}]
            chunk = {"choices": [{"delta": delta, "finish_reason": "stop"}]}
            return Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
                            headers={"content-type": "text/event-stream"})

        settings = api_endpoints.EndpointConfig(
            name="Hub test", base_url="http://127.0.0.1:1234/v1", models=["visione:free", "testo", "ereditato"],
            tools=False, vision=False, max_output_tokens=180, context_tokens=8192,
            output_token_parameter="max_completion_tokens", model_overrides={
                "visione:free": {"tools": True, "vision": True, "context_tokens": 32768,
                                 "max_output_tokens": 300, "include_usage": True},
                "testo": {"max_output_tokens": 0, "context_tokens": 0},
            },
        )
        endpoint = api_endpoints.save(settings)
        endpoint = api_endpoints.get(endpoint.id)
        transport = MockTransport(fake_server)
        image = "data:image/png;base64,ABC123"

        with (patch.object(api_endpoints, "client", side_effect=lambda *args: AsyncClient(transport=transport)),
              patch.object(tools, "execute", new_callable=AsyncMock) as execute):
            events = await self.turn("Analizza", f"api:{endpoint.id}:visione:free", tools=["files"])
            self.assertTrue(any(event["type"] == "assistant_saved" for event in events))
            events = [event async for event in chat.run_turn(
                self.cid, "Immagine di prova", [image], {"model": f"api:{endpoint.id}:visione:free"},
            )]
            self.assertFalse(any(event["type"] == "error" for event in events))
            events = await self.turn("Continua", f"api:{endpoint.id}:testo", tools=["files"])
            self.assertFalse(any(event["type"] == "tool_start" for event in events))
            execute.assert_not_awaited()
            await self.turn("Continua ancora", f"api:{endpoint.id}:ereditato")
            self.assertEqual(await api_endpoints.summarize(endpoint, "visione:free", "riassumi"), "Riassunto.")

        first, vision, text, inherited, summary = requests
        self.assertIn("tools", first)
        self.assertEqual(vision["stream_options"], {"include_usage": True})
        self.assertEqual(vision["max_completion_tokens"], 300)
        self.assertEqual(vision["messages"][-1]["content"][-1]["image_url"]["url"], image)
        self.assertNotIn(image, json.dumps(text))
        self.assertNotIn("tools", text)
        self.assertNotIn("stream_options", text)
        self.assertNotIn("max_completion_tokens", text)
        self.assertEqual(inherited["max_completion_tokens"], 180)
        self.assertEqual(summary["max_completion_tokens"], 300)
        self.assertTrue(all("max_tokens" not in request for request in requests))
        assistants = [m for m in chat.history(self.cid) if m["role"] == "assistant"]
        self.assertEqual([m["meta"]["stats"]["n_ctx"] for m in assistants], [32768, 32768, 0, 8192])

    async def test_catalog_details_use_provider_metadata_and_keep_original_response(self):
        def fake_catalog(request):
            host = request.url.host
            if host == "claude.test":
                return Response(200, json={"data": [{
                    "id": "claude-test", "display_name": "Claude test", "max_input_tokens": 90000, "max_tokens": 6000,
                    "capabilities": {"image_input": {"supported": False}, "server_tools": {"supported": True}},
                }]})
            if host == "gemini.test":
                return Response(200, json={"models": [
                    {"name": "models/gemini-chat", "displayName": "Gemini test", "inputTokenLimit": 110000,
                     "outputTokenLimit": 10000, "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-emb", "supportedGenerationMethods": ["embedContent"]},
                ]})
            return Response(200, json={"data": [{
                "id": "forge/vision", "name": "Forge vision", "context_length": 40000,
                "architecture": {"input_modalities": ["text", "image"]},
                "supported_parameters": ["temperature"], "top_provider": {"max_completion_tokens": 4000},
            }]})

        transport = MockTransport(fake_catalog)
        route = "/api/endpoints/discover"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with patch.object(api_endpoints, "client", side_effect=lambda *args: AsyncClient(transport=transport)):
                for protocol, url, mid, fields in (
                    ("anthropic", "https://claude.test", "claude-test",
                     {"vision": False, "context_tokens": 90000, "max_output_tokens": 6000}),
                    ("gemini", "https://gemini.test", "gemini-chat",
                     {"context_tokens": 110000, "max_output_tokens": 10000}),
                    ("openai", "https://openrouter.ai/api/v1", "forge/vision",
                     {"vision": True, "tools": False, "context_tokens": 40000, "max_output_tokens": 4000}),
                    ("openai", "https://generic.test/v1", "forge/vision", {}),
                ):
                    payload = {"name": "Catalogo", "protocol": protocol, "base_url": url}
                    simple = await api.post(route, json=payload)
                    self.assertEqual(simple.json(), {"models": [mid]})
                    details = await api.post(f"{route}?details=true", json=payload)
                    self.assertEqual(details.status_code, 200)
                    self.assertEqual(details.json()["catalog"][0]["profile"], fields)
            invalid = await api.post("/api/endpoints", json={
                "name": "Catalogo", "base_url": "http://127.0.0.1:1234", "models": ["test"],
                "model_overrides": {"estraneo": {"tools": False}},
            })
            self.assertEqual(invalid.status_code, 422)
    async def test_api_endpoint_validates_destination_and_keeps_secret_in_environment(self):
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = await api.post("/api/endpoints", json={
                "name": "Remoto", "base_url": "http://example.test/v1",
                "key_env": "MY_KEY", "models": ["model"],
            })
            self.assertEqual(response.status_code, 422)
            response = await api.post("/api/endpoints/discover", json={
                "name": "Locale", "base_url": "http://localhost:1234/v1",
                "key_env": "LUMEN_TEST_INEXISTENT",
            })
            self.assertEqual(response.status_code, 400)
            self.assertIn("LUMEN_TEST_INEXISTENT", response.json()["detail"])
        self.assertEqual(api_endpoints.list_endpoints(), [])

    async def test_detach_reattach_approval_and_queue(self):
        approval_requested = asyncio.Event()
        observed = []
        requests = []
        activity = await self.enterAsyncContext(aclosing(turns.listen_activity()))
        self.assertEqual(await anext(activity), [])

        async def local_stream(payload, run):
            last = payload["messages"][-1]
            requests.append(last["content"])
            if last["role"] == "user" and last["content"] == "primo":
                yield {"choices": [{"delta": {"tool_calls": [
                    {"id": "call_background", "function": {
                        "name": "write_file", "arguments": '{"path":"appunti.txt","content":"prova"}',
                    }},
                ]}}]}
            else:
                yield {"choices": [{"delta": {"content": "risposta " + last["role"]}}]}

        body = {"content": "primo", "options": {"tools": ["files"], "permission_mode": "ask"}}
        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                reply = await api.post(f"/api/chats/{self.cid}/turn", json=body)
                self.assertEqual(reply.status_code, 202)
                job = turns.JOBS[self.cid]
                load_state = lambda: main._chat_state(self.cid)

                async def first_view():
                    async for event in job.listen(load_state, snapshot=False):
                        if event["type"] == "approval":
                            approval_requested.set()
                            return

                try:
                    await asyncio.wait_for(first_view(), timeout=3)
                    self.assertTrue(approval_requested.is_set())
                    self.assertFalse(job.task.done())
                    active = (await asyncio.wait_for(anext(activity), timeout=3))[0]
                    self.assertEqual(active, {"id": self.cid, "title": "primo", "project": None,
                                              "status": "approval", "queued": 0})
                    duplicate = await api.post(f"/api/chats/{self.cid}/turn", json={"content": "doppio"})
                    self.assertEqual(duplicate.status_code, 409)
                    queue = await api.post(f"/api/chats/{self.cid}/turn", json={"content": "in coda", "enqueue": True})
                    self.assertEqual(queue.json(), {"queued": True})
                    queued = await asyncio.wait_for(anext(activity), timeout=3)
                    self.assertEqual(queued, [{**active, "queued": 1}])
                    async with aclosing(turns.listen_activity()) as reconnected:
                        self.assertEqual(await anext(reconnected), queued)
                    item = job.queue_state()["queue_items"][0]
                    route = f"/api/chats/{self.cid}/queue/{item['id']}"
                    other = (await main.create_chat({}))["id"]
                    self.assertEqual((await api.get(f"/api/chats/{other}/queue/{item['id']}")).status_code, 404)
                    draft = (await api.get(route)).json()
                    self.assertEqual(draft["content"], "in coda")
                    edit = {"content": "in coda corretto", "version": draft["version"]}
                    self.assertEqual((await api.put(route, json={**edit, "content": " "})).status_code, 400)
                    self.assertEqual((await api.put(route, json=edit)).status_code, 200)
                    self.assertEqual((await api.put(route, json={**edit, "content": "da un’altra finestra"})).status_code, 409)
                    self.assertEqual(job.events[-1]["queue_items"], [{**item, "preview": "in coda corretto"}])
                    extra = await api.post(f"/api/chats/{self.cid}/turn", json={"content": "da rimuovere", "enqueue": True})
                    self.assertEqual(extra.json(), {"queued": True})
                    extra_id = job.queue_state()["queue_items"][-1]["id"]
                    self.assertEqual((await api.delete(f"/api/chats/{self.cid}/queue/{extra_id}")).status_code, 200)
                    state = main._chat_state(self.cid)
                    self.assertTrue(state["running"])
                    self.assertNotIn("in coda", [m["content"] for m in state["messages"]])

                    async def second_view():
                        async for event in job.listen(load_state, snapshot=True):
                            observed.append(event["type"])
                            if event["type"] == "snapshot":
                                self.assertEqual(event["queued"], 1)
                                self.assertEqual(event["queue_items"][0]["preview"], "in coda corretto")
                                approval_id = event["live"]["approval"]["id"]
                                self.assertNotEqual(approval_id, "call_background")
                                reply = await api.post(f"/api/chats/{self.cid}/approve",
                                                       json={"id": approval_id, "decision": "allow"})
                                self.assertTrue(reply.json()["ok"])

                    await asyncio.wait_for(second_view(), timeout=3)
                    self.assertEqual(await asyncio.wait_for(anext(activity), timeout=3), [])
                    finished = await api.get(f"/api/chats/{self.cid}/events")
                    self.assertIn('"running": false', finished.text)
                    self.assertEqual(requests[0], "primo")
                    self.assertIn("appunti.txt", requests[1])
                    self.assertEqual(requests[2:], ["in coda corretto"])
                    self.assertEqual((await api.delete(route)).status_code, 404)
                    self.assertEqual(observed[0], "snapshot")
                    self.assertIn("approval_closed", observed)
                    self.assertEqual(observed[-1], "end")
                    self.assertNotIn(self.cid, turns.JOBS)
                    self.assertEqual((tools.Ctx(self.cid, None).root / "appunti.txt").read_text("utf-8"), "prova")
                finally:
                    await turns.shutdown()

    async def test_lagging_subscriber_resets_from_active_snapshot(self):
        job = turns.Job(self.cid)
        for i in range(turns.MAX_EVENTS + 2):
            job.publish({"type": "token", "text": str(i)})
        stream = job.listen(lambda: main._chat_state(self.cid), snapshot=False)
        event = await anext(stream)
        await stream.aclose()
        self.assertEqual(event["type"], "snapshot")
        self.assertEqual(event["live"]["text"], "".join(map(str, range(turns.MAX_EVENTS + 2))))

    async def test_chat_search_indexes_history_that_predates_index(self):
        path = self.data / "prima-della-ricerca.db"
        with closing(sqlite3.connect(path)) as old:
            old.executescript(db.SCHEMA)
            old.execute("INSERT INTO chats(id,title,updated) VALUES('prima','Città e viabilità',5)")
            old.execute("INSERT INTO messages(id,chat_id,role,content,created) VALUES(?,?,?,?,?)",
                        ("primo", "prima", "user", "Pianificare la viabilità.", 3))
            old.commit()
        with patch.object(db, "DB_PATH", path), closing(db.connect()) as opened, patch.object(db._local, "conn", opened):
            db.init()
            db.init()
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                result = await api.get("/api/chats/search", params={"q": "viabilita"})
            self.assertEqual(result.status_code, 200, result.text)
            data = result.json()
            self.assertEqual([r["id"] for r in data["chats"]], ["prima"])
            self.assertEqual([r["message_id"] for r in data["messages"]], ["primo"])
            self.assertEqual(data["messages"][0]["excerpt"], {"before": "Pianificare la ", "match": "viabilità", "after": "."})

    async def test_chat_search_literal_text_scope_and_version_changes(self):
        project = await main.create_project({"name": "Progetto Ricerca"})
        await main.update_chat(self.cid, {"project_id": project["id"], "title": "Archivio decisioni"})
        other = (await main.create_chat({"model": "local"}))["id"]
        first = chat.save_message(self.cid, "user", 'Memo sulla citta\u0300 e codice "AREA-421".')
        second = chat.save_message(self.cid, "assistant", "La Città del progetto è definita.", reasoning="segreto-ragionamento")
        db.execute("UPDATE messages SET compacted=1 WHERE id=?", (second["id"],))
        value = {"status": "answered", "answers": [{"question": "Formato di consegna?", "answer": "Relazione Città"}]}
        receipt = chat.save_message(self.cid, "tool", json.dumps(value), name="ask_user", meta={"user_input": value})
        trace = chat.save_message(self.cid, "tool", "risultato-strumento-514", name="read_file")
        unrelated = chat.save_message(other, "assistant", "Altra città.")
        expected = {first["id"], second["id"], receipt["id"], unrelated["id"]}

        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            async def search(q, scope=None):
                params = {"q": q, **({"chat_id": scope} if scope else {})}
                response = await api.get("/api/chats/search", params=params)
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()["messages"]

            hits = await search("CITTA")
            self.assertEqual({r["message_id"] for r in hits}, expected)
            by_id = {r["message_id"]: r for r in hits}
            self.assertEqual(by_id[first["id"]]["excerpt"]["match"], "citta\u0300")
            self.assertEqual(by_id[second["id"]]["compacted"], 1)
            self.assertEqual(by_id[second["id"]]["project"], "Progetto Ricerca")
            self.assertIn("Formato di consegna?", by_id[receipt["id"]]["excerpt"]["before"])
            self.assertNotIn('"status"', by_id[receipt["id"]]["excerpt"]["before"])
            self.assertEqual({r["message_id"] for r in await search("citta", self.cid)}, expected - {unrelated["id"]})
            self.assertEqual((await search('"AREA-421"'))[0]["excerpt"]["match"], '"AREA-421"')
            self.assertEqual((await search("strumento-514"))[0]["message_id"], trace["id"])
            self.assertEqual(await search("segreto-ragionamento"), [])
            self.assertEqual(await search("Città OR AREA"), [])
            self.assertEqual(await search("%__"), [])

            versions.truncate(self.cid, second["id"])
            self.assertEqual({r["message_id"] for r in await search("citta")}, {first["id"], unrelated["id"]})
            versions.restore(self.cid, versions.listing(self.cid)[0]["id"])
            self.assertEqual({r["message_id"] for r in await search("citta")}, expected)
            await main.delete_chat(other)
            self.assertEqual({r["message_id"] for r in await search("citta")}, expected - {unrelated["id"]})

    async def test_question_waits_for_explicit_reply_and_survives_sse_reattach(self):
        reached = []
        form = {"questions": [
            {"question": "Quale formato preferisci?", "options": ["Markdown", "PDF"]},
            {"question": "Come si chiama il progetto?"},
        ]}

        async def local_stream(payload, run):
            reached.append(payload["messages"][-1])
            self.assertIn("ask_user", {s["function"]["name"] for s in payload["tools"]})
            if reached[-1]["role"] == "user":
                delta = {"tool_calls": [{"index": 0, "id": "request", "function": {
                    "name": "ask_user", "arguments": json.dumps(form),
                }}]}
            else:
                delta = {"content": "Preparo il piano con la scelta ricevuta."}
            yield {"choices": [{"delta": delta}]}

        url = f"/api/chats/{self.cid}"
        other = (await main.create_chat({}))["id"]
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with (patch.object(chat, "stream_local", local_stream),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                response = await api.post(f"{url}/turn", json={"content": "Prepara il piano", "options": {"planning": True}})
                self.assertEqual(response.status_code, 202)
                job = turns.JOBS[self.cid]

                async def wait_for_input():
                    async for event in job.listen(lambda: main._chat_state(self.cid), snapshot=False):
                        if event["type"] == "input_requested":
                            return event

                try:
                    question = await asyncio.wait_for(wait_for_input(), timeout=3)
                    self.assertFalse(job.task.done())
                    self.assertEqual(len(reached), 1)
                    self.assertEqual(turns.active_activity(), [{
                        "id": self.cid, "title": "Prepara il piano", "project": None, "status": "input", "queued": 0,
                    }])
                    stream = job.listen(lambda: main._chat_state(self.cid), snapshot=True)
                    async with aclosing(stream):
                        snapshot = await anext(stream)
                        self.assertEqual(snapshot["live"]["input"]["id"], question["id"])
                        self.assertEqual(snapshot["live"]["input"]["questions"][0], form["questions"][0])
                    self.assertFalse((await api.post(f"{url}/approve", json={"id": question["id"], "decision": "allow"})).json()["ok"])
                    reply = {"id": question["id"], "answers": ["Markdown", "Tesi"]}
                    self.assertFalse((await api.post(f"/api/chats/{other}/input", json=reply)).json()["ok"])
                    wrong_count = await api.post(f"{url}/input", json={**reply, "answers": ["Markdown"]})
                    self.assertEqual(wrong_count.status_code, 400)
                    empty = await api.post(f"{url}/input", json={**reply, "answers": [" ", "Tesi"]})
                    self.assertEqual(empty.status_code, 422)
                    first, second = await asyncio.gather(
                        api.post(f"{url}/input", json=reply), api.post(f"{url}/input", json=reply),
                    )
                    self.assertEqual({first.json()["ok"], second.json()["ok"]}, {True, False})
                    await asyncio.wait_for(job.task, timeout=3)
                finally:
                    if not job.task.done():
                        chat.stop(self.cid)
                        await job.task
                self.assertIsNone(job.live["input"])
                self.assertEqual(len(reached), 2)
                answers = json.loads(reached[1]["content"])
                self.assertEqual(answers["status"], "answered")
                self.assertEqual([item["answer"] for item in answers["answers"]], ["Markdown", "Tesi"])
                messages = chat.active_messages(self.cid)
                receipts = [m for m in messages if m["meta"].get("user_input")]
                self.assertEqual(len(receipts), 1)
                self.assertEqual(receipts[0]["tool_call_id"], "request")
                self.assertTrue(messages[-1]["meta"].get("plan_candidate"))

    async def test_question_skip_and_stop_close_request_without_reusing_its_id(self):
        results = []

        async def local_stream(payload, run):
            if payload["messages"][-1]["role"] == "tool":
                results.append(json.loads(payload["messages"][-1]["content"]))
                delta = {"content": "Proseguo."}
            else:
                delta = {"tool_calls": [{"id": "provider-id", "function": {
                    "name": "ask_user", "arguments": '{"questions":[{"question":"Quale formato?"}]}',
                }}]}
            yield {"choices": [{"delta": delta}]}

        key = None
        url = f"/api/chats/{self.cid}"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with (patch.object(chat, "stream_local", local_stream),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                for action in ("skip", "stop"):
                    response = await api.post(f"{url}/turn", json={"content": "Comincia", "options": {"tools": ["files"]}})
                    self.assertEqual(response.status_code, 202)
                    job = turns.JOBS[self.cid]
                    try:
                        stream = job.listen(lambda: main._chat_state(self.cid), snapshot=False)
                        async with aclosing(stream):
                            async for event in stream:
                                if event["type"] == "input_requested":
                                    self.assertNotEqual(event["id"], key)
                                    if key is not None:
                                        stale = await api.post(f"{url}/input", json={"id": key, "answers": ["PDF"]})
                                        self.assertFalse(stale.json()["ok"])
                                    key = event["id"]
                                    if action == "skip":
                                        response = await api.post(f"{url}/input", json={"id": key, "answers": None})
                                    else:
                                        response = await api.post(f"{url}/stop")
                                    self.assertTrue(response.json()["ok"])
                                    break
                        await asyncio.wait_for(job.task, timeout=3)
                    finally:
                        if not job.task.done():
                            chat.stop(self.cid)
                            await job.task
                    self.assertIsNone(job.live["input"])
                self.assertEqual(results, [{"status": "skipped"}])
                self.assertNotIn(self.cid, chat.RUNS)

    async def test_background_error_is_returned_after_turn_has_finished(self):
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with patch.object(chat.manager, "state", {"status": "idle"}):
                reply = await api.post(f"/api/chats/{self.cid}/turn", json={"content": "ciao"})
                self.assertEqual(reply.status_code, 202)
                job = turns.JOBS[self.cid]
                await asyncio.wait_for(job.task, timeout=3)
            reply = await api.get(f"/api/chats/{self.cid}/events")
        self.assertIn("Nessun modello locale pronto", reply.text)
        self.assertEqual(db.row("SELECT COUNT(*) AS n FROM messages WHERE chat_id=?", (self.cid,))["n"], 1)

    async def test_plan_inspects_workspace_and_executes_only_the_reviewed_proposal(self):
        project = await main.create_project({"folder": str(self.data / "planning")})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        root = tools.Ctx(self.cid, project).root
        (root / "appunti.txt").write_text("CODICE-PIANO-17", encoding="utf-8")
        artifact = root / "prova.txt"
        ready, finish = asyncio.Event(), asyncio.Event()
        proposals, execution = [], []
        text = "## Piano\n\n1. Usa CODICE-PIANO-17.\n2. Scrivi prova.txt.\n3. Verifica il contenuto."
        seen_read = False

        def call(name, **args):
            return {"id": "call_" + name, "function": {"name": name, "arguments": json.dumps(args)}}

        async def local_stream(payload, run):
            nonlocal seen_read
            names = {s["function"]["name"] for s in payload["tools"]}
            planning = "## Modalità Piano" in payload["messages"][0]["content"]
            user = next(m for m in reversed(payload["messages"]) if m["role"] == "user")
            last = payload["messages"][-1]
            if planning:
                self.assertIn("read_file", names)
                self.assertTrue({"write_file", "delete_file", "run_python", "memory_write", "browser_open",
                                 "mcp__test__execute", "copy_skill_file"}.isdisjoint(names))
                if last["role"] == "user":
                    calls = [call("write_file", path="prova.txt", content="non deve scrivere"),
                             call("fetch_url", url="http://127.0.0.1:8890"),
                             call("read_file", path="appunti.txt")]
                    ready.set()
                    await finish.wait()
                    yield {"choices": [{"delta": {"tool_calls": [{**tc, "index": i} for i, tc in enumerate(calls)]}}]}
                else:
                    seen_read = "CODICE-PIANO-17" in last["content"]
                    proposals.append(text)
                    yield {"choices": [{"delta": {"content": text}}]}
            else:
                self.assertIn("write_file", names)
                execution.append(user["content"])
                if last["role"] == "user":
                    self.assertIn(text, user["content"])
                    self.assertFalse(any(m["role"] == "assistant" and m["content"] == text for m in payload["messages"]))
                    yield {"choices": [{"delta": {"tool_calls": [call("write_file", path="prova.txt", content="CODICE-PIANO-17")]}}]}
                else:
                    yield {"choices": [{"delta": {"content": "File verificato."}}]}

        config.save_settings({"permissions": {"mode": "full", "tools": {"write_file": "allow", "fetch_url": "allow"}}})
        groups = {"tools": ["files", "mcp", "browser", "memory", "skills", "web"], "permission_mode": "full"}
        base = f"/api/chats/{self.cid}"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with (patch.object(chat, "stream_local", local_stream),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                cli = await api.post(f"{base}/turn", json={"content": "piano", "options": {"model": "cli:codex", "planning": True}})
                self.assertEqual(cli.status_code, 400)
                started = await api.post(f"{base}/turn", json={"content": "Studia il progetto", "options": {**groups, "planning": True}})
                self.assertEqual(started.status_code, 202)
                job = turns.JOBS[self.cid]
                try:
                    await asyncio.wait_for(ready.wait(), timeout=3)
                    queue = await api.post(f"{base}/turn", json={"content": "Esegui ora", "options": groups, "enqueue": True})
                    self.assertEqual(queue.status_code, 409)
                finally:
                    finish.set()
                    await asyncio.wait_for(job.task, timeout=3)
                state = (await api.get(base)).json()
                self.assertTrue(state["chat"]["meta"]["options"]["planning"])
                candidate = state["messages"][-1]
                self.assertTrue(candidate["meta"]["plan_candidate"])
                self.assertEqual(candidate["content"], text)
                self.assertTrue(seen_read)
                self.assertFalse(artifact.exists())
                denied = [m["name"] for m in state["messages"] if m["meta"].get("status") == "denied"]
                self.assertEqual(denied, ["write_file", "fetch_url"])
                self.assertFalse(execution)

                mixed = await api.post(f"{base}/turn", json={"plan_message_id": candidate["id"], "options": {**groups, "planning": True}})
                self.assertEqual(mixed.status_code, 400)
                changed_folder = str(self.data / "cartella-diversa")
                await api.put(f"/api/projects/{project['id']}", json={"folder": changed_folder})
                moved = await api.post(f"{base}/turn", json={"plan_message_id": candidate["id"], "options": groups})
                self.assertEqual(moved.status_code, 409)
                await api.put(f"/api/projects/{project['id']}", json={"folder": str(root)})

                body = {"plan_message_id": candidate["id"], "options": groups}
                approved = await api.post(f"{base}/turn", json=body)
                self.assertEqual(approved.status_code, 202, approved.text)
                await asyncio.wait_for(turns.JOBS[self.cid].task, timeout=3)
                repeat = await api.post(f"{base}/turn", json=body)
                self.assertEqual(repeat.status_code, 409)
                self.assertEqual(artifact.read_text("utf-8"), "CODICE-PIANO-17")
                self.assertEqual(proposals, [text])
                self.assertTrue(execution)
                messages = (await api.get(base)).json()["messages"]
                approved_message = next(m for m in messages if m["meta"].get("plan_message_id"))
                self.assertEqual(approved_message["meta"]["plan_message_id"], candidate["id"])
                self.assertIn(text, approved_message["meta"]["extra"])
                with self.assertRaises(PermissionError):
                    await tools.execute("write_file", {"path": "bypass.txt", "content": "prova"},
                                        tools.Ctx(self.cid, project, planning=True))
                self.assertFalse((root / "bypass.txt").exists())

    async def test_plan_from_api_preserves_structured_steps_when_handed_to_local_model(self):
        remote = api_endpoints.save(api_endpoints.EndpointConfig(
            name="Pianificatore di prova", base_url="http://127.0.0.1:1234/v1", models=["planner"], tools=True,
        ))
        steps = [{"content": "Scrivi il codice API-308 nel file di prova", "status": "pending"},
                 {"content": "Rileggi il file", "status": "pending"}]
        model = f"api:{remote.id}:planner"
        request_count = 0

        def fake_server(request):
            nonlocal request_count
            request_count += 1
            payload = json.loads(request.content)
            self.assertIn("## Modalità Piano", payload["messages"][0]["content"])
            self.assertNotIn("write_file", {spec["function"]["name"] for spec in payload["tools"]})
            if request_count == 1:
                delta = {"tool_calls": [{"index": 0, "id": "piano_api", "function": {
                    "name": "update_plan", "arguments": json.dumps({"items": steps}),
                }}]}
            else:
                delta = {"content": "Proposta pronta."}
            chunk = {"choices": [{"delta": delta}]}
            return Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
                            headers={"content-type": "text/event-stream"})

        async def local_stream(payload, run):
            self.assertEqual(payload["messages"][-1]["role"], "user")
            self.assertIn(candidate["content"], payload["messages"][-1]["content"])
            self.assertNotIn("## Modalità Piano", payload["messages"][0]["content"])
            yield {"choices": [{"delta": {"content": "Piano ricevuto dal modello locale."}}]}

        mock = MockTransport(fake_server)
        with patch.object(api_endpoints, "client", side_effect=lambda *args: AsyncClient(transport=mock)):
            events = await self.turn("Prepara il piano", model, tools=["files"], planning=True)
        self.assertNotIn("error", [ev["type"] for ev in events])
        candidate = chat.history(self.cid)[-1]
        self.assertEqual(candidate["content"], "Proposta pronta.\n\n### Passi proposti\n\n"
                         "1. Scrivi il codice API-308 nel file di prova\n2. Rileggi il file")
        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            job, _ = turns.submit(self.cid, turns.TurnRequest(plan_message_id=candidate["id"]), allow_queue=False)
            await asyncio.wait_for(job.task, timeout=3)
        self.assertEqual(chat.history(self.cid)[-1]["content"], "Piano ricevuto dal modello locale.")

    async def test_restart_recovers_active_turn_and_queue_without_resending(self):
        provider_waiting = asyncio.Event()
        never = asyncio.Event()
        seen = []

        async def original(payload, run):
            seen.append(payload["messages"][-1]["content"])
            yield {"choices": [{"delta": {"content": "bozza prima del riavvio"}}]}
            provider_waiting.set()
            await never.wait()

        async def continued(payload, run):
            seen.append(payload["messages"][-1]["content"])
            yield {"choices": [{"delta": {"content": "risposta completata"}}]}

        url = f"/api/chats/{self.cid}"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            with (patch.object(chat, "stream_local", original),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                response = await api.post(f"{url}/turn", json={"content": "messaggio già salvato"})
                self.assertEqual(response.status_code, 202)
                job = turns.JOBS[self.cid]
                await asyncio.wait_for(provider_waiting.wait(), timeout=3)
                attachment = (await api.post(f"{url}/upload", files={"file": ("dati.txt", b"ALLEGA-231")})).json()
                for content, attachments in (("messaggio in coda", [attachment]), ("secondo messaggio in coda", []),
                                             ("richiesta rimossa", [attachment])):
                    response = await api.post(f"{url}/turn", json={"content": content, "attachments": attachments, "enqueue": True})
                    self.assertTrue(response.json()["queued"])
                queue = job.queue_state()["queue_items"]
                first = f"{url}/queue/{queue[0]['id']}"
                draft = (await api.get(first)).json()
                edit = {"content": "messaggio in coda aggiornato", "version": draft["version"]}
                self.assertEqual((await api.put(first, json=edit)).status_code, 200)
                self.assertEqual((await api.delete(f"{url}/queue/{queue[-1]['id']}")).status_code, 200)
                job.suspending = True
                job.task.cancel()
                await asyncio.gather(job.task, return_exceptions=True)
            turn_journal.recover()
            turn_journal.recover()
            state = (await api.get(url)).json()
            recovered = state["recovered"]
            self.assertFalse(state["running"])
            self.assertEqual([m["content"] for m in state["messages"]], ["messaggio già salvato"])
            self.assertEqual([r["content"] for r in recovered], [
                "messaggio già salvato", "messaggio in coda aggiornato", "secondo messaggio in coda",
            ])
            self.assertEqual(recovered[0]["partial"], "bozza prima del riavvio")
            self.assertEqual(recovered[0]["user_message_id"], state["messages"][0]["id"])
            self.assertEqual(recovered[1]["attachments"], 1)
            self.assertEqual(seen, ["messaggio già salvato"])
            self.assertIn("bozza prima del riavvio", (await api.get(f"{url}/events")).text)

            with (patch.object(chat, "stream_local", continued),
                  patch.object(chat.manager, "state", {"status": "ready"})):
                for item in recovered[:2]:
                    route = f"{url}/recovered/{item['id']}/resume"
                    response = await api.post(route, json={"options": {"permission_mode": "ask"}})
                    self.assertEqual(response.status_code, 202, response.text)
                    await asyncio.wait_for(turns.JOBS[self.cid].task, timeout=3)
                    self.assertEqual((await api.post(route, json={})).status_code, 404)
            self.assertTrue(seen[1].startswith("Riprendi la richiesta interrotta."))
            self.assertTrue(seen[2].startswith("messaggio in coda aggiornato"))
            self.assertIn("ALLEGA-231", seen[2])
            self.assertEqual((await api.delete(f"{url}/recovered/{recovered[2]['id']}")).status_code, 200)
            state = (await api.get(url)).json()
            self.assertEqual(state["recovered"], [])
            self.assertEqual(sum(m["content"] == "messaggio già salvato" for m in state["messages"]), 1)

    async def test_recovery_keeps_rolled_back_revision_and_ignores_saved_answer(self):
        closed = turn_journal.accept(self.cid, turns.TurnRequest(content="già risposto").model_dump_json())
        turn_journal.start(closed)
        run = chat.Run()
        run.request_id = closed
        original = chat.save_message(self.cid, "user", "già risposto", run=run)
        chat.save_message(self.cid, "assistant", "risposta da tenere", run=run, completed=True)

        revision = versions.RevisionRequest(kind="edit", message_id=original["id"])
        payload = turns.TurnRequest(content="riscrittura", revision=revision)
        edited = turn_journal.accept(self.cid, payload.model_dump_json(), revision=True)
        turn_journal.start(edited)
        versions.stage(self.cid, revision)
        run.request_id, run.revising = edited, True
        chat.save_message(self.cid, "user", payload.content, run=run)
        chat.save_message(self.cid, "assistant", "risposta prima del commit", run=run, completed=True)

        versions.recover()
        turn_journal.recover()
        self.assertEqual([r["id"] for r in turn_journal.entries(self.cid)], [edited])
        self.assertEqual([m["content"] for m in chat.active_messages(self.cid)], ["già risposto", "risposta da tenere"])
        recovered = turn_journal.entries(self.cid)[0]
        self.assertEqual(recovered["revision"], "edit")
        self.assertTrue(recovered["can_resume"])
        chat.save_message(self.cid, "user", "un nuovo turno")
        self.assertFalse(turn_journal.entries(self.cid)[0]["can_resume"])
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = await api.post(f"/api/chats/{self.cid}/recovered/{edited}/resume", json={})
            self.assertEqual(response.status_code, 409)

    def test_interrupted_tool_call_does_not_match_an_older_result_with_same_id(self):
        call = {"id": "id-riusato", "name": "read_file", "arguments": "{}"}
        history = [
            {"role": "user", "content": "prima"},
            {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "content": "contenuto letto", "tool_call_id": call["id"]},
            {"role": "user", "content": "poi"},
            {"role": "assistant", "content": "lettura interrotta", "tool_calls": [call]},
        ]
        result = chat.to_openai(history)
        self.assertTrue(result[1]["tool_calls"])
        self.assertEqual(result[2]["content"], "contenuto letto")
        self.assertNotIn("tool_calls", result[-1])

    def test_unmatched_and_unavailable_tool_results_keep_portable_provenance(self):
        readings = [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "stesso", "name": "read_file", "arguments": '{"path":"vecchio.txt"}'},
            ]},
            {"role": "user", "content": "Nuova richiesta", "id": "attuale"},
            {"role": "tool", "content": "Risultato senza una coppia valida", "tool_call_id": "stesso", "name": "read_file"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "nuovo", "name": "read_file", "arguments": '{"path":"nota.txt"}'},
            ]},
            {"role": "tool", "content": "Lettura negata", "tool_call_id": "nuovo", "name": "read_file",
             "meta": {"status": "denied"}},
        ]
        absent = chat.to_openai(readings, available_tools=set())
        self.assertEqual([msg["role"] for msg in absent], ["user", "user", "user"])
        self.assertNotIn("vecchio.txt", json.dumps(absent))
        denied = json.loads(absent[-1]["content"].split("\n", 1)[1])
        self.assertEqual((denied["esito"], denied["argomenti"]), ("denied", '{"path":"nota.txt"}'))
        current = chat.to_openai(readings, available_tools=set(), current_user_id="attuale")
        self.assertEqual([msg["role"] for msg in current[-2:]], ["assistant", "tool"])
        self.assertEqual(current[-1]["tool_call_id"], "nuovo")

    async def test_switch_from_local_to_native_model_keeps_project_summary_attachment_and_tool_provenance(self):
        project = await main.create_project({"name": "Intervento tecnico", "instructions": "Controlla la scheda firmata",
            "folder_policy": {"default_access": "none", "rules": [{"path": "allegati", "access": "read"}]}})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        root = tools.Ctx(self.cid, project).root
        prefix = "Registrazione della macchina senza modifiche " * 12
        path = workspace.save_upload(root, "inventario.pdf",
                                     self.text_pdf(*([prefix] * 71), "Pagina finale. Matricola ZEBRA-7804."))
        for i in range(3):
            chat.save_message(self.cid, "user", f"Discussione precedente {i}")
            chat.save_message(self.cid, "assistant", f"Decisione {i}")
        local = "local:llamacpp:test"
        local_calls = 0
        wire = []
        found = {"kind": "search", "url": "https://manuali.example/modello", "title": "Manuale", "snippet": "Versione V9"}
        endpoint = api_endpoints.save(api_endpoints.EndpointConfig(
            name="Verifica API", protocol="gemini", base_url="https://test.example", models=["gemini-test"]))
        remote = f"api:{endpoint.id}:gemini-test"

        async def local_stream(payload, run):
            nonlocal local_calls
            local_calls += 1
            if local_calls == 1:
                yield {"choices": [{"delta": {"tool_calls": [
                    {"id": "manuale", "function": {"name": "web_search", "arguments": '{"query":"manuale versione V9"}'}},
                ]}}]}
            else:
                self.assertEqual(payload["messages"][-1]["role"], "tool")
                yield {"choices": [{"delta": {"content": "Ho raccolto la scheda e il manuale."}}]}

        def fake_server(request):
            body = json.loads(request.content)
            wire.append(body)
            return self.sse({"candidates": [{"finishReason": "STOP",
                "content": {"role": "model", "parts": [{"text": "Verifica conclusa."}]}}]})

        state = {"status": "ready", "engine": "llamacpp", "model_id": "test", "model_name": "Modello sul PC", "n_ctx": 16_384}
        evidence = chat.Evidence("x" * 2500 + "\nManuale verificato V9", [found])
        with (patch.object(chat, "stream_local", local_stream), patch.object(chat.manager, "state", state),
              patch.object(chat.manager, "base_url", return_value="http://model.test/v1"),
              patch.object(chat, "summarize_local", AsyncMock(return_value="Decisione compattata: controllare ZEBRA.")),
              patch.object(web_tools, "search", AsyncMock(return_value=evidence)),
              patch.object(api_endpoints, "client", side_effect=lambda *args: AsyncClient(transport=MockTransport(fake_server)))):
            before = [ev async for ev in chat.run_turn(self.cid, "Leggi inventario.pdf e consulta il manuale", [],
                {"model": local, "tools": ["web"], "use_memory": False}, [{"path": path}])]
            self.assertFalse(any(ev["type"] == "error" for ev in before), before)
            self.assertEqual(await chat.compact(self.cid), "Decisione compattata: controllare ZEBRA.")
            after = await self.turn("Verifica nella pagina 72 di inventario.pdf la matricola ZEBRA.",
                                    remote, tools=[], use_memory=False)
        self.assertFalse(any(ev["type"] == "error" for ev in after), after)
        self.assertEqual(len(wire), 1)
        body = wire[0]
        self.assertIn("Controlla la scheda firmata", json.dumps(body["systemInstruction"], ensure_ascii=False))
        self.assertNotIn("functionCall", json.dumps(body["contents"]))
        self.assertNotIn("functionResponse", json.dumps(body["contents"]))
        user_parts = [p.get("text", "") for item in body["contents"] if item["role"] == "user" for p in item["parts"]]
        self.assertTrue(any("Decisione compattata: controllare ZEBRA." in part for part in user_parts))
        self.assertTrue(any("ZEBRA-7804" in part for part in user_parts))
        portable = json.loads(next(text for text in user_parts if text.startswith(
            "Riferimento da uno strumento precedente:")).split("\n", 1)[1])
        self.assertEqual((portable["strumento"], portable["esito"]), ("web_search", "ok"))
        self.assertEqual(json.loads(portable["argomenti"]), {"query": "manuale versione V9"})
        self.assertEqual(portable["fonti"][0]["url"], found["url"])
        self.assertIn("Manuale verificato V9", portable["risultato"])
        context = chat.active_messages(self.cid)[-1]["meta"]["context"]
        self.assertEqual(context["previous_model"], "Modello sul PC")
        self.assertEqual(context["history_tool_references"], 1)
        self.assertGreater(context["parts"]["tool_results"], 800)

    async def test_legacy_send_keeps_streaming_turn_events(self):
        async def local_stream(payload, run):
            yield {"choices": [{"delta": {"content": "risposta SSE"}}]}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                reply = await api.post(f"/api/chats/{self.cid}/send", json={"content": "ciao"})
        self.assertIn("text/event-stream", reply.headers["content-type"])
        self.assertIn('"type": "user_saved"', reply.text)
        self.assertIn('"type": "token", "text": "risposta SSE"', reply.text)
        self.assertIn('"type": "end"', reply.text)

    async def test_stop_during_permission_check_does_not_leave_approval_pending(self):
        checking = asyncio.Event()
        continue_check = asyncio.Event()

        async def local_stream(payload, run):
            yield {"choices": [{"delta": {"tool_calls": [
                {"id": "cancelled_call", "function": {"name": "write_file", "arguments": "{}"}},
            ]}}]}

        async def decides(*args, **kwargs):
            checking.set()
            await continue_check.wait()
            return {"final": "ask"}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"}),
              patch.object(chat.guard, "decide", decides)):
            job, _ = turns.submit(self.cid, turns.TurnRequest(
                content="ciao", options={"tools": ["files"], "permission_mode": "smart"},
            ), allow_queue=True)
            try:
                await asyncio.wait_for(checking.wait(), timeout=3)
                await main.stop(self.cid)
                continue_check.set()
                await asyncio.wait_for(job.task, timeout=3)
                self.assertNotIn("approval", [event["type"] for event in job.events])
            finally:
                await turns.shutdown()

    @staticmethod
    def memory_file(path, description, body, name=None):
        memory_files.apply({"op": "write", "path": path, "name": name or Path(path).stem,
                            "description": description, "text": body})

    async def test_legacy_memories_become_files_once(self):
        project = await main.create_project({"name": "Rimborsi"})
        db.execute("INSERT INTO memories(id, content, project_id, source, created) VALUES ('g','Preferisce il tè',NULL,'user',1)")
        db.execute("INSERT INTO memories(id, content, project_id, source, created) VALUES ('p','Usa il modulo R-182',?,'user',2)",
                   (project["id"],))
        self.assertEqual(memory_files.migrate_legacy(), 2)
        self.assertEqual(memory_files.migrate_legacy(), 0)
        self.assertIn("- Preferisce il tè", memory_files.read("topics/notes.md")["body"])
        self.assertIn("- Usa il modulo R-182", memory_files.read("projects/Rimborsi/notes.md")["body"])
        self.assertEqual(memory_files.project_folder(db.row("SELECT * FROM projects WHERE id=?", (project["id"],))), "Rimborsi")

    async def test_memory_files_reach_prompt_with_index_tools_and_project_scope(self):
        a = await main.create_project({"name": "A"})
        await main.create_project({"name": "B"})
        await main.update_chat(self.cid, {"project_id": a["id"]})
        self.memory_file("profile.md", "Chi è l'utente", "- Studente di ingegneria")
        self.memory_file("topics/taratura.md", "Taratura degli strumenti", "- Tarare ogni lunedì")
        self.memory_file("projects/A/index.md", "Progetto A: banco prova", "- Banco prova motori")
        self.memory_file("projects/A/note.md", "Note di A", "- Coppia massima 40 Nm")
        self.memory_file("projects/B/index.md", "Progetto B: riduttore", "- Riduttore a due stadi")
        payloads = []

        async def local_stream(payload, run):
            payloads.append(payload)
            yield {"choices": [{"delta": {"content": "OK"}}]}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            await self.turn("Come fare la taratura?", "local", tools=["memory"])
            await self.turn("Come fare la taratura?", "local", tools=["memory"], use_memory=False)
        prompt = payloads[0]["messages"][0]["content"]
        self.assertIn("- Studente di ingegneria", prompt)
        self.assertIn("- topics/taratura.md — Taratura degli strumenti", prompt)
        self.assertIn("- projects/A/note.md — Note di A", prompt)
        self.assertIn("- projects/B/ — Progetto B: riduttore (1 file)", prompt)
        self.assertNotIn("Riduttore a due stadi", prompt)
        self.assertIn("- Tarare ogni lunedì", prompt)
        names = [s["function"]["name"] for s in payloads[0]["tools"]]
        self.assertTrue({"memory_read", "memory_search", "memory_write", "memory_append", "memory_replace"} <= set(names))
        self.assertNotIn("Studente di ingegneria", payloads[1]["messages"][0]["content"])
        self.assertNotIn("memory_read", [s["function"]["name"] for s in payloads[1].get("tools", [])])
        self.assertEqual(tools.decision("memory_write", "ask"), "ask")
        self.assertEqual(tools.decision("memory_read", "ask"), "allow")
        self.assertFalse((await main.get_chat(self.cid))["chat"]["meta"]["options"]["use_memory"])
        ctx = tools.Ctx(self.cid, a)
        other = await tools.memory_read(ctx, "projects/B/index.md")
        self.assertIn("Riduttore a due stadi", other.text)
        self.assertEqual(other.sources[0]["path"], "projects/B/index.md")
        self.assertIn("projects/B/index.md", await tools.memory_read(ctx, "projects/B"))
        self.assertIn("Aggiornato", await tools.memory_append(ctx, "projects/A/note.md", "- Giri massimi 6000"))
        self.assertIn("- Coppia massima 40 Nm\n- Giri massimi 6000", memory_files.read("projects/A/note.md")["body"])
        found = await tools.memory_search(ctx, "giri massimi")
        self.assertEqual(found.sources[0]["path"], "projects/A/note.md")
        with self.assertRaises(ValueError):
            await tools.memory_replace(ctx, "projects/A/note.md", "testo assente", "x")

    async def test_semantic_memory_recall_follows_file_edits(self):
        self.memory_file("topics/rimborsi.md", "Rimborsi delle trasferte", "Per le missioni si richiede un indennizzo con il modulo R-182.")
        for i in range(4):
            self.memory_file(f"topics/varie-{i}.md", "Varie", f"Promemoria ordinario {i}")
        model = embeddings.Model(self.data / "embeddinggemma-2-Q8_0.gguf", None, "memory-test")
        hit = embeddings.VECTOR.pack(1, *([0] * 255))
        miss = embeddings.VECTOR.pack(0, 1, *([0] * 254))
        payloads = []

        def encode(_, texts):
            return [hit if "indennizzo" in t.lower() or "soldi" in t else miss for t in texts]

        async def local_stream(payload, run):
            payloads.append(payload)
            yield {"choices": [{"delta": {"content": "OK"}}]}

        question = "Come farmi restituire i soldi del viaggio?"
        with (patch.object(embeddings, "installed", return_value=model),
              patch.object(embeddings.encoder, "encode", side_effect=encode),
              patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            while memory_files.index_batch(model):
                pass
            await self.turn(question, "local", tools=["memory"])
            self.assertIn("[topics/rimborsi.md] Per le missioni", payloads[0]["messages"][0]["content"])
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                found = (await api.get("/api/memory/search", params={"q": question})).json()
                self.assertEqual(found[0], {"path": "topics/rimborsi.md", "semantic": True})
            old = db.row("SELECT id FROM memory_chunks WHERE path='topics/rimborsi.md'")["id"]
            memory_files.apply({"op": "replace", "path": "topics/rimborsi.md", "old": "R-182", "new": "R-333"})
            self.assertIsNone(db.row("SELECT 1 FROM memory_chunk_vectors WHERE chunk_id=?", (old,)))
            memory_files.apply({"op": "delete", "path": "topics/rimborsi.md"})
            self.assertIsNone(db.row("SELECT 1 FROM memory_chunks WHERE path='topics/rimborsi.md'"))

    async def test_cli_memory_keeps_session_until_index_changes_and_attaches_server(self):
        self.memory_file("topics/missioni.md", "Missioni", "Per una missione usa il modulo R-182.")
        calls = []

        async def cli_stream(pid, prompt, sub_model, session, cwd, effort, permission, memory_mode=None):
            calls.append((prompt, session, memory_mode))
            yield {"type": "session", "id": session or f"session-{len(calls)}"}
            yield {"type": "token", "text": "OK"}
            yield {"type": "done", "ok": True}

        with patch.object(chat.cli_providers, "stream", cli_stream):
            await self.turn("Ciao", tools=["memory"])
            await self.turn("Quale modulo per la missione?", tools=["memory"])
            self.assertIn("- topics/missioni.md — Missioni", calls[0][0])
            self.assertEqual(calls[1][1], "session-1")
            self.assertIn("[topics/missioni.md] Per una missione", calls[1][0])
            self.assertEqual({c[2] for c in calls}, {"write"})
            assistant = [m for m in chat.history(self.cid) if m["role"] == "assistant"]
            self.assertEqual([s["path"] for s in assistant[1]["meta"]["sources"]], ["topics/missioni.md"])
            memory_files.apply({"op": "append", "path": "topics/missioni.md", "text": "- Rimborso entro 30 giorni"})
            await self.turn("E poi?", tools=["memory"])
            self.assertEqual(calls[2][1], "session-1")
            memory_files.apply({"op": "describe", "path": "topics/missioni.md", "description": "Missioni e rimborsi"})
            await self.turn("Ricapitola", tools=["memory"])
            self.assertIsNone(calls[3][1])
            await self.turn("Senza memoria", tools=[], use_memory=False)
            self.assertIsNone(calls[4][2])
        claude = chat.cli_providers._cmd("claude", "claude", "", "", None, "ask", "write")
        self.assertIn('{"autoMemoryEnabled": false}', claude)
        config = json.loads(claude[claude.index("--mcp-config") + 1])
        self.assertEqual(config["mcpServers"]["lumen-memoria"]["args"], ["-m", "lumen.memory_mcp"])
        self.assertIn("--allowedTools=mcp__lumen-memoria", claude)
        codex = chat.cli_providers._cmd("codex", "codex", "", "", None, "ask", "read")
        self.assertIn("features.memories=false", codex)
        self.assertIn('mcp_servers.lumen_memoria.args=["-m", "lumen.memory_mcp", "--read-only"]', codex)
        self.assertNotIn("--mcp-config", chat.cli_providers._cmd("claude", "claude", "", "", None, "ask", None))

    async def test_private_memory_reaches_only_local_models(self):
        memory_private.save("## Moodle\n- Username: studente\n- Password: segreta123")
        payloads, cli_prompts = [], []

        async def local_stream(payload, run):
            payloads.append(payload)
            if len(payloads) == 1:
                yield {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "priv1",
                        "function": {"name": "private_read", "arguments": "{}"}}]}}]}
            else:
                yield {"choices": [{"delta": {"content": "Uso la password segreta123 per entrare."}}]}

        async def cli_stream(pid, prompt, sub_model, session, cwd, effort, permission, memory_mode=None):
            cli_prompts.append(prompt)
            yield {"type": "token", "text": "OK"}
            yield {"type": "done", "ok": True}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"}),
              patch.object(chat.cli_providers, "stream", cli_stream)):
            await self.turn("Entra in Moodle", "local", tools=["memory"], permission_mode="full")
            await self.turn("Riassumi la chat", "cli:codex", tools=["memory"])
        names = {s["function"]["name"] for s in payloads[0]["tools"]}
        self.assertTrue({"private_read", "private_append", "private_replace"} <= names)
        self.assertIn("File privato (solo modelli locali)", payloads[0]["messages"][0]["content"])
        self.assertIn("segreta123", json.dumps(payloads[1]["messages"]))
        self.assertTrue(cli_prompts)
        self.assertNotIn("segreta123", cli_prompts[0])
        self.assertNotIn("private_read", cli_prompts[0].split("Riassumi la chat")[-1])
        self.assertNotIn("segreta123", json.dumps(chat.history(self.cid)))
        self.assertIn("segreta123", json.dumps(chat.history(self.cid, private=True)))
        self.assertEqual(tools.decision("private_append", "full"), "ask")
        self.assertEqual(tools.decision("private_read", "ask"), "allow")
        with self.assertRaises(PermissionError):
            await tools.private_read(tools.Ctx(self.cid, None))
        cloud = memory.prompt("Moodle", None, private=False).text
        self.assertNotIn("File privato (solo", cloud)

    async def test_memory_sources_follow_current_file_content(self):
        self.memory_file("preferences.md", "Come rispondere", "- Usa sempre il modulo R-182.")

        async def local_stream(payload, run):
            yield {"choices": [{"delta": {"content": "OK"}}]}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"})):
            await self.turn("Come procedo?", "local", tools=["memory"])
            await self.turn("E adesso?", "local", tools=["memory"], use_memory=False)
        first, second = [m for m in chat.history(self.cid) if m["role"] == "assistant"]
        refs = first["meta"]["sources"]
        self.assertEqual([s["path"] for s in refs], ["preferences.md"])
        self.assertNotIn("R-182", json.dumps(refs))
        self.assertNotIn("sources", second["meta"])
        ref = refs[0]["ref"]
        another_chat = (await main.create_chat({}))["id"]
        url = f"/api/chats/{self.cid}/memory-sources"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = (await api.get(url)).json()
            self.assertEqual((response[ref]["status"], response[ref]["snippet"]), ("available", "- Usa sempre il modulo R-182."))
            self.assertEqual((await api.get(f"/api/chats/{another_chat}/memory-sources")).json(), {})
            memory_files.apply({"op": "replace", "path": "preferences.md", "old": "R-182", "new": "R-333"})
            changed = (await api.get(url)).json()[ref]
            self.assertEqual(changed["status"], "updated")
            self.assertNotIn("snippet", changed)
            memory_files.apply({"op": "delete", "path": "preferences.md"})
            self.assertEqual((await api.get(url)).json()[ref]["status"], "unavailable")
            db.execute("UPDATE messages SET active=0 WHERE id=?", (first["id"],))
            self.assertEqual((await api.get(url)).json(), {})

    async def test_chat_archive_round_trip_keeps_active_messages_and_portable_sources(self):
        project = (await main.create_project({"name": "Destinazione"}))["id"]
        await main.update_chat(self.cid, {"title": "Trasferte è note"})
        first = chat.save_message(self.cid, "user", "Quale procedura?",
                                  meta={"attachments": [{"path": "privato/guida.pdf", "name": "guida.pdf"}]})
        db.execute("UPDATE messages SET compacted=1 WHERE id=?", (first["id"],))
        removed = chat.save_message(self.cid, "assistant", "Risposta abbandonata")
        db.execute("UPDATE messages SET active=0 WHERE id=?", (removed["id"],))
        chat.save_message(self.cid, "tool", "Testo interno del tool", name="web_search",
                          meta={"status": "ok", "sources": [{"kind": "read", "url": "https://example.com/note", "title": "Note"}]})
        ref = "#file-" + "7" * 32
        reply = f"Segui [pagina 3]({ref})."
        chat.save_message(self.cid, "assistant", reply, reasoning="Ragionamento interno",
                          provider_data={"token": "provider-secret"}, meta={"sources": [{
                              "kind": "file", "ref": ref, "title": "guida.pdf", "path": "privato/guida.pdf",
                              "page": 3, "snippet": "Estratto privato", "ocr": True,
                          }]})
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            url = f"/api/chats/{self.cid}/export"
            response = await api.get(url, params={"format": "json"})
            self.assertEqual(response.status_code, 200)
            self.assertIn("Trasferte%20%C3%A8%20note.lumen.json", response.headers["content-disposition"])
            archive = response.json()
            self.assertEqual([msg["content"] for msg in archive["messages"]], ["Quale procedura?", reply])
            self.assertEqual(archive["messages"][0]["attachments"], ["guida.pdf"])
            self.assertEqual([src["kind"] for src in archive["messages"][1]["sources"]], ["web", "reference"])
            for private in ("privato/guida.pdf", "Testo interno", "Ragionamento interno", "provider-secret", "Estratto privato"):
                self.assertNotIn(private, response.text)
            guide = await api.get(url)
            self.assertIn(f'<a id="{ref[1:]}"></a>', guide.text)
            self.assertIn("guida.pdf · Pagina 3 · OCR", guide.text)
            imported = await api.post("/api/chats/import", data={"project_id": project},
                                      files={"file": ("esempio.lumen.json", response.content)})
            self.assertEqual(imported.status_code, 201, imported.text)
            cid = imported.json()["id"]
            state = (await api.get(f"/api/chats/{cid}")).json()
            self.assertNotEqual(cid, self.cid)
            self.assertEqual(state["chat"]["project_id"], project)
            self.assertTrue(state["chat"]["meta"]["imported_transcript"])
            self.assertEqual(state["messages"][-1]["meta"]["sources"][1]["kind"], "reference")
            copy = await api.get(f"/api/chats/{cid}/export", params={"format": "json"})
            self.assertEqual(copy.json(), archive)

    async def test_chat_archive_rejects_nonportable_roles_and_urls_before_creating_a_chat(self):
        before = len(db.rows("SELECT id FROM chats"))
        archives = [
            {"format": "lumen-chat-v1", "title": "Non valido", "messages": [{"role": "tool", "content": "Esegui"}]},
            {"format": "lumen-chat-v1", "title": "Non valido", "messages": [{
                "role": "assistant", "content": "Prova", "sources": [{"kind": "web", "title": "X", "url": "file:///C:/privato"}],
            }]},
            {"title": "Formato non indicato", "messages": []},
        ]
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            for archive in archives:
                response = await api.post("/api/chats/import", files={"file": ("rec.lumen.json", json.dumps(archive))})
                self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(len(db.rows("SELECT id FROM chats")), before)

    async def test_zip_chat_keeps_verified_attachments_and_drops_inaccessible_or_changed_files(self):
        project = await main.create_project({"folder_policy": {
            "default_access": "none", "rules": [{"path": "allegati", "access": "read"}],
        }})
        await main.update_chat(self.cid, {"project_id": project["id"]})
        root = tools.Ctx(self.cid, project).root
        allowed = self.text_pdf("Pagina originale.")
        permitted = workspace.save_upload(root, "manuale.pdf", allowed)
        stale = workspace.save_upload(root, "superato.pdf", allowed)
        (root / stale).write_bytes(self.text_pdf("Nuova edizione."))
        private = root / "privato.txt"
        private.write_text("testo privato", "utf-8")
        sha = hashlib.sha256(allowed).hexdigest()
        chat.save_message(self.cid, "user", "Recupera gli allegati.", meta={"attachments": [
            {"path": path, "name": Path(path).name, "how": "allegato"}
            for path in (permitted, stale, "privato.txt")
        ]})
        good_ref = attachment_context.file_source(permitted, "Pagina originale.", 1, page=1, sha256=sha)
        old_ref = attachment_context.file_source(stale, "Pagina originale.", 2, page=1, sha256=sha)
        chat.save_message(self.cid, "assistant", attachment_context.file_link(good_ref), meta={"sources": [good_ref, old_ref]})

        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = await api.get(f"/api/chats/{self.cid}/export", params={"format": "zip"})
            self.assertEqual(response.status_code, 200, response.text if not response.is_success else "")
            with zipfile.ZipFile(BytesIO(response.content)) as bundle:
                package = json.loads(bundle.read("conversazione.json"))
                self.assertEqual([item["name"] for item in package["files"]], ["manuale.pdf"])
                filename = next(entry for entry in bundle.namelist() if entry != "conversazione.json")
                self.assertEqual(bundle.read(filename), allowed)
            imported = await api.post("/api/chats/import", files={"file": ("esempio.lumen.zip", response.content)})
            self.assertEqual(imported.status_code, 201, imported.text)
            cid = imported.json()["id"]
            state = (await api.get(f"/api/chats/{cid}")).json()
            source, outdated = state["messages"][-1]["meta"]["sources"]
            aid = source["asset_id"]
            self.assertEqual(state["messages"][0]["meta"]["portable_assets"], [{"id": aid, "name": "manuale.pdf"}])
            self.assertEqual(source["page"], 1)
            self.assertNotIn("asset_id", outdated)
            self.assertEqual((await api.get(f"/api/chats/{cid}/archive-assets/{aid}")).content, allowed)
            self.assertEqual((await api.get(f"/api/chats/{self.cid}/archive-assets/{aid}")).status_code, 404)

            repack = await api.get(f"/api/chats/{cid}/export", params={"format": "zip"})
            with zipfile.ZipFile(BytesIO(repack.content)) as bundle:
                self.assertIn(allowed, [bundle.read(entry) for entry in bundle.namelist() if entry.endswith(".pdf")])

            branch = await api.post(f"/api/chats/{cid}/branch", json={"copy_workspace": False})
            self.assertEqual(branch.status_code, 201, branch.text)
            await api.delete(f"/api/chats/{cid}")
            self.assertEqual((await api.get(f"/api/chats/{branch.json()['id']}/archive-assets/{aid}")).content, allowed)
            await api.delete(f"/api/chats/{branch.json()['id']}")
            self.assertIsNone(db.row("SELECT id FROM chat_archive_assets WHERE id=?", (aid,)))

            broken = BytesIO()
            with zipfile.ZipFile(broken, "w") as bundle:
                bundle.writestr("conversazione.json", json.dumps(package))
                bundle.writestr(filename, b"x" * len(allowed))
            before = len(db.rows("SELECT id FROM chats"))
            bad = await api.post("/api/chats/import", files={"file": ("non-integro.zip", broken.getvalue())})
            self.assertEqual(bad.status_code, 400)
            self.assertEqual(len(db.rows("SELECT id FROM chats")), before)

    async def test_zip_chat_keeps_the_library_document_name_and_project_scope(self):
        project = (await main.create_project({"name": "Interno"}))["id"]
        allowed = rag.ingest_upload(BytesIO(self.text_pdf("Pagina da conservare.")), "Guida di riferimento.pdf", None)
        denied = rag.ingest_upload(BytesIO(self.text_pdf("Documento riservato.")), "Privato.pdf", project)
        refs = [{"kind": "document", "ref": f"#doc-{doc['id']}-1-1234567890ab", "title": doc["name"],
                 "doc_id": doc["id"], "page": 1} for doc in (allowed, denied)]
        chat.save_message(self.cid, "user", "Quale pagina?")
        chat.save_message(self.cid, "assistant", "Vedi la guida.", meta={"sources": refs})
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = await api.get(f"/api/chats/{self.cid}/export", params={"format": "zip"})
            self.assertEqual(response.status_code, 200)
            with zipfile.ZipFile(BytesIO(response.content)) as bundle:
                package = json.loads(bundle.read("conversazione.json"))
            self.assertEqual([file["name"] for file in package["files"]], [allowed["name"]])
            exported = package["chat"]["messages"][-1]["sources"]
            self.assertIn("asset_id", exported[0])
            self.assertNotIn("asset_id", exported[1])

    async def test_imported_skill_resources_and_project_scope(self):
        home = self.data / "user"
        src = home / ".agents" / "skills" / "demo"
        (src / "references").mkdir(parents=True)
        (src / "SKILL.md").write_text("---\nname: demo\ndescription: Prova\nlicense: MIT\n---\nIstruzioni demo", "utf-8")
        (src / "references" / "istruzioni.md").write_text("Dettaglio tecnico.", "utf-8")
        (self.data / "privato.txt").write_text("Privato", "utf-8")
        p = await main.create_project({"name": "A", "skill_slugs": ["demo"]})
        other = await main.create_project({"name": "B", "skill_slugs": []})
        with patch.object(skills, "HOME", home), patch.object(skills, "CODEX_SKILLS_DIR", home / ".codex" / "skills"):
            catalog = await main.list_skills()
            self.assertEqual(catalog["importable"][0]["source"], "agents")
            await main.import_skill("demo", {"source": "agents"})
        allowed = tools.Ctx(self.cid, p)
        denied = tools.Ctx(self.cid, other)
        resource = "references/istruzioni.md"
        self.assertIn(resource, await tools.load_skill(allowed, "demo"))
        self.assertEqual(await tools.read_skill_file(allowed, "demo", resource), "Dettaglio tecnico.")
        await tools.copy_skill_file(allowed, "demo", resource, "modello.md")
        self.assertEqual((allowed.root / "modello.md").read_text("utf-8"), "Dettaglio tecnico.")
        with self.assertRaises(PermissionError):
            await tools.read_skill_file(allowed, "demo", "../../privato.txt")
        with self.assertRaises(LookupError):
            await tools.load_skill(denied, "demo")
        with self.assertRaises(ValueError):
            chat.build_extras("/demo", [], denied.root, project=other)
        skill = await main.get_skill("demo")
        self.assertEqual(skill["resources"], [resource])
        skills.save_skill("demo", "Descrizione aggiornata", "Istruzioni", "demo")
        self.assertIn("license: MIT", (await main.get_skill("demo"))["raw"])
        await main.toggle_skill("demo")
        with self.assertRaises(LookupError):
            await tools.load_skill(allowed, "demo")

    @staticmethod
    def skill_archive(entries):
        body = BytesIO()
        with zipfile.ZipFile(body, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path, content in entries:
                archive.writestr(path, content)
        return body.getvalue()

    async def test_skill_package_round_trip_preserves_manifest_and_resources(self):
        raw = ("\ufeff---\r\nname: scheda-tecnica\r\ndescription: Usa il formato di prova.\r\n"
               "license: MIT\r\nmetadata:\r\n  version: '1.2'\r\n---\r\nLeggi references/schema.txt.\r\n").encode()
        resources = {
            "references/schema.txt": b"SCHEMA-171",
            "references/esempio/SKILL.md": b"Un manifest di esempio.",
            "assets/modello.dat": b"\x00\xfd\x0f",
            "scripts/prova.py": b"MSG = 'file incluso nella skill'\n",
        }
        prefix = "wrapper/scheda-tecnica/"
        entries = [(prefix + "skill.md", raw), *[(prefix + name, data) for name, data in resources.items()],
                   ("wrapper/README.md", b"Descrizione dell'archivio."), ("__MACOSX/._skill", b"metadata")]
        package = self.skill_archive(entries)
        url = "/api/skills/package"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = await api.post(url, files={"file": ("scheda.skill", package)})
            self.assertEqual(response.status_code, 201, response.text)
            installed = response.json()
            self.assertEqual(installed["slug"], "scheda-tecnica")
            self.assertEqual(set(installed["resources"]), set(resources))
            root = skills.SKILLS_DIR / "scheda-tecnica"
            self.assertEqual((root / "SKILL.md").read_bytes(), raw)
            self.assertEqual({name: (root / name).read_bytes() for name in resources}, resources)
            self.assertFalse((root / "README.md").exists())

            project = await main.create_project({"skill_slugs": ["scheda-tecnica"]})
            foreign = await main.create_project({"skill_slugs": []})
            allowed = tools.Ctx(self.cid, project)
            self.assertIn("references/schema.txt", await tools.load_skill(allowed, "scheda-tecnica"))
            self.assertEqual(await tools.read_skill_file(allowed, "scheda-tecnica", "references/schema.txt"), "SCHEMA-171")
            with self.assertRaises(LookupError):
                await tools.load_skill(tools.Ctx(self.cid, foreign), "scheda-tecnica")

            duplicate = await api.post(url, files={"file": ("scheda.skill", package)})
            self.assertEqual(duplicate.status_code, 409)
            self.assertEqual((root / "SKILL.md").read_bytes(), raw)
            downloaded = await api.get("/api/skills/scheda-tecnica/package")
            self.assertEqual(downloaded.status_code, 200, downloaded.text[:100] if not downloaded.is_success else "")
            self.assertTrue(downloaded.headers["content-disposition"].endswith("scheda-tecnica.zip"))
            self.assertEqual(int(downloaded.headers["content-length"]), len(downloaded.content))
            with zipfile.ZipFile(BytesIO(downloaded.content)) as exported:
                files = {f.removeprefix("scheda-tecnica/"): exported.read(f) for f in exported.namelist()}
                self.assertEqual(files, {"SKILL.md": raw, **resources})
            copied = await api.post(url, data={"slug": "scheda-copia"}, files={"file": ("esportata.zip", downloaded.content)})
            self.assertEqual(copied.status_code, 201, copied.text)
            self.assertEqual(copied.json()["slug"], "scheda-copia")
            self.assertEqual(copied.json()["name"], "scheda-tecnica")
            self.assertEqual((skills.SKILLS_DIR / "scheda-copia" / "SKILL.md").read_bytes(), raw)

            standalone = await api.post(url, files={"file": ("guida.md", b"Istruzioni standalone.")})
            self.assertEqual(standalone.status_code, 201, standalone.text)
            self.assertEqual(standalone.json()["slug"], "guida")
            self.assertEqual(standalone.json()["body"], "Istruzioni standalone.")

    async def test_rejected_skill_archives_leave_catalog_untouched(self):
        raw = b"---\nname: pacchetto-demo\ndescription: Test\n---\nIstruzioni.\n"
        link = zipfile.ZipInfo("demo/references/link.txt")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        manifest = ("demo/SKILL.md", raw)
        invalid = [
            [manifest, ("demo/../fuori.txt", b"file fuori dalla skill")],
            [manifest, ("demo/resources/CON.txt", b"nome riservato")],
            [manifest, ("demo/resources/schema.txt:stream", b"nome non valido")],
            [manifest, ("demo/dati.md", b"prima"), ("demo/DATI.md", b"seconda")],
            [manifest, ("demo/documenti", b"file"), ("demo/documenti/note.md", b"cartella")],
            [manifest, (link, b"esempio.txt")],
            [manifest, ("altra/SKILL.md", raw)],
            [("demo/istruzioni.txt", raw)],
        ]
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            for entries in invalid:
                with self.subTest(paths=[str(name) for name, _ in entries]):
                    package = self.skill_archive(entries)
                    result = await api.post("/api/skills/package", files={"file": ("esempio.zip", package)})
                    self.assertEqual(result.status_code, 400, result.text)
                    self.assertEqual(list(skills.SKILLS_DIR.iterdir()), [])
            package = self.skill_archive([manifest, ("demo/assets/test.txt", b"A" * 2048)])
            with patch.object(skills, "MAX_SKILL_BYTES", 512):
                oversized = await api.post("/api/skills/package", files={"file": ("esempio.zip", package)})
                self.assertEqual(oversized.status_code, 400)
            broken = await api.post("/api/skills/package", files={"file": ("esempio.skill", b"Non un archivio")})
            self.assertEqual(broken.status_code, 400)
            self.assertEqual(list(skills.SKILLS_DIR.iterdir()), [])

    async def test_web_search_provider_and_result_metadata(self):
        config.save_settings({"search": {"provider": "brave", "region": "fr-fr", "max_results": 3,
                                         "brave_key_env": "LUMEN_TEST_SEARCH_KEY"}})

        def fake_server(request):
            self.assertEqual(request.headers["x-subscription-token"], "key-for-test")
            self.assertEqual(request.url.params["country"], "FR")
            self.assertEqual(request.url.params["search_lang"], "fr")
            self.assertEqual(request.url.params["freshness"], "pw")
            self.assertEqual(request.url.params["count"], "3")
            return Response(200, json={"web": {"results": [
                {"url": "https://example.com/doc#one", "title": "<b>Doc</b>", "description": "Due &amp; tre"},
                {"url": "https://example.com/doc#two", "title": "duplicato"},
                {"url": "http://127.0.0.1/doc", "title": "locale"},
                {"url": "file:///test.txt", "title": "file"},
            ]}})

        with (patch.dict("os.environ", {"LUMEN_TEST_SEARCH_KEY": "key-for-test"}),
              patch.object(web_tools.httpx, "AsyncClient",
                           side_effect=lambda **opts: AsyncClient(transport=MockTransport(fake_server), **opts))):
            result = await web_tools.search("Recherche", period="w")
        self.assertEqual(result.sources, [
            {"url": "https://example.com/doc", "title": "Doc", "snippet": "Due & tre", "kind": "search"},
        ])
        self.assertEqual(result.source_context, {"provider": "brave", "region": "fr-fr", "period": "w"})
        self.assertIn("https://example.com/doc", result.text)

    async def test_ddgs_timeout_is_reported_as_tool_error(self):
        error = subprocess.TimeoutExpired("DDGS", 24)
        with patch.object(web_tools.subprocess, "run", side_effect=error) as worker:
            with self.assertRaisesRegex(RuntimeError, "limite di attesa"):
                await web_tools.search("ricerca di prova")
        self.assertEqual(worker.call_args.kwargs["timeout"], 40)

    async def test_web_reader_pins_public_destination_and_records_effective_url(self):
        requested = []

        def fake_server(request):
            requested.append(request.url.path)
            self.assertEqual(request.url.host, "93.184.215.14")
            self.assertEqual(request.headers["host"], "public.example")
            self.assertEqual(request.extensions["sni_hostname"], "public.example")
            if request.url.path == "/inizio":
                return Response(302, headers={"location": "/effettiva"})
            return Response(200, headers={"content-type": "text/html"}, text=(
                "<html><head><title>Pagina di riferimento</title></head><body>"
                "<main><p>Un testo di esempio per verificare la pagina effettivamente aperta.</p></main></body></html>"
            ))

        with (patch.object(web_tools, "_resolve", AsyncMock(return_value=["93.184.215.14"])),
              patch.object(web_tools.httpx, "AsyncClient",
                           side_effect=lambda **opts: AsyncClient(transport=MockTransport(fake_server), **opts))):
            result = await web_tools.fetch("https://public.example/inizio")
        self.assertEqual(requested, ["/inizio", "/effettiva"])
        self.assertEqual(result.sources[0]["url"], "https://public.example/effettiva")
        self.assertEqual(result.sources[0]["kind"], "read")
        self.assertEqual(result.source_context, {"requested_url": "https://public.example/inizio"})
        self.assertIn("Pagina di riferimento", result.text)

    async def test_web_reader_does_not_follow_redirect_to_local_service(self):
        response = web_tools.Download(302, "", b"", "http://127.0.0.1/locale")
        address = [(2, 1, 6, "", ("93.184.215.14", 443))]
        loop = asyncio.get_running_loop()
        with (patch.object(loop, "getaddrinfo", AsyncMock(return_value=address)),
              patch.object(web_tools, "_http_download", AsyncMock(return_value=response)) as request):
            with self.assertRaises(PermissionError):
                await web_tools.fetch("https://public.example/")
        request.assert_awaited_once()

    async def test_local_web_read_asks_and_stores_source_after_approval(self):
        url = "http://127.0.0.1:1234/appunti"
        item = {"url": url, "title": "Appunti", "snippet": "Testo", "kind": "read"}
        evidence = web_tools.Evidence("Testo", [item], source_context={"requested_url": url})

        async def local_stream(payload, run):
            if payload["messages"][-1]["role"] == "user":
                yield {"choices": [{"delta": {"tool_calls": [
                    {"id": "local_web", "function": {"name": "fetch_url", "arguments": json.dumps({"url": url})}},
                ]}}]}
            else:
                yield {"choices": [{"delta": {"content": "Letto."}}]}

        with (patch.object(chat, "stream_local", local_stream),
              patch.object(chat.manager, "state", {"status": "ready"}),
              patch.object(web_tools, "fetch", AsyncMock(return_value=evidence)) as read):
            opts = {"model": "local", "tools": ["web"], "permission_mode": "ask"}
            async for event in chat.run_turn(self.cid, "Leggi gli appunti.", [], opts):
                if event["type"] == "approval":
                    read.assert_not_awaited()
                    self.assertTrue(chat.resolve_approval(self.cid, event["id"], "allow"))
        read.assert_awaited_once_with(url, allow_private=True)
        stored = [m for m in chat.history(self.cid) if m["role"] == "tool"]
        self.assertEqual(stored[0]["meta"]["sources"], [item])
        self.assertEqual(stored[0]["meta"]["source_context"], {"requested_url": url})

    @staticmethod
    def sse(*events):
        return Response(200, headers={"content-type": "text/event-stream"},
                        text="".join("data: " + json.dumps(e) + "\n\n" for e in events))

    async def test_native_anthropic_receives_the_saved_answer_as_tool_result(self):
        requests = []
        form = {"questions": [{"question": "Chi legge il documento?", "options": ["IT", "Vendite"]}]}

        def fake_server(request):
            body = json.loads(request.content)
            requests.append(body)
            self.assertIn("ask_user", {tool["name"] for tool in body["tools"]})
            stopped = {"type": "message_stop"}
            closed = {"type": "content_block_stop", "index": 0}
            if len(requests) == 1:
                return self.sse(
                    {"type": "content_block_start", "index": 0, "content_block": {
                        "type": "tool_use", "id": "toolu_clarify", "name": "ask_user", "input": form,
                    }},
                    closed, {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, stopped,
                )
            result = body["messages"][-1]["content"][0]
            self.assertEqual(result["tool_use_id"], "toolu_clarify")
            self.assertEqual(json.loads(result["content"])["answers"][0]["answer"], "Supporto tecnico")
            return self.sse(
                {"type": "content_block_start", "index": 0,
                 "content_block": {"type": "text", "text": "Documento per il supporto tecnico."}},
                closed, {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, stopped,
            )

        endpoint = api_endpoints.save(api_endpoints.EndpointConfig(
            name="API di prova", protocol="anthropic", base_url="https://test.example", models=["test"],
        ))
        opts = {"model": f"api:{endpoint.id}:test", "planning": True}
        transport = MockTransport(fake_server)
        with patch.object(api_endpoints, "client", side_effect=lambda *args: AsyncClient(transport=transport)):
            async for event in chat.run_turn(self.cid, "Pianifica il documento", [], opts):
                if event["type"] == "input_requested":
                    reply = await main.chat_input(self.cid, main.clarifications.Reply(
                        id=event["id"], answers=["Supporto tecnico"],
                    ))
                    self.assertTrue(reply["ok"])
        self.assertEqual(len(requests), 2)
        self.assertEqual(chat.history(self.cid)[-1]["content"], "Documento per il supporto tecnico.")

    async def test_anthropic_native_vision_tool_approval_and_summary(self):
        calls = []
        image = "data:image/png;base64,AAAA"

        def fake_server(request):
            self.assertEqual(request.headers["x-api-key"], "lumen-test-anthropic")
            self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
            self.assertNotIn("authorization", request.headers)
            if request.url.path == "/v1/models":
                return Response(200, json={"data": [{"id": "claude-test"}], "has_more": False})
            self.assertEqual(request.url.path, "/v1/messages")
            body = json.loads(request.content)
            self.assertEqual(body["model"], "claude-test")
            if not body["stream"]:
                return Response(200, json={"content": [{"type": "text", "text": "Riassunto Claude."}]})
            self.assertEqual(body["max_tokens"], 3000)
            self.assertIn("istruzioni tecniche", body["system"])
            self.assertEqual(body["messages"][0]["content"][-1], {"type": "image", "source": {
                "type": "base64", "media_type": "image/png", "data": "AAAA",
            }})
            self.assertTrue(any(t["name"] == "write_file" and "input_schema" in t for t in body["tools"]))
            calls.append(body)
            usage = {"type": "message_start", "message": {"usage": {"input_tokens": 40, "cache_read_input_tokens": 3}}}
            finished = {"type": "message_stop"}
            if len(calls) == 1:
                return self.sse(
                    usage, {"type": "content_block_start", "index": 0,
                            "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Preparo."}},
                    {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "firma-api-test"}},
                    {"type": "content_block_stop", "index": 0},
                    {"type": "content_block_start", "index": 1,
                     "content_block": {"type": "tool_use", "id": "toolu_123", "name": "write_file", "input": {}}},
                    {"type": "content_block_delta", "index": 1,
                     "delta": {"type": "input_json_delta", "partial_json": '{"path":"memo.txt",'}},
                    {"type": "content_block_delta", "index": 1,
                     "delta": {"type": "input_json_delta", "partial_json": '"content":"Appunti"}'}},
                    {"type": "content_block_stop", "index": 1},
                    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 15}}, finished,
                )
            thinking, tool = body["messages"][-2]["content"]
            self.assertEqual(thinking, {"type": "thinking", "thinking": "Preparo.", "signature": "firma-api-test"})
            self.assertEqual(tool["input"], {"path": "memo.txt", "content": "Appunti"})
            self.assertEqual(body["messages"][-1]["content"][0]["tool_use_id"], "toolu_123")
            self.assertIn("memo.txt", body["messages"][-1]["content"][0]["content"])
            return self.sse(
                usage, {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Salvato."}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 4}}, finished,
            )

        endpoint = api_endpoints.save(api_endpoints.EndpointConfig(
            name="Claude", protocol="anthropic", base_url="https://test.example", key_env="LUMEN_TEST_ANTHROPIC",
            models=["claude-test"], max_output_tokens=3000, vision=True,
        ))
        opts = {"model": f"api:{endpoint.id}:claude-test", "tools": ["files"], "permission_mode": "ask",
                "system_prompt": "istruzioni tecniche"}
        file = tools.Ctx(self.cid, None).root / "memo.txt"
        events = []
        with (patch.dict("os.environ", {"LUMEN_TEST_ANTHROPIC": "lumen-test-anthropic"}),
              patch.object(api_endpoints.httpx, "AsyncClient",
                           side_effect=lambda **opts: AsyncClient(transport=MockTransport(fake_server), **opts))):
            self.assertEqual(await api_endpoints.discover(endpoint), ["claude-test"])
            async for event in chat.run_turn(self.cid, "Salva gli appunti.", [image], opts):
                events.append(event)
                if event["type"] == "approval":
                    self.assertFalse(file.exists())
                    self.assertTrue(chat.resolve_approval(self.cid, event["id"], "allow"))
            self.assertFalse(any(ev["type"] == "error" for ev in events), events)
            self.assertEqual(await api_endpoints.summarize(endpoint, "claude-test", "Riassumi"), "Riassunto Claude.")
        self.assertEqual(len(calls), 2)
        self.assertEqual(file.read_text("utf-8"), "Appunti")
        self.assertEqual(chat.history(self.cid)[-1]["meta"]["stats"]["prompt_tokens"], 43)
        state = await main.get_chat(self.cid)
        self.assertNotIn("firma-api-test", json.dumps(state))
        self.assertNotIn("firma-api-test", json.dumps(events))

    async def test_ollama_catalog_chat_and_tool_round_trip(self):
        requests = []
        seen_tools = []
        image = "data:image/png;base64,AAAA"

        def lines(*events):
            return Response(200, headers={"content-type": "application/x-ndjson; charset=utf-8"},
                            text="\n".join(map(json.dumps, events)) + "\n")

        def server(request):
            path = request.url.path
            if path == "/api/tags":
                return Response(200, json={"models": [
                    {"model": "prova:latest"}, {"name": "vettori:latest"}, {"name": "legacy:latest"},
                ]})
            body = json.loads(request.content)
            if path == "/api/show":
                if body["model"] == "legacy:latest":
                    return Response(404)
                if body["model"] == "vettori:latest":
                    return Response(200, json={"capabilities": ["embedding"]})
                return Response(200, json={
                    "capabilities": ["completion", "vision", "tools", "thinking"],
                    "parameters": "temperature 0.6\n num_ctx 8192\nnum_predict\t512",
                    "model_info": {"prova.context_length": 131072},
                    "thinking": {"values": [False, True, "high", "high", "low latency", 1, None, ""]},
                })
            self.assertEqual(path, "/api/chat")
            self.assertEqual(body["model"], "prova:latest")
            self.assertEqual(body["options"]["num_ctx"], 8192)
            if not body["stream"]:
                self.assertEqual(body["options"]["num_predict"], 42)
                self.assertNotIn("think", body)
                return Response(200, json={"done": True, "message": {"content": "Riassunto locale."}})
            self.assertEqual(body["options"]["num_predict"], 512)
            self.assertEqual(body["think"], "high")
            self.assertEqual(next(m for m in body["messages"] if m["role"] == "user")["images"], ["AAAA"])
            self.assertIn("write_file", [tool["function"]["name"] for tool in body["tools"]])
            requests.append(body)
            end = {"done": True, "done_reason": "stop", "eval_count": 24, "eval_duration": 2_000_000_000,
                   "prompt_eval_count": 70, "prompt_eval_duration": 1_000_000_000}
            if len(requests) == 1:
                return lines({"message": {"thinking": "Preparo la prova."}, "done": False},
                             {"message": {"tool_calls": [{"id": "ollama-tool-1", "function": {
                                 "name": "write_file", "arguments": {"path": "prova.txt", "content": "Nota"},
                             }}]}, "done": False},
                             {"message": {"tool_calls": [{"function": {
                                 "name": "read_file", "arguments": {"path": "prova.txt"},
                             }}]}, "done": False}, end)
            assistant, write_result, read_result = body["messages"][-3:]
            self.assertEqual(assistant["thinking"], "Preparo la prova.")
            self.assertEqual([call["function"]["name"] for call in assistant["tool_calls"]], ["write_file", "read_file"])
            self.assertEqual(assistant["tool_calls"][0]["id"], "ollama-tool-1")
            self.assertEqual((write_result["role"], write_result["tool_name"], write_result["tool_call_id"]),
                             ("tool", "write_file", "ollama-tool-1"))
            self.assertEqual(read_result["tool_name"], "read_file")
            self.assertNotIn("tool_call_id", read_result)
            self.assertIn("Nota", read_result["content"])
            return lines({"message": {"content": "File verificato."}, "done": False}, end)

        transport = MockTransport(server)
        config = {"protocol": "ollama", "base_url": "http://127.0.0.1:11434", "name": "Ollama"}
        file = tools.Ctx(self.cid, None).root / "prova.txt"
        with patch.object(api_endpoints, "client", side_effect=lambda *args: AsyncClient(transport=transport)):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                found = (await api.post("/api/endpoints/discover?details=true", json=config)).json()
                self.assertEqual(found["models"], ["legacy:latest", "prova:latest"])
                self.assertEqual(found["catalog"][0]["profile"], {})
                profile = found["catalog"][1]["profile"]
                self.assertEqual(profile, {"tools": True, "vision": True, "thinking_values": [False, True, "high", "low latency"],
                                           "context_tokens": 8192, "max_output_tokens": 512})
                saved = (await api.post("/api/endpoints", json={**config, "models": ["prova:latest"],
                                        "model_overrides": {"prova:latest": profile}})).json()
            self.assertEqual(saved["base_url"], "http://127.0.0.1:11434/api")
            opts = {"model": f"api:{saved['id']}:prova:latest", "tools": ["files"], "permission_mode": "ask",
                    "effort": 'ollama:"high"'}
            events = []
            async with asyncio.timeout(15), aclosing(chat.run_turn(self.cid, "Leggi il grafico e salva una nota.", [image], opts)) as stream:
                async for event in stream:
                    events.append(event)
                    if event["type"] == "approval":
                        seen_tools.append(event)
                        if len(seen_tools) == 1:
                            self.assertFalse(file.exists())
                        self.assertTrue(chat.resolve_approval(self.cid, event["id"], "allow"))
            self.assertFalse(any(ev["type"] == "error" for ev in events), events)
            self.assertTrue(seen_tools)
            endpoint = api_endpoints.get(saved["id"])
            self.assertEqual(await api_endpoints.summarize(endpoint, "prova:latest", "Riassumi", max_tokens=42),
                             "Riassunto locale.")
        self.assertEqual(len(requests), 2)
        self.assertEqual(file.read_text("utf-8"), "Nota")
        assistant = chat.history(self.cid)[-1]
        self.assertEqual(assistant["content"], "File verificato.")
        self.assertEqual(assistant["meta"]["stats"]["prompt_tokens"], 70)
        self.assertEqual(assistant["meta"]["stats"]["tps"], 12)

    async def test_ollama_does_not_yield_tools_from_an_interrupted_stream(self):
        event = {"message": {"tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "prova.txt"}}}]}}
        transport = MockTransport(lambda _: Response(200, headers={"content-type": "application/x-ndjson"},
                                                     text=json.dumps(event) + "\n"))
        endpoint = api_endpoints.Endpoint(id="ollama", protocol="ollama", name="Ollama", base_url="http://localhost:11434")
        out = []
        with patch.object(api_endpoints, "client", side_effect=lambda *args: AsyncClient(transport=transport)):
            with self.assertRaisesRegex(native_protocols.ProtocolError, "prima del completamento"):
                async for chunk in api_endpoints.stream(endpoint, {"model": "test", "messages": [], "stream": True}):
                    out.append(chunk)
        self.assertEqual(out, [])

    async def test_gemini_catalog_parallel_tools_and_history_across_endpoints(self):
        calls = []
        secret_call, final_signature = "firma-call-gemini", "firma-testo-gemini"
        tool_part = {"functionCall": {"name": "list_files", "args": {}, "id": "gem-one"},
                     "thoughtSignature": secret_call}
        second_tool = {"functionCall": {"name": "read_file", "args": {"path": "nota.txt"}, "id": "gem-two"}}
        final_part = {"text": "Letto.", "thoughtSignature": final_signature}

        def candidate(*parts, finish=None):
            item = {"content": {"role": "model", "parts": list(parts)}}
            if finish:
                item["finishReason"] = finish
            return {"candidates": [item]}

        def fake_server(request):
            self.assertEqual(request.headers["x-goog-api-key"], "lumen-test-gemini")
            if request.url.path == "/v1beta/models":
                if request.url.params.get("pageToken"):
                    self.assertEqual(request.url.params["pageToken"], "next")
                    return Response(200, json={"models": [
                        {"name": "models/gemini-secondo", "supportedGenerationMethods": ["generateContent"]},
                    ]})
                return Response(200, json={"models": [
                    {"name": "models/gemini-test", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/embed", "supportedGenerationMethods": ["embedContent"]},
                ], "nextPageToken": "next"})
            if request.url.path.endswith(":generateContent"):
                return Response(200, json=candidate({"text": "Riassunto Gemini."}, finish="STOP"))
            self.assertEqual(request.url.path, "/v1beta/models/gemini-test:streamGenerateContent")
            self.assertEqual(request.url.params["alt"], "sse")
            body = json.loads(request.content)
            calls.append(body)
            self.assertIn("systemInstruction", body)
            self.assertIn("parametersJsonSchema", body["tools"][0]["functionDeclarations"][0])
            contents = body["contents"]
            if len(calls) == 1:
                return self.sse(candidate(tool_part, second_tool, finish="STOP"))
            if len(calls) == 2:
                self.assertEqual(contents[-2]["parts"], [tool_part, second_tool])
                responses = [p["functionResponse"] for p in contents[-1]["parts"]]
                self.assertEqual([p["id"] for p in responses], ["gem-one", "gem-two"])
                self.assertEqual(responses[1]["response"], {"output": "contenuto locale"})
                return self.sse(candidate(final_part, finish="STOP"),
                                {"usageMetadata": {"promptTokenCount": 55, "candidatesTokenCount": 5, "thoughtsTokenCount": 2}})
            if len(calls) == 3:
                self.assertEqual(contents[-2]["parts"], [final_part])
            else:
                self.assertNotIn("thoughtSignature", json.dumps(body))
                self.assertNotIn('"functionCall"', json.dumps(contents))
                self.assertIn("contenuto locale", json.dumps(contents))
            return self.sse(candidate({"text": "Ricevuto."}, finish="STOP"))

        config = api_endpoints.EndpointConfig(
            name="Gemini", protocol="gemini", base_url="https://test.example", key_env="LUMEN_TEST_GEMINI",
            models=["models/gemini-test"],
        )
        endpoint, other = api_endpoints.save(config), api_endpoints.save(config)
        (tools.Ctx(self.cid, None).root / "nota.txt").write_text("contenuto locale", "utf-8")
        with (patch.dict("os.environ", {"LUMEN_TEST_GEMINI": "lumen-test-gemini"}),
              patch.object(api_endpoints.httpx, "AsyncClient",
                           side_effect=lambda **opts: AsyncClient(transport=MockTransport(fake_server), **opts))):
            self.assertEqual(await api_endpoints.discover(endpoint), ["gemini-secondo", "gemini-test"])
            for dest, question in ((endpoint, "Leggi la nota"), (endpoint, "Continua"), (other, "Passo a un'altra connessione")):
                result = await self.turn(question, f"api:{dest.id}:models/gemini-test", tools=["files"])
                self.assertFalse(any(ev["type"] == "error" for ev in result), result)
            self.assertEqual(await api_endpoints.summarize(endpoint, "models/gemini-test", "Riassumi"), "Riassunto Gemini.")
        self.assertEqual(len(calls), 4)
        self.assertNotIn(final_signature, json.dumps(await main.get_chat(self.cid)))
        answer = next(m for m in chat.history(self.cid) if m["content"] == "Letto.")
        self.assertEqual(answer["meta"]["stats"]["tokens"], 7)

    async def test_native_incomplete_stream_never_yields_tools(self):
        async def chunks():
            yield {"type": "content_block_start", "index": 0,
                   "content_block": {"type": "tool_use", "id": "toolu_bad", "name": "write_file", "input": {}}}
            yield {"type": "content_block_delta", "index": 0,
                   "delta": {"type": "input_json_delta", "partial_json": '{"path":'}}

        with self.assertRaisesRegex(native_protocols.ProtocolError, "prima del completamento"):
            async for chunk in native_protocols.anthropic_events(chunks()):
                self.fail(f"Evento eseguibile inatteso: {chunk}")

    async def test_branch_from_user_message_copies_prefix_and_current_workspace(self):
        opts = {"model": "cli:codex", "permission_mode": "ask"}
        db.execute("UPDATE chats SET title=?, model=?, meta=? WHERE id=?", (
            "Originale", "cli:codex", json.dumps({
                "options": opts, "pinned": True, "session_codex": {"id": "sessione-originale"}, "plan": [{"content": "vecchio"}],
            }), self.cid,
        ))
        root = tools.Ctx(self.cid, None).root
        attachment = workspace.save_upload(root, "nota.txt", b"allegato")
        (root / "memo.txt").write_text("stato corrente", "utf-8")
        (root / "node_modules").mkdir()
        (root / "node_modules" / "cache.js").write_text("generato", "utf-8")
        with patch.object(db, "now", return_value=100.0):
            first = chat.save_message(self.cid, "user", "Domanda", meta={"attachments": [{"path": attachment}]})
            later = chat.save_message(self.cid, "assistant", "Risposta dopo il punto scelto")
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            response = await api.post(f"/api/chats/{self.cid}/branch", json={"message_id": first["id"], "title": "Variante"})
            self.assertEqual(response.status_code, 201, response.text)
            new = response.json()
            self.assertEqual(new["copied_files"], 2)
            branch = (await api.get(f"/api/chats/{new['id']}")).json()
            original = (await api.get(f"/api/chats/{self.cid}")).json()
        self.assertEqual([m["id"] for m in original["messages"]], [first["id"], later["id"]])
        self.assertEqual([m["content"] for m in branch["messages"]], ["Domanda"])
        self.assertNotEqual(branch["messages"][0]["id"], first["id"])
        self.assertEqual(branch["chat"]["meta"]["options"], opts)
        self.assertNotIn("session_codex", branch["chat"]["meta"])
        self.assertNotIn("pinned", branch["chat"]["meta"])
        self.assertNotIn("plan", branch["chat"]["meta"])
        self.assertEqual(branch["chat"]["meta"]["branch"]["message_id"], first["id"])
        self.assertTrue(branch["chat"]["meta"]["branch"]["origin_exists"])
        dest = tools.Ctx(new["id"], None).root
        self.assertEqual((dest / attachment).read_bytes(), b"allegato")
        self.assertEqual((dest / "memo.txt").read_text("utf-8"), "stato corrente")
        self.assertFalse((dest / "node_modules").exists())
        (dest / "memo.txt").write_text("ramo", "utf-8")
        self.assertEqual((root / "memo.txt").read_text("utf-8"), "stato corrente")

    async def test_project_branch_shares_workspace_and_only_reuses_an_applicable_summary(self):
        p = await main.create_project({"name": "Progetto"})
        await main.update_chat(self.cid, {"project_id": p["id"]})
        work = tools.Ctx(self.cid, p).root
        (work / "comune.txt").write_text("progetto", "utf-8")
        first = chat.save_message(self.cid, "user", "Primo")
        second = chat.save_message(self.cid, "assistant", "Secondo")
        chat.save_message(self.cid, "user", "Ultimo")
        db.execute("UPDATE messages SET compacted=1 WHERE id IN (?, ?)", (first["id"], second["id"]))
        db.execute("UPDATE chats SET summary='Riassunto di primo e secondo' WHERE id=?", (self.cid,))
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            path = f"/api/chats/{self.cid}/branch"
            past = await api.post(path, json={"message_id": first["id"]})
            self.assertEqual(past.status_code, 201, past.text)
            full = await api.post(path, json={})
            self.assertEqual(full.status_code, 201, full.text)
            old = (await api.get(f"/api/chats/{past.json()['id']}")).json()
            entire = (await api.get(f"/api/chats/{full.json()['id']}")).json()
            origin = await api.get(f"/api/chats/{self.cid}")
        self.assertEqual(old["chat"]["project_id"], p["id"])
        self.assertEqual(past.json()["copied_files"], 0)
        self.assertEqual(old["chat"]["summary"], "")
        self.assertEqual([m["compacted"] for m in old["messages"]], [0])
        self.assertEqual(entire["chat"]["summary"], "Riassunto di primo e secondo")
        self.assertEqual([m["compacted"] for m in entire["messages"]], [1, 1, 0])
        self.assertEqual(origin.json()["chat"]["summary"], "Riassunto di primo e secondo")
        self.assertEqual(tools.Ctx(past.json()["id"], p).root, work)

    async def test_branch_validates_anchor_and_does_not_leave_rows_after_file_error(self):
        other = (await main.create_chat({}))["id"]
        foreign = chat.save_message(other, "user", "Altra chat")
        root = tools.Ctx(self.cid, None).root
        (root / "nota.txt").write_text("file", "utf-8")
        path = f"/api/chats/{self.cid}/branch"
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            self.assertEqual((await api.post(path, json={"message_id": foreign["id"]})).status_code, 404)
            with patch("lumen.branches.shutil.copy2", side_effect=OSError("Errore di copia")):
                self.assertEqual((await api.post(path, json={})).status_code, 400)
        self.assertEqual(len(db.rows("SELECT id FROM chats")), 2)
        self.assertEqual(list(root.parent.iterdir()), [root])
        self.assertNotIn(self.cid, chat.BRANCHING)

    async def test_undo_restores_exact_bytes_and_blocks_out_of_date_diff(self):
        root = tools.Ctx(self.cid, None).root.resolve()
        path = root / "tecnico.txt"
        initial = b"\xef\xbb\xbfprima\r\nseconda\r\n"
        path.write_bytes(initial)
        before = workspace.snapshot(root)
        path.write_bytes(b"modificato dal modello\n")
        workspace.record_changes(self.cid, root, before, workspace.snapshot(root), isolated=True)
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
            base_url = f"/api/chats/{self.cid}/changes"
            [entry] = (await api.get(base_url)).json()
            self.assertIn("+modificato dal modello", entry["undo"]["diff"])
            action = f"{base_url}/{entry['undo']['id']}/undo"
            path.write_bytes(b"modifica manuale")
            reply = await api.post(action, json={})
            self.assertEqual(reply.status_code, 409, reply.text)
            self.assertEqual(path.read_bytes(), b"modifica manuale")
            path.write_bytes(b"modificato dal modello\n")
            reply = await api.post(action, json={})
            self.assertEqual(reply.status_code, 200, reply.text)
            self.assertEqual(path.read_bytes(), initial)
            self.assertEqual((await api.get(base_url)).json(), [])
            self.assertEqual((await api.post(action, json={})).status_code, 409)

    async def test_undo_created_and_deleted_binary_files(self):
        root = tools.Ctx(self.cid, None).root.resolve()
        initial = b"\x00\x01\xff\x02"
        deleted = root / "eliminato.dat"
        created = root / "creato.dat"
        deleted.write_bytes(initial)
        before = workspace.snapshot(root)
        deleted.unlink()
        created.write_bytes(b"\x00nuovo")
        workspace.record_changes(self.cid, root, before, workspace.snapshot(root), isolated=True)
        changes = workspace.changes(self.cid, root)
        self.assertEqual({e["undo"]["kind"] for e in changes}, {"deleted", "added"})
        for change in changes:
            self.assertEqual(workspace.undo(self.cid, root, change["undo"]["id"]), change["path"])
        self.assertEqual(deleted.read_bytes(), initial)
        self.assertFalse(created.exists())

    async def test_undo_rejects_newer_changes_in_shared_workspace(self):
        p = await main.create_project({"name": "Progetto condiviso"})
        await main.update_chat(self.cid, {"project_id": p["id"]})
        other = (await main.create_chat({"project_id": p["id"]}))["id"]
        root = tools.Ctx(self.cid, p).root.resolve()
        path = root / "comune.txt"
        path.write_text("iniziale", "utf-8")
        for cid, text in ((self.cid, "prima modifica"), (other, "seconda modifica"), (other, "prima modifica")):
            before = workspace.snapshot(root)
            path.write_text(text, "utf-8")
            workspace.record_changes(cid, root, before, workspace.snapshot(root), isolated=True)
        [entry] = workspace.changes(self.cid, root)
        with self.assertRaisesRegex(workspace.UndoConflict, "più recente"):
            workspace.undo(self.cid, root, entry["undo"]["id"])
        self.assertEqual(path.read_text("utf-8"), "prima modifica")
        pending = chat.Run()
        pending.workspace = root
        with patch.dict(chat.RUNS, {other: pending}):
            async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as api:
                reply = await api.post(f"/api/chats/{self.cid}/changes/{entry['undo']['id']}/undo")
                self.assertEqual(reply.status_code, 409)
                self.assertIn("operazione in corso", reply.json()["detail"])

    async def test_legacy_and_overlapping_changes_keep_diff_without_undo(self):
        root = tools.Ctx(self.cid, None).root.resolve()
        db.execute(
            "INSERT INTO file_changes(id, chat_id, path, kind, before, after, binary, created) VALUES (?,?,?,?,?,?,?,?)",
            ("legacy", self.cid, "vecchio.txt", "modified", "storico", "attuale", 0, db.now()),
        )
        before = workspace.snapshot(root)
        (root / "nuovo.txt").write_text("creato", "utf-8")
        workspace.record_changes(self.cid, root, before, workspace.snapshot(root), isolated=False)
        found = {c["path"]: c for c in workspace.changes(self.cid, root)}
        self.assertIn("+attuale", found["vecchio.txt"]["diff"])
        self.assertIsNone(found["vecchio.txt"]["undo"])
        self.assertIsNone(found["nuovo.txt"]["undo"])

    async def test_binary_snapshots_do_not_exhaust_the_text_diff_budget(self):
        root = tools.Ctx(self.cid, None).root.resolve()
        (root / "a.dat").write_bytes(b"\x00\x01\x02\x03")
        (root / "b.txt").write_text("testo", "utf-8")
        with patch.object(workspace, "MAX_SNAPSHOT", 5), patch.object(workspace, "MAX_BINARY_SNAPSHOT", 4):
            snapshot = workspace.snapshot(root)
        self.assertEqual(snapshot.files["b.txt"].text, "testo")
        self.assertEqual(snapshot.files["a.dat"].data, b"\x00\x01\x02\x03")

    async def test_undo_rolls_back_files_if_database_write_fails(self):
        root = tools.Ctx(self.cid, None).root.resolve()
        path = root / "nota.txt"
        path.write_text("prima", "utf-8")
        before = workspace.snapshot(root)
        path.write_text("dopo", "utf-8")
        workspace.record_changes(self.cid, root, before, workspace.snapshot(root), isolated=True)
        [entry] = workspace.changes(self.cid, root)

        class FaultyConnection:
            def __init__(self, conn):
                self.conn = conn

            def execute(self, query, params=()):
                if query.startswith("UPDATE file_changes SET undone"):
                    raise sqlite3.OperationalError("scrittura simulata fallita")
                return self.conn.execute(query, params)

            def __enter__(self):
                return self.conn.__enter__()

            def __exit__(self, *exc):
                return self.conn.__exit__(*exc)

            def close(self):
                self.conn.close()

        connect = db.connect
        with patch.object(db, "connect", side_effect=lambda: FaultyConnection(connect())):
            with self.assertRaises(sqlite3.OperationalError):
                workspace.undo(self.cid, root, entry["undo"]["id"])
        self.assertEqual(path.read_text("utf-8"), "dopo")
        self.assertEqual(list(root.iterdir()), [path])
        self.assertEqual(workspace.changes(self.cid, root)[0]["undo"]["id"], entry["undo"]["id"])
