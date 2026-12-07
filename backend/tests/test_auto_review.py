import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx

from lumen import auto_review, git_panel


class Parse(unittest.TestCase):
    def test_normalizes_findings(self):
        out = auto_review.parse('```json\n{"summary": "Ok", "findings": ['
                                '{"path": "b/src/a.py", "line": "12", "severity": "BASSA", "text": "nome poco chiaro"},'
                                '{"path": "x.py", "line": null, "severity": "critica", "text": "divisione per zero"},'
                                '{"path": "y.py", "text": ""}, 5]}\n```')
        self.assertEqual(out["summary"], "Ok")
        self.assertEqual(out["findings"], [
            {"path": "x.py", "line": 1, "severity": "media", "text": "divisione per zero"},
            {"path": "src/a.py", "line": 12, "severity": "bassa", "text": "nome poco chiaro"}])

    def test_rejects_garbage(self):
        with self.assertRaises(ValueError):
            auto_review.parse("nessun problema")


class Run(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(auto_review, "REVIEWS_DIR", base / "reviews"))
        self.root = base / "repo"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(base / "nessuna"), "GIT_CONFIG_NOSYSTEM": "1"}))
        git_panel.init(self.root)
        (self.root / "a.py").write_text("x = 1\n", "utf-8")
        git_panel.commit(self.root, "base")
        (self.root / "a.py").write_text("x = 1 / 0\n", "utf-8")
        self.calls = []

        def handler(request):
            self.calls.append(json.loads(request.content))
            answer = {"summary": "Un errore", "findings": [{"path": "a.py", "line": 1, "severity": "alta", "text": "Divisione per zero"}]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

        real = httpx.AsyncClient
        self.enterContext(patch.object(auto_review.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)))
        self.enterContext(patch.object(auto_review.manager, "base_url", return_value="http://modello/v1"))

        @asynccontextmanager
        async def ready():
            yield {"served_id": "m", "model_name": "Prova"}
        self.enterContext(patch.object(auto_review.manager, "borrow_ready", ready))

    def test_review_saved_and_skipped_when_diff_unchanged(self):
        res = asyncio.run(auto_review.run("c1", self.root))
        self.assertEqual(res["status"], "done")
        self.assertEqual(res["findings"][0]["text"], "Divisione per zero")
        self.assertIn("x = 1 / 0", self.calls[0]["messages"][1]["content"])
        asyncio.run(auto_review.run("c1", self.root, force=False))
        self.assertEqual(len(self.calls), 1)  # stesso diff: niente seconda chiamata
        (self.root / "a.py").write_text("x = 2 / 0\n", "utf-8")
        asyncio.run(auto_review.run("c1", self.root, force=False))
        self.assertEqual(len(self.calls), 2)

    def test_settings_and_errors(self):
        self.assertFalse(auto_review.get("c2")["auto"])
        self.assertTrue(auto_review.set_auto("c2", True)["auto"])
        subprocess.run(["git", "-C", str(self.root), "checkout", "-q", "--", "a.py"], check=True)
        res = asyncio.run(auto_review.run("c2", self.root))
        self.assertEqual(res["status"], "error")
        self.assertIn("modifiche", res["error"])
        self.assertTrue(auto_review.get("c2")["auto"])  # le impostazioni restano

    def test_schedule_only_when_enabled_and_model_ready(self):
        async def go():
            with patch.dict(auto_review.manager.state, {"status": "ready"}):
                self.assertFalse(auto_review.schedule("c3", self.root))
                auto_review.set_auto("c3", True)
                self.assertTrue(auto_review.schedule("c3", self.root))
                self.assertFalse(auto_review.schedule("c3", self.root))  # già in corso
                await auto_review._TASKS["c3"]
            return auto_review.get("c3")
        res = asyncio.run(go())
        self.assertEqual((res["status"], res["running"]), ("done", False))


class BranchDiff(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = base / "repo"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(base / "nessuna"), "GIT_CONFIG_NOSYSTEM": "1"}))
        git_panel.init(self.root)
        (self.root / "a.py").write_text("a = 1\n", "utf-8")
        git_panel.commit(self.root, "base")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

    def test_whole_branch_against_main(self):
        with self.assertRaises(git_panel.GitError):
            git_panel.branch_review_diff(self.root)  # su main non c'è un ramo di partenza diverso
        self.git("checkout", "-q", "-b", "funzione")
        with self.assertRaises(git_panel.GitError):
            git_panel.branch_review_diff(self.root)  # nessuna differenza
        (self.root / "b.py").write_text("b = 2\n", "utf-8")
        git_panel.commit(self.root, "Aggiunge b")
        (self.root / "a.py").write_text("a = 3\n", "utf-8")
        git_panel.commit(self.root, "Cambia a")
        (self.root / "c.py").write_text("c = 4\n", "utf-8")  # non ancora registrato ma tracciato dopo add
        self.git("add", "c.py")
        res = git_panel.branch_review_diff(self.root)
        self.assertEqual((res["base"], res["branch"], res["files"]), ("main", "funzione", 3))
        self.assertEqual(res["commits"], ["Cambia a", "Aggiunge b"])
        for text in ("+b = 2", "+a = 3", "+c = 4"):
            self.assertIn(text, res["diff"])
        self.assertIn("rispetto a main", auto_review._request(res))
