import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))

from document_capture_server import (  # noqa: E402
    LEGACY_SAMPLE_TEXT,
    CaptureStore,
    connect,
    initialize_database,
)
from local_knowledge_models import KnowledgeAnalysis  # noqa: E402
from workspace_persistence import (  # noqa: E402
    CURRENT_SCHEMA_VERSION,
    create_portable_archive,
    import_portable_archive,
)


class RecoveredDocumentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "workspace.sqlite3"
        self.store = CaptureStore(self.database)
        self.analysis = KnowledgeAnalysis(
            "saved evidence", np.array([0.6, 0.8], dtype=np.float32), [], True, {}
        )

    def create_legacy(self, facts):
        with sqlite3.connect(self.database) as connection:
            connection.execute("""
                CREATE TABLE citations (
                    id INTEGER PRIMARY KEY,
                    source TEXT NOT NULL,
                    highlight TEXT NOT NULL,
                    context TEXT NOT NULL,
                    label TEXT NOT NULL,
                    embedding_model TEXT NOT NULL,
                    embedding BLOB NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            connection.executemany(
                "INSERT INTO citations "
                "(id, source, highlight, context, label, embedding_model, embedding) "
                "VALUES (?, ?, ?, ?, 'Existing user label', 'legacy-model', ?)",
                [(*fact, self.analysis.vector.tobytes()) for fact in facts],
            )

    def document_for(self, fact_id):
        fact = self.store.get(fact_id)
        return fact, self.store.get_document(fact["document_id"])

    def durable_state(self, database):
        queries = {
            "documents": "SELECT uid, name, content, recovered, revision, created_at, updated_at "
                         "FROM documents ORDER BY uid",
            "facts": "SELECT c.uid, c.source, c.highlight, c.context, c.label, c.label_locked, "
                     "c.embedding_model, c.embedding, c.fact_caption, c.caption_version, "
                     "c.integration_state, c.analysis_state, c.source_segments, d.uid, "
                     "c.document_start, c.document_end, c.chat_message_id, c.chat_start, c.chat_end "
                     "FROM citations c LEFT JOIN documents d ON d.id=c.document_id ORDER BY c.uid",
            "annotations": "SELECT a.uid, d.uid, a.document_start, a.document_end, a.note "
                           "FROM document_annotations a JOIN documents d ON d.id=a.document_id "
                           "ORDER BY a.uid",
            "references": "SELECT r.uid, r.chat_message_id, d.uid, r.document_start, "
                          "r.document_end, r.quote, r.ordinal FROM chat_message_references r "
                          "JOIN documents d ON d.id=r.document_id ORDER BY r.uid",
            "positions": "SELECT c.uid, p.x, p.y FROM graph_positions p "
                         "JOIN citations c ON c.id=p.citation_id ORDER BY c.uid",
            "fact_positions": "SELECT c.uid, p.x, p.y FROM fact_positions p "
                              "JOIN citations c ON c.id=p.citation_id ORDER BY c.uid",
        }
        with connect(database) as connection:
            return {name: [tuple(row) for row in connection.execute(query)]
                    for name, query in queries.items()}

    def test_initial_legacy_recovery_preserves_full_context_and_upgrade_backup(self):
        context = "  Introduction.\nExact saved passage.\nConclusion.  "
        self.create_legacy([(1, "legacy.md", "Exact saved passage.", context)])
        backup = initialize_database(self.database)

        self.assertIsNotNone(backup)
        with sqlite3.connect(backup) as connection:
            self.assertEqual(connection.execute("SELECT context FROM citations").fetchone()[0], context)
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 0)
        fact, document = self.document_for(1)
        self.assertEqual(document["content"], context)
        self.assertEqual(document["recovered"], 1)
        self.assertEqual(document["content"][fact["document_start"]:fact["document_end"]], fact["highlight"])
        self.assertEqual(fact["label"], "Existing user label")
        self.assertEqual(fact["embedding_model"], "legacy-model")
        with connect(self.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION)
            self.assertEqual(connection.execute("SELECT embedding FROM citations").fetchone()[0], self.analysis.vector.tobytes())
        before = self.durable_state(self.database)
        self.assertIsNone(initialize_database(self.database))
        self.assertEqual(self.durable_state(self.database), before)

    def test_missing_markdown_quote_keeps_context_and_appends_exact_excerpt(self):
        context = "Introduction.\n**Saved** passage.\nConclusion."
        highlight = "Saved passage."
        self.create_legacy([(1, "legacy.md", highlight, context)])
        initialize_database(self.database)
        fact, document = self.document_for(1)

        self.assertEqual(document["content"], context + "\n\n--- recovered excerpt ---\n\n" + highlight)
        self.assertGreater(fact["document_start"], len(context))
        self.assertEqual(document["content"][fact["document_start"]:fact["document_end"]], highlight)
        before = self.durable_state(self.database)
        initialize_database(self.database)
        self.assertEqual(self.durable_state(self.database), before)

    def test_repeated_quote_gets_an_explicit_excerpt_instead_of_a_guessed_occurrence(self):
        context = "Before Evidence. Middle Evidence. After."
        self.create_legacy([(1, "legacy.md", "Evidence.", context)])
        initialize_database(self.database)
        fact, document = self.document_for(1)

        self.assertTrue(document["content"].startswith(context))
        self.assertGreater(fact["document_start"], len(context))
        self.assertEqual(document["content"][fact["document_start"]:fact["document_end"]], "Evidence.")

    def test_saved_context_disambiguates_identical_quotes_in_different_contexts(self):
        contexts = ("First section: Evidence.", "Second section: Evidence.")
        self.create_legacy([(index, "legacy.md", "Evidence.", context)
                            for index, context in enumerate(contexts, 1)])
        initialize_database(self.database)
        for fact_id, context in enumerate(contexts, 1):
            fact, document = self.document_for(fact_id)
            expected_start = document["content"].index(context) + context.index("Evidence.")
            self.assertEqual(fact["document_start"], expected_start)
            self.assertEqual(document["content"][fact["document_start"]:fact["document_end"]], "Evidence.")

    def test_fact_deletion_keeps_source_notes_segments_and_references_across_restart_and_archive(self):
        first, second = "First evidence.", "Second evidence."
        context = f"😀 Introduction.\n{first}\nExplanation.\n{second}\nConclusion."
        self.create_legacy([(1, "legacy.md", first, context), (2, "legacy.md", second, context)])
        initialize_database(self.database)
        fact, document = self.document_for(2)
        document_id = document["id"]
        self.store.add_document_annotation(document_id, fact["document_start"], fact["document_end"], "Keep the second passage")
        segments = [[context.index(text), context.index(text) + len(text)] for text in (first, second)]
        segmented_id = self.store.add(
            "legacy.md", first + "\n\n" + second, context, self.analysis,
            document_id=document_id, document_start=segments[0][0], document_end=segments[-1][1],
            source_segments=segments,
        )
        self.store.rename_labels([2], "Preserve my label")
        self.store.save_caption(2, "Saved caption")
        self.store.save_graph_positions([(2, 0.25, 0.75)])
        self.store.save_fact_positions([(segmented_id, 0.4, 0.6)])
        chat = self.store.create_chat("synthetic-no-provider")
        self.store.add_chat_message(chat["id"], "user", "Reference this saved source", [{
            "document_id": document_id, "document_start": fact["document_start"],
            "document_end": fact["document_end"],
        }])
        self.store.delete(1)
        self.assertEqual(self.store.get_document(document_id)["content"], context)
        before = self.durable_state(self.database)
        with connect(self.database) as connection:
            history = [tuple(row) for row in connection.execute("SELECT * FROM graph_history ORDER BY id")]
        for _ in range(2):
            initialize_database(self.database)
            self.assertEqual(self.durable_state(self.database), before)
            with connect(self.database) as connection:
                self.assertEqual([tuple(row) for row in connection.execute("SELECT * FROM graph_history ORDER BY id")], history)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                stored_segments = json.loads(connection.execute("SELECT source_segments FROM citations WHERE id=?", (segmented_id,)).fetchone()[0])
                self.assertEqual(stored_segments, segments)

        target = self.root / "imported.sqlite3"
        initialize_database(target)
        archive = create_portable_archive(self.database)
        import_portable_archive(target, archive, "replace")
        initialize_database(target)
        self.assertEqual(self.durable_state(target), before)
        import_portable_archive(target, archive, "merge")
        initialize_database(target)
        self.assertEqual(self.durable_state(target), before)

    def test_existing_damaged_ranges_are_not_guessed_or_rewritten(self):
        initialize_database(self.database)
        document = self.store.add_document("recovered.md", "Retained source context.")
        with connect(self.database) as connection:
            connection.execute("UPDATE documents SET recovered=1, revision=7 WHERE id=?", (document["id"],))
            connection.execute(
                "INSERT INTO document_annotations (document_id, document_start, document_end, note) "
                "VALUES (?, 100, 110, 'Original selection is unknown')", (document["id"],)
            )
            # Model damaged historical data directly; current source writers
            # correctly reject a quote that does not match these bounds.
            connection.execute(
                "INSERT INTO citations "
                "(source, highlight, context, label, embedding_model, embedding, "
                "document_id, document_start, document_end, source_segments) "
                "VALUES ('recovered.md', 'Saved text no longer at this range.', '', ?, ?, ?, ?, 0, 5, ?)",
                (self.analysis.label, "legacy-model", self.analysis.vector.tobytes(), document["id"], "[[0, 5]]"),
            )
        before = self.durable_state(self.database)
        initialize_database(self.database)
        self.assertEqual(self.durable_state(self.database), before)

    def test_known_sample_and_standalone_facts_keep_their_existing_behavior(self):
        highlight = "Model quantization stores weights with lower numerical precision, such as eight-bit or four-bit integers."
        self.create_legacy([
            (1, "Sample document", highlight, highlight),
            (2, "simple fact", "Standalone evidence.", "Standalone evidence."),
        ])
        initialize_database(self.database)
        fact, document = self.document_for(1)
        self.assertEqual(document["content"], LEGACY_SAMPLE_TEXT)
        self.assertEqual(document["recovered"], 0)
        self.assertEqual(document["content"][fact["document_start"]:fact["document_end"]], highlight)
        self.assertIsNone(self.store.get(2)["document_id"])
        before = self.durable_state(self.database)
        initialize_database(self.database)
        self.assertEqual(self.durable_state(self.database), before)

    def test_unknown_sample_excerpt_preserves_known_sample_and_saved_context(self):
        context = "Introduction.\n**Saved** passage.\nConclusion."
        known_highlight = "Attention layers can also be quantized."
        self.create_legacy([
            (1, "Sample document", "Saved passage.", context),
            (2, "Sample document", known_highlight, known_highlight),
        ])
        initialize_database(self.database)
        missing, document = self.document_for(1)
        known = self.store.get(2)
        self.assertTrue(document["content"].startswith(LEGACY_SAMPLE_TEXT))
        self.assertIn(context, document["content"])
        self.assertEqual(document["recovered"], 1)
        self.assertEqual(known["document_start"], LEGACY_SAMPLE_TEXT.index(known_highlight))
        self.assertEqual(document["content"][missing["document_start"]:missing["document_end"]], "Saved passage.")


if __name__ == "__main__":
    unittest.main()
