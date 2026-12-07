import asyncio
import subprocess
import threading
import unittest
from unittest.mock import AsyncMock, patch

from lumen import engine_updates, engines, strata


class StrataPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_can_reload_installed_catalog_variant_by_its_id(self):
        manager = engines.EngineManager()
        row = {"id": "qwen4-ud-iq4_xs", "family_title": "Qwen4", "family": "qwen4-35b-a3b", "variant": "UD-IQ4_XS"}
        mid = strata.MODEL_PREFIX + row["id"]

        async def pretend_load(engine, model, params):
            cmd = engines.command_for(engine, model, params)
            self.assertIn("--family", cmd)
            self.assertEqual(cmd[cmd.index("--model") + 1], "UD-IQ4_XS")
            self.assertNotIn("--model-path", cmd)
            self.assertTrue(model["installed_only"])
            manager.state = {"status": "ready", "engine": engine, "model_id": model["id"]}

        with patch.object(strata, "bridge", return_value={"models": [row]}), patch.object(
            engines, "find_strata", return_value="strata",
        ), patch.object(engines.db, "row", return_value=None), patch.object(
            manager, "_load_locked", side_effect=pretend_load,
        ):
            async with manager.lease(("strata", mid)) as state:
                self.assertEqual(state["model_id"], mid)

    async def test_incompatible_variant_does_not_stop_the_active_engine(self):
        manager = engines.EngineManager()
        manager.state = {"status": "ready", "engine": "llamacpp", "model_id": "already-loaded"}
        model = {"id": "test", "name": "Qwen4-35B-A3B-UD-Q3_K_XL", "path": "split-00001-of-00002.gguf"}
        with patch.object(engines, "find_strata", return_value="strata"), patch.object(
            strata, "plan", side_effect=ValueError("this is not a model size Strata knows"),
        ), patch.object(manager, "_stop_locked", new_callable=AsyncMock) as stop:
            with self.assertRaisesRegex(strata.UnsupportedModel, "seleziona llama.cpp"):
                await manager.load("strata", model, {})
            stop.assert_not_awaited()
            self.assertEqual(manager.state["model_id"], "already-loaded")

    def test_strata_load_without_required_engine_needs_explicit_install(self):
        with patch.object(strata, "plan", return_value={"download": {"engine_usable": False}}):
            with self.assertRaisesRegex(ValueError, "motore Strata richiesto"):
                strata.validate("strata", ["launch"], None)

    def test_strata_uses_local_qwen4_gguf_reader_when_the_plan_misreports_it(self):
        cases = ((True, [], 0), (False, [], 0.9),
                 (True, [{"kind": "mtp", "label": "the draft layer", "gb": 2.0}], 2.0))
        for present, other_parts, expected_gb in cases:
            with self.subTest(present=present, other_parts=other_parts):
                reader_part = {"kind": "mmproj", "label": "the picture reader", "gb": 0.9}
                plan = {"settings": {"family": "qwen4-35b-a3b", "model": "UD-IQ3_XXS", "data_dir": "D:/models"},
                        "download": {"engine_usable": True, "gb": 0.9 + sum(p["gb"] for p in other_parts),
                                     "parts": [reader_part, *other_parts]}}
                with patch.object(strata, "_bundle"), patch.object(strata, "argv", return_value=["strata"]), \
                        patch.object(strata, "run_json", return_value={"plan": plan}), \
                        patch.object(strata, "bridge", return_value={"present": present}) as bridge:
                    if expected_gb:
                        with self.assertRaisesRegex(ValueError, "altri file"):
                            strata.validate("strata", ["launch"], None, installed_only=True)
                    else:
                        strata.validate("strata", ["launch"], None, installed_only=True)
                    self.assertEqual(plan["download"]["gb"], expected_gb)
                    self.assertEqual(plan["download"]["parts"], other_parts if present else [reader_part])
                    bridge.assert_called_once_with("qwen4-gguf-reader", "UD-IQ3_XXS", "D:/models", "", binary="strata")


class EngineUpdateTests(unittest.IsolatedAsyncioTestCase):
    def test_llama_build_is_independent_of_the_release_number(self):
        result = subprocess.CompletedProcess([], 0, "version: 1.1.1-dev (build 13019, commit 2b6867fad)", "")
        with patch.object(engine_updates.subprocess, "run", return_value=result):
            self.assertEqual(engine_updates._llama_version("llama-server"), 13019)

    async def test_start_requires_the_version_that_was_offered(self):
        updates = engine_updates.Updates()
        updates.offers = {"llamacpp": {"component": "llamacpp", "version": "b13024"}}
        with self.assertRaisesRegex(ValueError, "versione offerta è cambiata"):
            await updates.start("llamacpp", "b13025")
        self.assertIsNone(updates.task)

    async def test_explicit_download_starts_only_the_selected_package(self):
        updates = engine_updates.Updates()
        offer = {"component": "llamacpp", "title": "llama.cpp", "version": "b13024"}
        updates.offers = {"llamacpp": offer, "strata:engine": {"version": "0.1.73"}}
        with patch.object(engine_updates, "_install_llama") as llama, patch.object(
            engine_updates, "_install_strata",
        ) as strata_install:
            self.assertEqual((await updates.start("llamacpp", "b13024"))["status"], "queued")
            await updates.task
            self.assertEqual(llama.call_args.args[0], offer)
            strata_install.assert_not_called()
        self.assertEqual(updates.jobs["llamacpp"]["status"], "done")

    async def test_batch_exposes_progress_and_keeps_unselected_updates_available(self):
        updates = engine_updates.Updates()
        updates.checked = float("inf")
        selected = (
            {"component": "llamacpp", "title": "llama.cpp", "version": "b13024", "bytes": 100},
            {"component": "strata:control", "title": "Control", "version": "0.1.75.2", "bytes": 150},
        )
        other = {"component": "strata:engine", "title": "Strata Engine", "version": "0.1.73"}
        updates.offers = {offer["component"]: offer for offer in (*selected, other)}
        finished = threading.Event()
        progress_seen = asyncio.Event()
        loop = asyncio.get_running_loop()
        def fake_llama(offer, progress):
            progress({"event": "progress", "phase": "download", "done": 45, "total": 100})
            loop.call_soon_threadsafe(progress_seen.set)
            finished.wait(5)
        with patch.object(engine_updates, "_install_llama", side_effect=fake_llama), patch.object(
            engine_updates, "_install_strata",
        ) as install:
            await updates.start_batch(list(selected))
            task = updates.task
            try:
                await asyncio.wait_for(progress_seen.wait(), 5)
                state = await updates.status()
                self.assertEqual(state["jobs"]["llamacpp"]["done"], 45)
                self.assertEqual(state["jobs"]["strata:control"]["status"], "queued")
                self.assertNotIn("strata:engine", state["jobs"])
            finally:
                finished.set()
                await task
            self.assertEqual(install.call_args.args[0], selected[1])
