import io
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen import finetune

FAKE = r'''
import json, sys, time, pathlib
args = sys.argv[1:]
cmd = args[0]
if cmd == "train":
    out = pathlib.Path(args[args.index("--output-dir") + 1])
    if "--dry-run" in args:
        print("model: " + args[args.index("--model") + 1]); sys.exit(0)
    for step in range(3):
        print(f"\rstep {step}/3", end="", flush=True)
        time.sleep(0.05)
    print()
    ck = out / "checkpoint-3"
    ck.mkdir(parents=True)
    (ck / "adapter_config.json").write_text("{}")
    if "--max-steps" in args and args[args.index("--max-steps") + 1] == "999":
        time.sleep(30)
    print("fatto")
elif cmd == "export":
    dest = pathlib.Path(args[2]); dest.mkdir(parents=True)
    (dest / "model-q8_0.gguf").write_bytes(b"GGUF")
    print("esportato", args[args.index("--quantization") + 1] if "--quantization" in args else "")
'''


class Finetune(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = self.data / "finetune"
        for name, value in {"ROOT": root, "RUNS_DIR": root / "runs", "DATASETS_DIR": root / "datasets",
                            "JOBS_PATH": root / "jobs.json", "MODELS_DIR": self.data / "models"}.items():
            self.enterContext(patch.object(finetune, name, value))
        script = self.data / "fake_unsloth.py"
        script.write_text(FAKE, "utf-8")
        self.enterContext(patch.object(finetune, "binary", return_value=sys.executable))
        self.enterContext(patch.object(finetune, "_PREFIX", [str(script)]))
        finetune.JOBS.clear()
        self.addCleanup(finetune.JOBS.clear)

    def wait(self, job_id, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            job = finetune.get(job_id)
            if job["status"] != "running":
                return job
            time.sleep(0.1)
        self.fail("il lavoro non è terminato")

    def test_train_export_and_reload(self):
        finetune.save_dataset(io.BytesIO(b'{"text": "ciao"}\n'), "dati prova.jsonl")
        self.assertEqual([d["name"] for d in finetune.datasets()], ["dati-prova.jsonl"])
        job = finetune.train({"model": "unsloth/Qwen3-0.6B", "local_dataset": "dati-prova.jsonl", "max_steps": 3, "lora_r": 8})
        self.assertIn("--local-dataset", job["command"])
        with self.assertRaises(finetune.FinetuneError):
            finetune.train({"model": "unsloth/Qwen3-0.6B", "dataset": "a/b"})  # uno alla volta
        done = self.wait(job["id"])
        self.assertEqual(done["status"], "done")
        log = [line["text"] for line in finetune.get(job["id"], 0)["log"]]
        self.assertIn("step 2/3", log)
        self.assertNotIn("step 0/3", log)
        self.assertEqual([c["name"] for c in done["checkpoints"]], ["checkpoint-3"])

        exp = finetune.export(job["id"], done["checkpoints"][0]["path"], "gguf", "q8_0", "mio modello")
        self.assertEqual(self.wait(exp["id"])["status"], "done")
        self.assertTrue((finetune.MODELS_DIR / "mio-modello" / "model-q8_0.gguf").is_file())
        with self.assertRaises(finetune.FinetuneError):
            finetune.export(job["id"], str(self.data), "gguf", "q8_0", "altro")  # fuori dall'addestramento

        finetune.JOBS.clear()
        finetune.load()
        self.assertEqual(len(finetune.jobs()), 2)
        self.assertIn("step 2/3", [line["text"] for line in finetune.get(job["id"], 0)["log"]])
        finetune.delete(job["id"])
        self.assertFalse(Path(job["output_dir"]).exists())

    def test_stop_and_interrupted_after_restart(self):
        job = finetune.train({"model": "unsloth/Qwen3-0.6B", "dataset": "utente/dati", "max_steps": 999})
        time.sleep(1.5)
        finetune.stop(job["id"])
        self.assertEqual(self.wait(job["id"])["status"], "stopped")
        finetune.JOBS[job["id"]].record["status"] = "running"
        finetune._save()
        finetune.load()
        self.assertEqual(finetune.get(job["id"])["status"], "interrupted")

    def test_validation(self):
        for params in ({"model": "", "dataset": "a/b"}, {"model": "a/b"}, {"model": "a/b", "dataset": "a/b", "local_dataset": "x"},
                       {"model": "a/b", "dataset": "a/b", "learning_rate": 5}, {"model": "a/b", "dataset": "nome"},
                       {"model": "a/b", "dataset": "a/b", "format_type": "strano"}):
            with self.assertRaises(finetune.FinetuneError, msg=params):
                finetune.train(params)
        with self.assertRaises(finetune.FinetuneError):
            finetune.save_dataset(io.BytesIO(b"x"), "virus.exe")

    def test_dry_run(self):
        job = finetune.train({"model": "unsloth/Qwen3-0.6B", "dataset": "a/b", "dry_run": True})
        done = self.wait(job["id"])
        self.assertEqual(done["status"], "done")
        self.assertIn("model: unsloth/Qwen3-0.6B", [line["text"] for line in finetune.get(job["id"], 0)["log"]])


if __name__ == "__main__":
    unittest.main()


class DatasetEditor(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(finetune, "DATASETS_DIR", self.data))
        finetune.JOBS.clear()
        self.addCleanup(finetune.JOBS.clear)

    def test_create_edit_read_jsonl(self):
        made = finetune.create_dataset("mio dataset")
        self.assertEqual(made["name"], "mio-dataset.jsonl")
        with self.assertRaises(finetune.FinetuneError):
            finetune.create_dataset("mio-dataset.jsonl")
        rows = [{"messages": [{"role": "user", "content": f"d{i}"}, {"role": "assistant", "content": f"r{i}"}]} for i in range(3)]
        self.assertEqual(finetune.edit_rows(made["name"], {"append": rows})["total"], 3)
        finetune.edit_rows(made["name"], {"set": {"1": {"instruction": "x", "input": "", "output": "y"}}, "delete": [0]})
        page = finetune.read_rows(made["name"], 0, 10)
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["rows"][0]["data"]["instruction"], "x")
        self.assertEqual(page["rows"][1]["index"], 1)
        self.assertEqual(len((self.data / made["name"]).read_text("utf-8").splitlines()), 2)
        with self.assertRaises(finetune.FinetuneError):
            finetune.edit_rows(made["name"], {"set": {"9": {}}})

    def test_json_list_and_errors(self):
        (self.data / "a.json").write_text('[{"instruction": "a", "output": "b"}]', "utf-8")
        page = finetune.read_rows("a.json")
        self.assertEqual(page["format"], "alpaca")
        finetune.edit_rows("a.json", {"append": [{"instruction": "c", "output": "d"}]})
        self.assertEqual(finetune.read_rows("a.json")["total"], 2)
        (self.data / "b.jsonl").write_text('{"text": 1}\nnon json\n', "utf-8")
        with self.assertRaisesRegex(finetune.FinetuneError, "Riga 2"):
            finetune.read_rows("b.jsonl")
        (self.data / "c.csv").write_text("a,b\n", "utf-8")
        with self.assertRaises(finetune.FinetuneError):
            finetune.read_rows("c.csv")
        with self.assertRaises(LookupError):
            finetune.read_rows("manca.jsonl")
        self.assertEqual(finetune.read_rows("../a.json")["name"], "a.json")  # resta nella cartella dei dataset
