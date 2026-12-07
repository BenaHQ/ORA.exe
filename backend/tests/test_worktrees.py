import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen import config, db, git_panel, tools, worktrees

ENV = {"GIT_CONFIG_NOSYSTEM": "1"}


@unittest.skipUnless(shutil.which("git"), "git non installato")
class Worktrees(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", self.data / "test.db"))
        self.enterContext(patch.object(config, "SETTINGS_PATH", self.data / "settings.json"))
        self.enterContext(patch.object(tools, "WORKTREES_DIR", self.data / "worktrees"))
        self.enterContext(patch.dict("os.environ", {**ENV, "GIT_CONFIG_GLOBAL": str(self.data / "nessuna")}))
        db.init()
        self.addCleanup(self.close_db)
        self.repo = self.data / "progetto"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        (self.repo / "app.py").write_text("print('uno')\n", encoding="utf-8")
        self.git("add", ".")
        self.git("-c", "user.name=T", "-c", "user.email=t@t", "commit", "-qm", "base")
        self.project = {"id": "p1", "folder": str(self.repo)}
        db.execute("INSERT INTO projects(id,name,folder,created,updated) VALUES ('p1','P',?,0,0)", (str(self.repo),))
        db.execute("INSERT INTO chats(id,project_id,title,meta,created,updated) VALUES ('chat123456','p1','Nuova funzione','{}',0,0)")

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.repo), *args], check=True, capture_output=True, text=True).stdout

    def test_create_commit_merge_and_remove(self):
        state = worktrees.create("chat123456", self.project, "Nuova funzione")
        tree = state["worktree"]
        self.assertEqual(tree["branch"], "lumen/nuova-funzione-chat12")
        root = Path(tree["root"])
        self.assertEqual(tools.workspace_root("chat123456", self.project), root)
        self.assertEqual(tools.workspace_root("altra", self.project), Path(self.repo))

        (root / "app.py").write_text("print('due')\n", encoding="utf-8")
        with self.assertRaises(git_panel.GitError):
            worktrees.merge("chat123456", self.project)  # modifiche non registrate
        git_panel.commit(root, "Cambia saluto")
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "print('uno')\n")
        self.assertEqual(worktrees.info("chat123456", self.project)["worktree"]["ahead"], 1)

        merged = worktrees.merge("chat123456", self.project)
        self.assertEqual(merged["merged"], {"commits": 1, "into": "main"})
        self.assertEqual(merged["worktree"]["ahead"], 0)
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "print('due')\n")
        with self.assertRaises(git_panel.GitError):
            worktrees.merge("chat123456", self.project)  # niente di nuovo

        (root / "tmp.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(git_panel.GitError):
            worktrees.remove("chat123456", self.project)
        state = worktrees.remove("chat123456", self.project, force=True, delete_branch=True)
        self.assertIsNone(state["worktree"])
        self.assertFalse(root.exists())
        self.assertNotIn("lumen/", self.git("branch"))
        self.assertEqual(tools.workspace_root("chat123456", self.project), Path(self.repo))

    def test_merge_conflict_leaves_project_untouched(self):
        root = Path(worktrees.create("chat123456", self.project)["worktree"]["root"])
        (root / "app.py").write_text("print('ramo')\n", encoding="utf-8")
        git_panel.commit(root, "ramo")
        (self.repo / "app.py").write_text("print('progetto')\n", encoding="utf-8")
        git_panel.commit(self.repo, "progetto")
        with self.assertRaises(git_panel.GitError):
            worktrees.merge("chat123456", self.project)
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "print('progetto')\n")
        self.assertEqual(self.git("status", "--porcelain").strip(), "")

    def test_not_available_without_repo_or_project(self):
        self.assertFalse(worktrees.info("chat123456", None)["available"])
        plain = self.data / "senza-git"
        plain.mkdir()
        project = {"id": "p2", "folder": str(plain)}
        self.assertFalse(worktrees.info("chat123456", project)["available"])
        with self.assertRaises(git_panel.GitError):
            worktrees.create("chat123456", project)

    def test_deleted_chat_keeps_branch(self):
        tree = worktrees.create("chat123456", self.project)["worktree"]
        worktrees.cleanup_deleted_chat("chat123456", self.project)
        self.assertIsNone(tools.chat_worktree("chat123456"))
        self.assertFalse(Path(tree["path"]).exists())
        self.assertIn(tree["branch"], self.git("branch"))


if __name__ == "__main__":
    unittest.main()
