import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from lumen import auto_review, git_panel, github_review


class GitHubReview(unittest.IsolatedAsyncioTestCase):
    root = Path(".")
    url = "https://github.com/esempio/progetto/pull/42"
    endpoint = "/repos/esempio/progetto/pulls/42"

    def setUp(self):
        self.head = "a" * 40
        self.base = "b" * 40
        self.failure = None
        self.publications = []
        self.enterContext(patch.object(auto_review, "REVIEWS_DIR", Path(self.enterContext(tempfile.TemporaryDirectory()))))
        self.enterContext(patch.object(git_panel, "_repo", return_value=(self.root, "")))
        self.enterContext(patch.object(git_panel, "remotes", return_value=[{"web": "https://github.com/esempio/progetto"}]))
        self.enterContext(patch.object(git_panel, "_github_token", return_value="token-di-prova"))
        self.enterContext(patch.object(git_panel, "_HTTP_TRANSPORT", httpx.MockTransport(self.response)))
        self.model = self.enterContext(patch.object(auto_review, "model_review", AsyncMock(side_effect=self.model_result)))

    def response(self, request):
        self.assertEqual(request.url.host, "api.github.com")
        self.assertEqual(request.headers["authorization"], "Bearer token-di-prova")
        if request.url.path == self.endpoint:
            return httpx.Response(200, json={"head": {"sha": self.head}, "base": {"sha": self.base},
                                            "changed_files": 2, "state": "open", "title": "Gestisce i valori nulli"})
        if request.url.path == f"{self.endpoint}/files":
            self.assertEqual(request.url.params["page"], "1")
            return httpx.Response(200, json=[
                {"filename": "b/codice.py", "additions": 2, "deletions": 1,
                 "patch": "@@ -4,2 +4,3 @@\n contesto\n-vecchio\n+nuovo\n+controllo"},
                {"filename": "logo.png", "additions": 0},
            ])
        self.assertEqual(request.url.path, f"{self.endpoint}/reviews")
        self.assertEqual(request.method, "POST")
        self.publications.append(json.loads(request.content))
        if self.failure:
            raise self.failure
        return httpx.Response(200, json={"id": 115})

    def model_result(self, prompt, *, normalize_paths):
        self.assertIn("--- File \"b/codice.py\"\n@@", prompt)
        self.assertNotIn("logo.png", prompt)
        issues = {"summary": "Controllo dei valori ai limiti.", "findings": [
            {"path": "b/codice.py", "line": 5, "severity": "alta", "text": "Il caso nullo solleva un errore."},
            {"path": "b/codice.py", "line": 6, "severity": "media", "text": "Un secondo problema."},
            {"path": "b/codice.py", "line": 4, "severity": "media", "text": "Riga di contesto."},
            {"path": "b/codice.py", "line": -5, "severity": "bassa", "text": "Posizione non valida."},
        ]}
        return {**auto_review.parse(json.dumps(issues), normalize_paths=normalize_paths), "model": "Modello di prova"}

    async def test_publish_selected_finding_on_reviewed_commit(self):
        draft = await github_review.review("chat", self.root, self.url)
        self.assertEqual((draft["status"], draft["reviewed"], draft["files"]), ("ready", 1, 2))
        self.assertEqual(draft["findings"][0]["path"], "b/codice.py")
        self.assertEqual([finding["publishable"] for finding in draft["findings"]], [True, True, False, False])
        self.assertEqual(self.publications, [])
        self.assertEqual(github_review.get("chat"), draft)
        with self.assertRaises(git_panel.GitError):
            await github_review.publish("chat", self.root, draft["id"], [2])
        published = await github_review.publish("chat", self.root, draft["id"], [0])
        self.assertEqual(published["review_url"], f"{self.url}#pullrequestreview-115")
        self.assertEqual(len(self.publications), 1)
        review = self.publications[0]
        self.assertEqual((review["commit_id"], review["event"]), (self.head, "COMMENT"))
        self.assertEqual(review["comments"], [{"path": "b/codice.py", "line": 5, "side": "RIGHT",
                                              "body": "Il caso nullo solleva un errore."}])
        with self.assertRaises(git_panel.GitError):
            await github_review.publish("chat", self.root, draft["id"], [1])
        self.assertEqual(len(self.publications), 1)

    async def test_updated_base_is_rejected_before_publication(self):
        draft = await github_review.review("chat", self.root, self.url)
        self.base = "c" * 40
        with self.assertRaisesRegex(git_panel.GitError, "cambiata"):
            await github_review.publish("chat", self.root, draft["id"], [0])
        self.assertEqual(self.publications, [])

    async def test_uncertain_publication_is_not_retried(self):
        draft = await github_review.review("chat", self.root, self.url)
        self.failure = httpx.ReadTimeout("timeout")
        published = await github_review.publish("chat", self.root, draft["id"], [0])
        self.assertEqual(published["status"], "uncertain")
        with self.assertRaises(git_panel.GitError):
            await github_review.publish("chat", self.root, draft["id"], [0])
        self.assertEqual(len(self.publications), 1)

    async def test_repository_must_be_a_remote_of_the_workspace(self):
        draft = await github_review.review("chat", self.root, "https://github.com/altro/repo/pull/42")
        self.assertEqual(draft["status"], "error")
        self.assertIn("remoto", draft["error"])
        self.model.assert_not_awaited()

    def test_patch_truncation_cannot_produce_anchors(self):
        self.assertIsNone(github_review._patch_lines("@@ -4,2 +4,3 @@\n contesto\n-vecchio\n+nuovo"))
        self.assertEqual(github_review._patch_lines("@@ -0,0 +1 @@\n+inizio\n\\ No newline at end of file"), ({1}, 0))

    def test_cli_passes_review_body_via_stdin(self):
        body = {"event": "COMMENT", "comments": [{"path": "b/codice.py", "line": 5, "body": "Testo della revisione"}]}
        result = subprocess.CompletedProcess(["gh"], 0, stdout=b'{"id": 115}', stderr=b"")
        with (patch.object(git_panel, "_github_token", return_value=None),
              patch.object(git_panel, "_gh_command", return_value=["gh"]),
              patch.object(github_review.subprocess, "run", return_value=result) as invoke):
            self.assertEqual(github_review._request(self.root, self.endpoint.lstrip("/") + "/reviews", body), {"id": 115})
        args = invoke.call_args.args[0]
        self.assertEqual(args[:5], ["gh", "api", "--hostname", "github.com", self.endpoint.lstrip("/") + "/reviews"])
        self.assertEqual(args[-4:], ["--method", "POST", "--input", "-"])
        self.assertEqual(json.loads(invoke.call_args.kwargs["input"]), body)
