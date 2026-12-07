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
