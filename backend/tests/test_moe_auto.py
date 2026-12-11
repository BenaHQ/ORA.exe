import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen import engines, moe_auto

META = {"experts": 256, "experts_used": 8}


def m(free, self_, model):
    return {"total": 8123, "free": free, "self": self_, "model": model, "context": 0, "compute": 0, "devices": 1}


class MoeCacheAuto(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "llama-fit-params.exe").write_bytes(b"")
        self.server = str(d / "llama-server.exe")
        self.cmd = [self.server, "-m", "x.gguf", "-c", "16384", "--fit", "on", "--moe-cache-mib", "auto",
                    "--jinja", "--host", "127.0.0.1"]

    def run_with(self, *measures):
        calls = []

        def fake(exe, args, env):
            calls.append(args)
            return measures[len(calls) - 1]
        with patch.object(moe_auto, "measure", side_effect=fake):
            out, note = moe_auto.resolve(self.cmd, META)
        return out, note, calls

    def test_cache_takes_what_is_left_after_the_margin(self):
        # libera 7043, usata con expert in RAM 3117, expert 11888 MiB -> cache 7043-1024-3117 = 2902
        out, note, calls = self.run_with(m(7043, 3117, 1758), m(7043, 15000, 13646), m(7043, 6019, 1758))
        self.assertEqual(out[-3:], ["--cpu-moe", "--moe-cache-mib", "2902"])
        self.assertNotIn("auto", out)
        self.assertIn("2902 MiB", note)
        self.assertNotIn("--jinja", calls[0])  # a llama-fit-params solo i flag che contano per la memoria
        self.assertIn("--cpu-moe", calls[0])

    def test_overshoot_shrinks_the_cache(self):
        out, _, _ = self.run_with(m(7043, 3117, 1758), m(7043, 15000, 13646), m(7043, 6119, 1758), m(7043, 6019, 1758))
        self.assertEqual(out[-1], "2802")

    def test_too_little_room_starts_without_cache_and_keeps_the_context(self):
        out, note, _ = self.run_with(m(7043, 5567, 1758), m(7043, 17534, 13646))
        self.assertNotIn("--moe-cache-mib", out)
        self.assertNotIn("--cpu-moe", out)
        self.assertIn("16384", out)
        self.assertIn("minimo utile di 743 MiB", note)

    def test_layer_split_wins_when_most_experts_fit(self):
        out, note, _ = self.run_with(m(20000, 2000, 1000), m(20000, 9000, 9000))
        self.assertNotIn("--moe-cache-mib", out)
        self.assertIn("divisione per layer", note)

    def test_failed_measure_drops_the_flag(self):
        out, note, _ = self.run_with(None, None)
        self.assertNotIn("--moe-cache-mib", out)
        self.assertIn("non riuscita", note)

    def test_numeric_value_is_left_alone(self):
        cmd = [self.server, "--moe-cache-mib", "1024"]
        self.assertEqual(moe_auto.resolve(cmd, META), (cmd, ""))

    def test_breakdown_line_is_parsed(self):
        line = ("common_memory_breakdown_print: |   - CUDA0 (RTX 5060 Laptop GPU) |  8123 = 7043 + ( 5567 =  1758 +"
                "    1728 +    2080) +       -4486 |\n|   - Host |   23354 = 23147 +  0 + 207 |")
        got = moe_auto.BREAKDOWN.search(line)
        self.assertEqual((got["free"], got["self"], got["model"]), ("7043", "5567", "1758"))

    def test_auto_detection_in_engine_command(self):
        self.assertTrue(engines._moe_cache_auto(["x", "--moe-cache-mib", "auto"]))
        self.assertFalse(engines._moe_cache_auto(["x", "--moe-cache-mib", "512"]))
