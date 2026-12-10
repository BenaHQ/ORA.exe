import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen import chat, engines, extensa


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, "utf-8")


class ExtensaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.binary = root / "extensa-0.2.0" / "build" / extensa.EXE
        _write(self.binary, "")
        models = root / "models"
        _write(models / "qwen4-nvfp4" / "config.json",
               {"model_type": "qwen4_moe", "language_model_only": False, "vision_config": {},
                "text_config": {"num_experts": 256, "max_position_embeddings": 1048576}})
        _write(models / "qwen4-nvfp4" / "model.safetensors.index.json", {"weight_map": {"a": "model-1.safetensors"}})
        _write(models / "qwen4-nvfp4" / "model-1.safetensors", "x" * 10)
        _write(models / "qwen4-dflash2" / "config.json", {"draft_vocab_size": 248320})
        _write(models / "qwen4-dflash2" / "model.safetensors", "y")
        _write(models / "qwen5-nvfp4" / "config.json", {"model_type": "qwen5"})
        _write(models / "qwen5-nvfp4" / "model.safetensors.index.json", {"weight_map": {"a": "missing.safetensors"}})
        settings = {"engines": {"extensa": {"binary": str(self.binary), "models_dir": "", "port": 8093}}}
        self.patches = [patch.object(extensa, "load_settings", return_value=settings),
                        patch.object(engines, "load_settings", return_value=settings)]
        for p in self.patches:
            p.start()
        extensa._scan.cache_clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_scan_pairs_drafter_and_flags_incomplete_downloads(self):
        models = {m["id"]: m for m in extensa.scan_models()}
        self.assertEqual(set(models), {"extensa-qwen4-nvfp4", "extensa-qwen5-nvfp4"})
        qwen4 = models["extensa-qwen4-nvfp4"]
        self.assertTrue(qwen4["draft"].endswith("qwen4-dflash2"))
        self.assertTrue(qwen4["vision"] and qwen4["is_moe"])
        self.assertIsNone(qwen4["load_error"])
        self.assertEqual(qwen4["meta"]["context_length"], 131072)
        self.assertIsNone(models["extensa-qwen5-nvfp4"]["draft"])
        self.assertIn("incompleto", models["extensa-qwen5-nvfp4"]["load_error"])

    def test_command_uses_drafter_flags_and_env(self):
        model = engines.get_model("extensa", "extensa-qwen4-nvfp4")
        params = {**engines.profile(None, "extensa", model), "idle_sleep": 300, "cpu_threads": 8, "tree_spec": False}
        cmd = engines.command_for("extensa", model, params)
        self.assertEqual(cmd[:3], [str(self.binary), "serve", model["path"]])
        self.assertEqual(cmd[cmd.index("--dflash") + 1], model["draft"])
        self.assertEqual(cmd[cmd.index("--ctx") + 1], "32768")
        self.assertEqual(cmd[cmd.index("--idle-sleep") + 1], "300")
        self.assertEqual(cmd[cmd.index("--port") + 1], "8093")
        self.assertNotIn("--spec-window", cmd)  # valore predefinito: nessun flag
        self.assertEqual(engines.build_env("extensa", params), {"EXTENSA_TREE_SPEC": "0", "EXTENSA_CPU_THREADS": "8"})
        no_draft = engines.command_for("extensa", model, {**params, "dflash": False, "spec_window": 12})
        self.assertNotIn("--dflash", no_draft)
        self.assertNotIn("--spec-window", no_draft)

    def test_reasoning_effort_maps_to_extensa_levels(self):
        state = {"engine": "extensa", "reasoning": extensa.REASONING}
        self.assertEqual(chat.reasoning_payload({"effort": "off"}, state), {"reasoning_effort": "off"})
        self.assertEqual(chat.reasoning_payload({"effort": "high"}, state), {"reasoning_effort": "high"})
        self.assertEqual(chat.reasoning_payload({"effort": "medium"}, state)["reasoning_effort"] in ("low", "high"), True)
        self.assertEqual(chat.reasoning_payload({"effort": ""}, state), {"reasoning_effort": "low"})

    def test_local_selection_accepts_extensa(self):
        self.assertEqual(engines.local_selection("local:extensa:extensa-qwen4-nvfp4"), ("extensa", "extensa-qwen4-nvfp4"))


if __name__ == "__main__":
    unittest.main()
