import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
