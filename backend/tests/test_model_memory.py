import struct
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen import models_hub


class NgramMemoryTests(unittest.TestCase):
    def test_reads_tensor_directory_without_reading_model_data(self):
        name = b"per_layer_token_embd.weight"
        # IQ4_NL: 18 bytes per 32 values. Payload is external to this header.
        ngram = 18 * 640_000_000
        header = b"GGUF" + struct.pack("<IQQ", 3, 1, 0)
        header += struct.pack("<Q", len(name)) + name + struct.pack("<IQQIQ", 2, 32, 640_000_000, 20, 0)
        self.assertEqual(models_hub.read_gguf_meta(None, header=header, size=ngram + 128)["ngram_tensors"], [ngram])
        self.assertEqual(models_hub.read_gguf_meta(None, header=header[:-4], size=ngram + 128)["ngram_tensors"], [])
        self.assertEqual(models_hub.read_gguf_meta(None, header=header, size=128)["ngram_tensors"], [])

    def test_subtracts_only_tables_the_selected_loading_mode_can_keep_on_disk(self):
        tables = [11_520_258_048, 1024]
        model = {"size": 30_881_001_760, "ngram_tensors": tables}
        with patch.object(models_hub, "find_llama_server", return_value=str(Path(__file__))), patch.object(
            models_hub, "_llama_lazy_supported", return_value=True,
        ):
            self.assertEqual(models_hub.memory_weights(model), (19_360_743_712, tables[0]))
            self.assertEqual(models_hub.memory_weights(model, {"extra_args": "--lazy-mode off"}), (model["size"], 0))
            self.assertEqual(models_hub.memory_weights(model, {"load_mode": "mlock"}), (model["size"], 0))
            self.assertEqual(models_hub.memory_weights(model, {"extra_args": "-lzm on"})[1], sum(tables))
