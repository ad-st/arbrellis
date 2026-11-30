import os
import sys
import time
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))

import local_knowledge_models  # noqa: E402
from local_knowledge_models import (  # noqa: E402
    QWEN_MODEL,
    QWEN_REVISION,
    LocalKnowledgeModels,
    ModelSetupMonitor,
    _cache_bytes,
    normalize_label,
)


class ModelConfigurationTests(unittest.TestCase):
    def test_t5gemma_is_opt_in(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(LocalKnowledgeModels().t5_enabled)

    def test_t5gemma_can_be_enabled(self):
        with patch.dict(os.environ, {"ARBRELLIS_ENABLE_T5GEMMA": "true"}, clear=True):
            self.assertTrue(LocalKnowledgeModels().t5_enabled)

    def test_label_normalization_removes_conversational_prefix(self):
        self.assertEqual(normalize_label("The label is: Speculative decoding"), "speculative decoding")

    def test_cache_status_does_not_trigger_model_loading(self):
        with TemporaryDirectory() as directory, patch.object(
            local_knowledge_models, "CACHE", Path(directory)
        ):
            models = LocalKnowledgeModels(t5_enabled=False)
            status = models.cache_status()
            self.assertFalse(status["ready"])
            self.assertIsNone(models._qwen_model)
            self.assertIsNone(models._encoder)

    def test_complete_qwen_snapshot_is_detected(self):
        with TemporaryDirectory() as directory, patch.object(
            local_knowledge_models, "CACHE", Path(directory)
        ):
            snapshot = LocalKnowledgeModels._snapshot_path(QWEN_MODEL, QWEN_REVISION)
            snapshot.mkdir(parents=True)
            (snapshot / "config.json").write_text("{}")
            (snapshot / "model.safetensors").write_bytes(b"weights")
            status = LocalKnowledgeModels(t5_enabled=False).cache_status()
            self.assertTrue(status["models"]["qwen"]["cached"])

    def test_cache_bytes_does_not_count_hard_links_twice(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            blob = root / "blob"
            blob.write_bytes(b"12345678")
            os.link(blob, root / "snapshot")
            self.assertEqual(_cache_bytes((root,)), 8)

    def test_model_setup_monitor_reports_bytes_speed_and_completion(self):
        updates = []
        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor = ModelSetupMonitor(
                "qwen", (root,), 10_000, lambda stage, state, detail: updates.append(
                    (stage, state, detail)
                )
            )
            monitor.start()
            (root / "weights.incomplete").write_bytes(b"x" * 4_000)
            time.sleep(0.65)
            monitor.finish(True)
        running = [detail for _, state, detail in updates if state == "running"]
        self.assertTrue(any(detail["downloaded_bytes"] >= 4_000 for detail in running))
        self.assertTrue(any(detail["bytes_per_second"] > 0 for detail in running))
        self.assertEqual(updates[-1][1], "complete")
        self.assertEqual(updates[-1][2]["downloaded_bytes"], 10_000)


if __name__ == "__main__":
    unittest.main()
