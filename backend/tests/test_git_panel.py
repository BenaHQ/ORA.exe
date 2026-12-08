import json
import shutil
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from lumen import config, git_panel


@unittest.skipUnless(shutil.which("git"), "git non installato")
class GitPanel(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / "lavoro"
        self.root.mkdir()

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-C", str(cwd or self.root), *args], check=True, capture_output=True)

    def test_init_status_diff_and_commit_with_fallback_identity(self):
        self.assertFalse(git_panel.status(self.root)["repo"])
        state = git_panel.init(self.root)
        self.assertTrue(state["repo"])
        self.assertEqual(state["branch"], "main")
        (self.root / "note.md").write_text("prima riga\nseconda riga\n", encoding="utf-8")
        (self.root / "dati").mkdir()
        (self.root / "dati" / "img.bin").write_bytes(b"\0\1\2")
        state = git_panel.status(self.root)
        self.assertEqual({f["path"]: f["status"] for f in state["files"]},
                         {"note.md": "untracked", "dati/img.bin": "untracked"})
        new = git_panel.diff(self.root, "note.md")
        self.assertIn("+prima riga", new["diff"])
        self.assertTrue(git_panel.diff(self.root, "dati/img.bin")["binary"])

        with patch.dict("os.environ", {"GIT_CONFIG_GLOBAL": str(self.base / "nessuna"), "GIT_CONFIG_NOSYSTEM": "1"}):
            state = git_panel.commit(self.root, "Prima versione")
        self.assertEqual(state["files"], [])
        self.assertEqual(state["commits"][0]["subject"], "Prima versione")
        self.assertEqual(state["commits"][0]["author"], git_panel.FALLBACK_NAME)

        (self.root / "note.md").write_text("prima riga\nriga cambiata\n", encoding="utf-8")
        changed = git_panel.diff(self.root, "note.md")
        self.assertIn("-seconda riga", changed["diff"])
        self.assertIn("+riga cambiata", changed["diff"])
        self.assertNotIn("diff --git", changed["diff"])
        review = git_panel.review_diff(self.root)
        self.assertEqual(review["files"], 1)
        self.assertIn("--- note.md (modified)", review["diff"])
        self.assertIn("+riga cambiata", review["diff"])
        with self.assertRaises(git_panel.GitError):
            git_panel.commit(self.root, "   ")
        with self.assertRaises(git_panel.GitError):
            git_panel.diff(self.root, "../fuori.txt")
        with self.assertRaises(git_panel.GitError):
            git_panel.init(self.root)

    def test_discard_restores_tracked_and_recycles_new_files(self):
        git_panel.init(self.root)
        (self.root / "a.txt").write_text("uno\n", encoding="utf-8")
        with patch.dict("os.environ", {"GIT_CONFIG_GLOBAL": str(self.base / "nessuna"), "GIT_CONFIG_NOSYSTEM": "1"}):
            git_panel.commit(self.root, "base")
        (self.root / "a.txt").write_text("due\n", encoding="utf-8")
        (self.root / "nuovo.txt").write_text("x", encoding="utf-8")
        (self.root / "indice.txt").write_text("y", encoding="utf-8")
        self.git("add", "a.txt", "indice.txt")
        recycled = []
        with patch.object(git_panel, "_recycle", side_effect=lambda p: (recycled.append(p.name), p.unlink())):
            git_panel.discard(self.root, "a.txt")
            git_panel.discard(self.root, "nuovo.txt")
            state = git_panel.discard(self.root, "indice.txt")
        self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "uno\n")
        self.assertEqual(sorted(recycled), ["indice.txt", "nuovo.txt"])
        self.assertEqual(state["files"], [])
        with self.assertRaises(git_panel.GitError):
            git_panel.discard(self.root, "../fuori.txt")
        with self.assertRaises(git_panel.GitError):
            git_panel.discard(self.root, ".")

    def test_push_pull_and_pull_request_link(self):
        env = {"GIT_CONFIG_GLOBAL": str(self.base / "nessuna"), "GIT_CONFIG_NOSYSTEM": "1"}
        remote = self.base / "remoto.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        with patch.dict("os.environ", env):
            git_panel.init(self.root)
            (self.root / "a.txt").write_text("uno\n", encoding="utf-8")
            git_panel.commit(self.root, "base")
            with self.assertRaises(git_panel.GitError):
                git_panel.push(self.root)  # nessun remoto
            self.git("remote", "add", "origin", str(remote))
            state = git_panel.push(self.root)
            self.assertEqual(state["upstream"], "origin/main")
            self.assertEqual((state["ahead"], state["behind"]), (0, 0))

            other = self.base / "altro"
            subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
            (other / "a.txt").write_text("due\n", encoding="utf-8")
            git_panel.commit(other, "dal clone")
            git_panel.push(other)
            self.assertEqual(git_panel.fetch(self.root)["behind"], 1)
            git_panel.pull(self.root)
            self.assertEqual((self.root / "a.txt").read_text(encoding="utf-8"), "due\n")

            self.git("checkout", "-q", "-b", "funzione")
            with self.assertRaises(git_panel.GitError):
                git_panel.pull_request_url(self.root)  # ramo non ancora inviato
            git_panel.push(self.root)
            with self.assertRaises(git_panel.GitError):
                git_panel.pull_request_url(self.root)  # remoto locale, non GitHub
            self.git("remote", "set-url", "origin", "https://token@github.com/utente/progetto.git")
            self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
            pr = git_panel.pull_request_url(self.root)
            self.assertEqual(pr["url"], "https://github.com/utente/progetto/compare/main...funzione?expand=1")
            self.assertEqual(git_panel.remotes(self.root)[0]["url"], "https://github.com/utente/progetto.git")

            self.assertEqual((pr["title"], pr["body"], pr["commits"]), ("Funzione", "", 0))
            (self.root / "b.txt").write_text("b\n", encoding="utf-8")
            git_panel.commit(self.root, "Aggiunge b")
            self.git("update-ref", "refs/remotes/origin/funzione", "HEAD")  # come dopo un push, senza rete
            pr = git_panel.pull_request_url(self.root)
            self.assertEqual((pr["title"], pr["body"]), ("Aggiunge b", "- Aggiunge b"))

            with patch.object(git_panel, "_gh_command", return_value=None), patch.dict("os.environ", {"GH_TOKEN": "", "GITHUB_TOKEN": ""}):
                res = git_panel.create_pull_request(self.root, "Titolo & co", "Corpo")
            self.assertFalse(res["created"])
            self.assertIn("title=Titolo+%26+co&body=Corpo", res["url"])

            fake = self.base / "gh.py"
            fake.write_text("import sys\nassert '--draft' in sys.argv and sys.argv[sys.argv.index('--title') + 1] == 'T'\n"
                            "print('https://github.com/utente/progetto/pull/7')\n", encoding="utf-8")
            with patch.object(git_panel, "_gh_command", return_value=[sys.executable, str(fake)]):
                self.assertEqual(git_panel.create_pull_request(self.root, "T", "", draft=True),
                                 {"created": True, "url": "https://github.com/utente/progetto/pull/7", "via": "gh"})

            sent = []

            def api(request):
                sent.append((str(request.url), request.headers["authorization"], json.loads(request.content)))
                return httpx.Response(201, json={"html_url": "https://github.com/utente/progetto/pull/8"})

            with patch.object(git_panel, "_gh_command", return_value=None), patch.dict("os.environ", {"GH_TOKEN": "segreto"}),                     patch.object(git_panel, "_HTTP_TRANSPORT", httpx.MockTransport(api)):
                res = git_panel.create_pull_request(self.root, "", "Note")
            self.assertEqual(res["url"], "https://github.com/utente/progetto/pull/8")
            self.assertEqual(sent[0][0], "https://api.github.com/repos/utente/progetto/pulls")
            self.assertEqual(sent[0][1], "Bearer segreto")
            self.assertEqual(sent[0][2], {"title": "Aggiunge b", "body": "Note", "head": "funzione", "base": "main", "draft": False})

    def test_remote_web_urls(self):
        self.assertEqual(git_panel._remote_web("git@github.com:a/b.git"), ("github", "https://github.com/a/b"))
        self.assertEqual(git_panel._remote_web("https://gitlab.com/g/s/p"), ("gitlab", "https://gitlab.com/g/s/p"))
        self.assertIsNone(git_panel._remote_web("C:/repo.git"))

    def test_subfolder_of_repository_shows_only_its_files(self):
        self.git("init", "-b", "main", cwd=self.base)
        (self.base / "esterno.txt").write_text("x", encoding="utf-8")
        (self.root / "interno.txt").write_text("y", encoding="utf-8")
        state = git_panel.status(self.root)
        self.assertEqual(state["prefix"], "lavoro/")
        self.assertEqual([f["path"] for f in state["files"]], ["interno.txt"])

    def test_chat_folders_inside_lumen_data_ignore_parent_repository(self):
        self.git("init", "-b", "main", cwd=self.base)
        with patch.object(git_panel, "DATA_DIR", self.base.resolve()):
            self.assertFalse(git_panel.status(self.root)["repo"])
            self.assertTrue(git_panel.init(self.root)["repo"])
            self.assertEqual(git_panel.status(self.root)["toplevel"].replace("\\", "/").lower(),
                             str(self.root.resolve()).replace("\\", "/").lower())

    def test_missing_git_is_reported(self):
        with patch.object(git_panel.shutil, "which", return_value=None):
            self.assertEqual(git_panel.status(self.root), {"available": False, "repo": False})
            with self.assertRaises(git_panel.GitError):
                git_panel.init(self.root)


if __name__ == "__main__":
    unittest.main()


class PublishReview(unittest.TestCase):
    def test_inline_where_line_in_pr_diff(self):
        info = {"kind": "github", "web": "https://github.com/utente/progetto", "branch": "funzione", "base": "main"}
        sent = []

        def api(request):
            path = request.url.path
            if path.endswith("/pulls") and request.method == "GET":
                self.assertEqual(request.url.params["head"], "utente:funzione")
                return httpx.Response(200, json=[{"number": 9, "html_url": "https://github.com/utente/progetto/pull/9"}])
            if path.endswith("/pulls/9/files"):
                return httpx.Response(200, json=[{"filename": "a.py", "patch": "@@ -1,2 +1,3 @@\n x = 1\n-y = 2\n+y = 3\n+z = 4"}])
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"html_url": "https://github.com/utente/progetto/pull/9#review"})

        findings = [{"path": "a.py", "line": 3, "severity": "alta", "text": "z non usata"},
                    {"path": "a.py", "line": 40, "severity": "bassa", "text": "fuori dal diff"}]
        with patch.object(git_panel, "pull_request_url", return_value=info), patch.object(git_panel, "_gh_command", return_value=None), \
                patch.dict("os.environ", {"GH_TOKEN": "t"}), patch.object(git_panel, "_HTTP_TRANSPORT", httpx.MockTransport(api)):
            res = git_panel.publish_review(Path("."), "Riassunto", findings)
        self.assertEqual((res["number"], res["inline"], res["general"]), (9, 1, 1))
        self.assertEqual(sent[0]["event"], "COMMENT")
        self.assertEqual(sent[0]["comments"], [{"path": "a.py", "line": 3, "side": "RIGHT", "body": "**alta** · z non usata"}])
        self.assertIn("`a.py:40`", sent[0]["body"])
        self.assertIn("Riassunto", sent[0]["body"])

    def test_needs_open_pr_and_credentials(self):
        info = {"kind": "github", "web": "https://github.com/u/p", "branch": "f", "base": "main"}
        with patch.object(git_panel, "pull_request_url", return_value=info), patch.object(git_panel, "_gh_command", return_value=None):
            with patch.dict("os.environ", {"GH_TOKEN": "", "GITHUB_TOKEN": ""}), self.assertRaisesRegex(git_panel.GitError, "GH_TOKEN"):
                git_panel.publish_review(Path("."), "", [])
            with patch.dict("os.environ", {"GH_TOKEN": "t"}), patch.object(
                    git_panel, "_HTTP_TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, json=[]))), \
                    self.assertRaisesRegex(git_panel.GitError, "creala prima"):
                git_panel.publish_review(Path("."), "", [])
