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

    def test_generated_non_latin_concepts_remain_distinct(self):
        for first, second, expected_first, expected_second in (
            ("注意力机制", "模型量化", "注意力机制", "模型量化"),
            ("Механизм внимания", "Квантование модели", "механизм внимания", "квантование модели"),
            ("注意の仕組み", "量子コンピューティング", "注意の仕組み", "量子コンピューティング"),
            ("주의 메커니즘", "모델 양자화", "주의 메커니즘", "모델 양자화"),
        ):
            with self.subTest(first=first, second=second):
                normalized_first = normalize_label(first)
                normalized_second = normalize_label(second)
                self.assertEqual(normalized_first, expected_first)
                self.assertEqual(normalized_second, expected_second)
                self.assertNotEqual(normalized_first, normalized_second)

    def test_generated_accents_use_canonical_unicode_equivalence(self):
        self.assertEqual(normalize_label("CAFÉ RÉSUMÉ"), "café résumé")
        self.assertEqual(normalize_label("CAFE\u0301 RE\u0301SUME\u0301"), "café résumé")

    def test_generated_labels_preserve_devanagari_and_arabic_marks(self):
        for label in ("क्वांटम कंप्यूटिंग", "تَعَلُّم الآلة"):
            with self.subTest(label=label):
                self.assertEqual(normalize_label(label), label)

    def test_generated_labels_keep_word_internal_joiners_and_remove_other_controls(self):
        for label in ("می\u200cشود", "क्\u200dष"):
            with self.subTest(label=label):
                self.assertEqual(normalize_label(label), label)
        self.assertEqual(normalize_label("\u200c\u200d"), "untitled")
        self.assertEqual(normalize_label("\u200dAttention\u200c"), "attention")
        self.assertEqual(normalize_label("Safe\u202eLabel"), "safe label")

    def test_generated_labels_do_not_fold_compatibility_characters(self):
        self.assertEqual(normalize_label("ＦＰＧＡ"), "ｆｐｇａ")
        self.assertEqual(normalize_label("ℌ"), "ℌ")
        self.assertEqual(normalize_label("ﬀ ℝ ①"), "ﬀ ℝ ①")
        self.assertNotEqual(normalize_label("ＦＰＧＡ"), normalize_label("FPGA"))
        self.assertNotEqual(normalize_label("ﬀ"), normalize_label("ff"))

    def test_generated_labels_preserve_mixed_scripts_and_technical_numbers(self):
        self.assertEqual(normalize_label("BGE注意力 α/β H₂O"), "bge注意力 α/β h₂o")

    def test_generated_technical_names_keep_meaningful_punctuation(self):
        for generated, expected in (
            ("C++", "c++"),
            ("C#", "c#"),
            (".NET", ".net"),
            ("Node.js", "node.js"),
            ("Self-Attention", "self-attention"),
            ("O'Reilly", "o'reilly"),
        ):
            with self.subTest(generated=generated):
                self.assertEqual(normalize_label(generated), expected)

    def test_generated_labels_round_trip_without_rewriting_existing_knowledge(self):
        import numpy as np
        from document_capture_server import CaptureStore, connect, initialize_database
        from workspace_persistence import create_portable_archive, import_portable_archive

        models = LocalKnowledgeModels(t5_enabled=False)
        texts = ("注意力保留原始事实。", "Квантование сохраняет исходный текст.")
        with (
            patch.object(models, "_load_qwen"),
            patch.object(models, "_qwen_generate", side_effect=("注意力机制", "Квантование")),
            patch.object(models, "embed", return_value=np.array([[1., 0.], [1., 0.]], dtype=np.float32)),
        ):
            analyses = [models.analyze(text) for text in texts]

        self.assertEqual([analysis.label for analysis in analyses], ["注意力机制", "квантование"])
        manual_label = "CAFE\u0301 User α/β"
        manual_text = "Keep CAFE\u0301 evidence exactly as saved."
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.sqlite3"
            target = Path(directory) / "target.sqlite3"
            initialize_database(source)
            store = CaptureStore(source)
            generated_ids = [
                store.add("simple fact", text, text, analysis)
                for text, analysis in zip(texts, analyses)
            ]
            manual_id = store.add("simple fact", manual_text, "", analyses[0])
            store.rename_labels([manual_id], manual_label)
            store.save_graph_positions([(generated_ids[0], .2, .3), (manual_id, .7, .8)])
            def saved_knowledge(database):
                with connect(database) as connection:
                    return [tuple(row) for row in connection.execute(
                        "SELECT c.uid, c.highlight, c.label, c.label_locked, p.x, p.y "
                        "FROM citations c LEFT JOIN graph_positions p ON p.citation_id=c.id "
                        "ORDER BY c.uid"
                    )]

            before = saved_knowledge(source)
            initialize_database(source)
            self.assertEqual(saved_knowledge(source), before)
            self.assertEqual(store.get(manual_id)["label"], manual_label)
            self.assertEqual(store.get(manual_id)["highlight"], manual_text)
            initialize_database(target)
            import_portable_archive(target, create_portable_archive(source), "replace")
            initialize_database(target)
            self.assertEqual(saved_knowledge(target), before)

    def test_generated_labels_keep_first_line_wrapper_and_fallback_behavior(self):
        for generated, expected in (
            ("\n  The label is: 注意力机制\nUnwanted explanation", "注意力机制"),
            ("The answer is: Mixed CASE", "mixed case"),
            ("Concept is: Self-Attention", "self-attention"),
            ("First concept\nSecond concept", "first concept"),
            ("", "untitled"),
            (" \n\t ", "untitled"),
            ("... !!!", "untitled"),
            ("+++ ###", "untitled"),
            ("The label is:", "untitled"),
        ):
            with self.subTest(generated=generated):
                self.assertEqual(normalize_label(generated), expected)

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
