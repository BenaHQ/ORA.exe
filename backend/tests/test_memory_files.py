import asyncio
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from lumen import db, memory_files, memory_guide, memory_jobs, memory_private, skills


class MemoryFiles(unittest.TestCase):
    def setUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = data / "memory"
        self.enterContext(patch.object(db, "DB_PATH", data / "test.db"))
        self.enterContext(patch.object(memory_files, "ROOT", self.root))
        memory_files._meta_cache.clear()
        db.init()
        self.addCleanup(self.close_db)

    @staticmethod
    def close_db():
        db.conn().close()
        del db._local.conn

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_frontmatter_round_trip_and_files_without_it(self):
        meta, body = memory_files.parse('---\nname: "profile"\ndescription: "Chi è — studente"\n---\n\n- Riga\n')
        self.assertEqual(meta, {"name": "profile", "description": "Chi è — studente"})
        self.assertEqual(body, "- Riga\n")
        self.assertEqual(memory_files.parse(memory_files.render(meta, body)), (meta, "- Riga\n"))
        self.write("topics/libero.md", "# Solo testo\n")
        item = memory_files.read("topics/libero.md")
        self.assertEqual((item["name"], item["description"], item["body"]), ("libero", "", "# Solo testo\n"))

    def test_paths_stay_inside_the_memory_folder(self):
        for bad in ("../fuori.md", "topics/../../x.md", ".history/a.md", "topics/nota.txt", "C:/x.md", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                memory_files.safe_path(bad)
        self.assertEqual(memory_files.safe_path("topics\\hardware.md")[0], "topics/hardware.md")
        self.assertEqual(memory_files.safe_path("projects/BTC Expert", folder=True)[0], "projects/BTC Expert")

    def test_changes_are_exact_and_keep_history(self):
        memory_files.apply({"op": "create", "path": "areas/palestra.md", "description": "Allenamenti",
                            "text": "- Squat 3x5\n- Panca 3x5"})
        with self.assertRaises(ValueError):
            memory_files.apply({"op": "create", "path": "areas/palestra.md", "text": "doppione"})
        memory_files.apply({"op": "append", "path": "areas/palestra.md", "text": "- Stacco 1x5", "after": "- Squat 3x5"})
        self.assertEqual(memory_files.read("areas/palestra.md")["body"], "- Squat 3x5\n- Stacco 1x5\n- Panca 3x5\n")
        memory_files.apply({"op": "append", "path": "areas/palestra.md", "text": "- Corsa 5 km"})
        self.assertTrue(memory_files.read("areas/palestra.md")["body"].endswith("- Panca 3x5\n- Corsa 5 km\n"))
        self.assertIn("compare 2 volte", memory_files.preview({"op": "replace", "path": "areas/palestra.md", "old": "3x5", "new": "4x5"})["error"])
        self.assertIn("non si trova", memory_files.preview({"op": "replace", "path": "areas/palestra.md", "old": "Curl", "new": "x"})["error"])
        memory_files.apply({"op": "replace", "path": "areas/palestra.md", "old": "- Stacco 1x5\n", "new": ""})
        self.assertNotIn("Stacco", memory_files.read("areas/palestra.md")["body"])
        memory_files.apply({"op": "describe", "path": "areas/palestra.md", "description": "Schede di allenamento"})
        self.assertEqual(memory_files.read("areas/palestra.md")["description"], "Schede di allenamento")
        versions = memory_files.history("areas/palestra.md")
        self.assertEqual(len(versions), 4)
        memory_files.restore("areas/palestra.md", versions[-1]["id"])
        self.assertEqual(memory_files.read("areas/palestra.md")["body"], "- Squat 3x5\n- Panca 3x5\n")
        memory_files.apply({"op": "delete", "path": "areas/palestra.md"})
        self.assertFalse((self.root / "areas").exists())
        self.assertEqual(len(memory_files.history("areas/palestra.md")), 6)

    def test_index_shows_current_project_files_and_other_projects_as_folders(self):
        self.write("profile.md", '---\nname: "profile"\ndescription: "Chi è"\n---\n- Studente\n')
        self.write("topics/hardware.md", '---\nname: "hardware"\ndescription: "PC"\n---\n- RTX\n')
        self.write("projects/Alfa/index.md", '---\nname: "Alfa"\ndescription: "Gioco in Godot"\n---\n')
        self.write("projects/Alfa/decisioni.md", '---\nname: "decisioni"\ndescription: "Scelte"\n---\n- Steam\n')
        self.write("projects/Beta/index.md", '---\nname: "Beta"\ndescription: "Riduttore"\n---\n')
        index = memory_files.index_text("Alfa")
        self.assertIn("- projects/Alfa/decisioni.md — Scelte", index)
        self.assertIn("- projects/Beta/ — Riduttore (1 file)", index)
        self.assertNotIn("profile.md", index)
        self.assertIn("- projects/Alfa/ — Gioco in Godot (2 file)", memory_files.index_text(""))
        core, sources = memory_files.core_text()
        self.assertIn("### profile.md — Chi è\n- Studente", core)
        self.assertEqual(sources[0]["path"], "profile.md")
        self.assertIn("projects/Alfa/decisioni.md", memory_files.listing("projects/Alfa"))
        collapsed = memory_files.index_text("", budget=120)
        self.assertLessEqual(len(collapsed), 200)

    def test_zip_import_strips_top_folder_skips_unsafe_entries_and_links_projects(self):
        project = db.new_id()
        db.execute("INSERT INTO projects(id, name, created, updated) VALUES (?,?,?,?)", (project, "Sweeper_World", 1, 1))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            z.writestr("claude-memory-2026-12-11/profile.md", '---\nname: "profile"\ndescription: "Chi è"\n---\n- Ciao\n')
            z.writestr("claude-memory-2026-12-11/projects/Sweeper_World/index.md", '---\nname: "SW"\ndescription: "Gioco"\n---\n')
            z.writestr("claude-memory-2026-12-11/../evil.md", "no")
            z.writestr("claude-memory-2026-12-11/note.txt", "no")
        result = memory_files.import_zip(buffer.getvalue())
        self.assertEqual((result["created"], result["skipped"]), (2, 2))
        self.assertEqual(result["linked"], [{"folder": "Sweeper_World", "project": "Sweeper_World"}])
        self.assertFalse((self.root.parent / "evil.md").exists())
        self.assertEqual(memory_files.read("profile.md")["description"], "Chi è")
        again = memory_files.import_zip(buffer.getvalue())
        self.assertEqual(again["unchanged"], 2)
        with self.assertRaises(ValueError):
            memory_files.import_zip(b"non uno zip")

    def test_private_file_is_encrypted_kept_out_of_the_index_and_versioned(self):
        memory_private.save("## Moodle\n- Password: segreta123")
        raw = (memory_private.folder() / "private.bin").read_bytes()
        self.assertNotIn(b"segreta123", raw)
        self.assertIn("segreta123", memory_private.read()["body"])
        memory_private.apply({"op": "replace", "old": "segreta123", "new": "nuova456"})
        memory_private.apply({"op": "append", "text": "- Username: studente", "after": "## Moodle"})
        self.assertEqual(memory_private.read()["body"], "## Moodle\n- Username: studente\n- Password: nuova456\n")
        self.assertEqual(memory_files.list_files(), [])
        self.assertEqual(memory_files.search("nuova456"), [])
        versions = memory_private.history()
        self.assertEqual(len(versions), 2)
        memory_private.restore(versions[-1]["id"])
        self.assertIn("segreta123", memory_private.read()["body"])
        with self.assertRaises(ValueError):
            memory_private.apply({"op": "delete"})

    def test_history_redaction_hides_private_results_arguments_and_replies(self):
        msgs = [
            {"role": "user", "content": "entra"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "name": "private_read", "arguments": "{}"}]},
            {"role": "tool", "name": "private_read", "tool_call_id": "a", "content": "Password: x1"},
            {"role": "assistant", "content": "La password è x1", "tool_calls": [
                {"id": "b", "name": "private_append", "arguments": '{"text": "x2"}'}], "_native": {"x": 1}},
            {"role": "user", "content": "altro"},
            {"role": "assistant", "content": "risposta normale", "tool_calls": []},
        ]
        out = memory_private.redact(msgs)
        self.assertNotIn("x1", str(out))
        self.assertNotIn("x2", str(out))
        self.assertNotIn("_native", out[3])
        self.assertEqual(out[5]["content"], "risposta normale")
        self.assertEqual(msgs[2]["content"], "Password: x1")

    def test_loopback_endpoints_count_as_local(self):
        class E:
            def __init__(self, url):
                self.base_url = url
        for url, expected in (("http://127.0.0.1:8888/v1", True), ("http://localhost:1234/v1", True), ("http://[::1]:8000", True),
                              ("https://api.openai.com/v1", False), ("http://192.168.1.5:8000/v1", False)):
            self.assertEqual(memory_private.trusted((E(url), "m")), expected, url)
        self.assertTrue(memory_private.trusted(None))
        self.assertTrue(memory_private.trusted_choice("local"))
        self.assertFalse(memory_private.trusted_choice("cli:claude:opus"))

    def test_private_changes_in_proposals_need_a_local_model_and_are_scrubbed(self):
        raw = ('```json\n{"summary": "Credenziali Moodle", "changes": ['
               '{"op": "append", "path": "private.md", "text": "## Moodle\\n- Password: segreta123"},'
               '{"op": "create", "path": "topics/university.md", "description": "University", "text": "- Moodle credentials are in the private file"}]}\n```')

        async def scenario(choice):
            async def ask(_choice, prompt, job_id):
                if choice == "local":
                    self.assertIn('<file path="private.md" private="true">', prompt)
                else:
                    self.assertNotIn("private.md\" private", prompt)
                    self.assertIn("## Dati riservati", prompt)
                return raw
            with patch.object(memory_jobs, "ask", ask), patch.object(memory_jobs, "label", return_value="Prova"):
                job = memory_jobs.start("La password di Moodle è segreta123", choice)
                await memory_jobs.TASKS[job["id"]]
            return job["id"]

        cloud = asyncio.run(scenario("cli:claude:opus"))
        self.assertEqual([c["ok"] for c in memory_jobs.get(cloud)["changes"]], [False, True])
        asyncio.run(memory_jobs.discard(cloud))
        local = asyncio.run(scenario("local"))
        review = memory_jobs.get(local)
        self.assertEqual([(c["ok"], c["private"]) for c in review["changes"]], [(True, True), (True, False)])
        memory_jobs.apply(local, [0, 1])
        self.assertIn("segreta123", memory_private.read()["body"])
        stored = db.row("SELECT input, proposal, raw FROM memory_jobs WHERE id=?", (local,))
        self.assertNotIn("segreta123", json.dumps(stored))
        stored = db.row("SELECT input, proposal, raw FROM memory_jobs WHERE id=?", (cloud,))
        self.assertNotIn("segreta123", json.dumps(stored))

    def test_memory_skill_is_installed_once_and_drives_the_rules(self):
        folder = self.root.parent / "skills"
        settings = {}
        with (patch.object(skills, "SKILLS_DIR", folder), patch.object(memory_guide, "load_settings", lambda: settings),
              patch.object(memory_guide, "save_settings", settings.update),
              patch.object(skills, "load_settings", lambda: {})):
            self.assertIn("## Come è fatta la memoria", memory_guide.text())
            self.assertTrue(memory_guide.install())
            self.assertIn("## The test: is it worth remembering?", memory_guide.text())
            self.assertIn("## The test", memory_jobs.build_prompt("x", "", 5000))
            shutil.rmtree(folder / "memoria")
            self.assertFalse(memory_guide.install())
            self.assertIn("## Come è fatta la memoria", memory_guide.text())

    def test_job_answer_is_parsed_checked_and_applied_on_request(self):
        self.write("areas/palestra.md", '---\nname: "palestra"\ndescription: "Allenamenti"\n---\n- Squat 3x5\n')
        raw = ('Ecco la proposta:\n```json\n{"summary": "Aggiorno la scheda", "changes": ['
               '{"op": "replace", "path": "areas/palestra.md", "old": "Squat 3x5", "new": "Squat 5x5", "reason": "progressione"},'
               '{"op": "append", "path": "areas/assente.md", "text": "- x", "after": "- y"},'
               '{"op": "create", "path": "people/marco.md", "description": "Amico", "text": "- Corre"}]}\n```')
        self.assertEqual(len(memory_jobs.parse(raw)["changes"]), 3)
        with self.assertRaises(ValueError):
            memory_jobs.parse("niente json qui")
        with self.assertRaises(ValueError):
            memory_jobs.parse('```json\n{"summary": "x"}\n```')

        async def scenario():
            async def ask(choice, prompt, job_id):
                self.assertIn("areas/palestra.md", prompt)
                self.assertIn("Ora faccio 5x5", prompt)
                return raw
            with patch.object(memory_jobs, "ask", ask), patch.object(memory_jobs, "label", return_value="Prova"):
                job = memory_jobs.start("Ora faccio 5x5 e mi alleno con Marco", "cli:claude:opus")
                await memory_jobs.TASKS[job["id"]]
            return job["id"]

        jid = asyncio.run(scenario())
        job = memory_jobs.get(jid)
        self.assertEqual(job["status"], "ready")
        self.assertEqual([c["ok"] for c in job["changes"]], [True, False, True])
        self.assertEqual(job["changes"][1]["after"], "- y")
        self.assertEqual(memory_files.read("areas/palestra.md")["body"], "- Squat 3x5\n")
        result = memory_jobs.apply(jid, [0, 1, 2])
        self.assertEqual(result["applied"], ["areas/palestra.md", "people/marco.md"])
        self.assertEqual(len(result["failed"]), 1)
        self.assertEqual(memory_files.read("areas/palestra.md")["body"], "- Squat 5x5\n")
        with self.assertRaises(ValueError):
            memory_jobs.apply(jid, [0])


if __name__ == "__main__":
    unittest.main()
