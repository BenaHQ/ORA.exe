import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen import chat_titles, db


class ChatTitles(unittest.TestCase):
    def test_clean_keeps_only_the_title(self):
        self.assertEqual(chat_titles.clean('<think>uhm</think>\n**Titolo:** "Stato della batteria".'), "Stato della batteria")
        self.assertEqual(chat_titles.clean("# Ricetta carbonara\nAltro"), "Ricetta carbonara")
        self.assertEqual(chat_titles.clean("<think>non finito"), "")
        self.assertLessEqual(len(chat_titles.clean("parola " * 40)), chat_titles.MAX_TITLE)

    def test_apply_respects_a_manual_rename(self):
        previous = getattr(db._local, "conn", None)
        db._local.conn = None
        with tempfile.TemporaryDirectory() as tmp, patch.object(db, "DB_PATH", Path(tmp) / "t.db"):
            db.init()
            db.execute("INSERT INTO chats (id, title) VALUES ('a', 'come faccio la carbonara')")
            db.execute("INSERT INTO chats (id, title) VALUES ('b', 'Rinominata da me')")
            self.assertTrue(chat_titles.apply("a", "come faccio la carbonara", "Carbonara senza panna"))
            self.assertFalse(chat_titles.apply("b", "come faccio la carbonara", "Carbonara senza panna"))
            self.assertEqual(db.row("SELECT title FROM chats WHERE id='a'")["title"], "Carbonara senza panna")
            self.assertEqual(db.row("SELECT title FROM chats WHERE id='b'")["title"], "Rinominata da me")
            db.conn().close()
            db._local.conn = previous

    def test_automatic_helper_picks_the_smallest_chat_model(self):
        models = [{"id": "big", "path": "big.gguf", "size": 9 << 30, "meta": {"architecture": "qwen"}},
                  {"id": "small", "path": "small.gguf", "size": 2 << 30, "meta": {"architecture": "qwen"}},
                  {"id": "emb", "path": "emb.gguf", "size": 1 << 20, "kind": "embedding", "meta": {"architecture": "x"}}]
        with patch("lumen.models_hub.scan_local", return_value=models):
            self.assertEqual(chat_titles.helper_model(""), Path("small.gguf"))
            self.assertEqual(chat_titles.helper_model("big"), Path("big.gguf"))
            self.assertIsNone(chat_titles.helper_model("assente"))


if __name__ == "__main__":
    unittest.main()
