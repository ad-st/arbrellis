import sys
import tempfile
import unittest
import uuid
from pathlib import Path

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))

from document_capture_server import CaptureStore, connect, initialize_database  # noqa: E402
from local_knowledge_models import KnowledgeAnalysis  # noqa: E402


class StartupSourceOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "workspace.sqlite3"
        initialize_database(self.database)
        self.store = CaptureStore(self.database)
        self.analysis = KnowledgeAnalysis(
            "evidence", np.array([0.6, 0.8], dtype=np.float32), [], True, {}
        )

    def add_chat_fact(self, source="Research chat"):
        chat = self.store.create_chat("synthetic-no-provider")
        text = "Before. Chat evidence. After."
        message = self.store.add_chat_message(chat["id"], "assistant", text)
        highlight = "Chat evidence."
        start = text.index(highlight)
        fact_id = self.store.add(
            source,
            highlight,
            text,
            self.analysis,
            chat_message_id=message["id"],
            chat_start=start,
            chat_end=start + len(highlight),
            source_segments=[[start, start + len(highlight)]],
        )
        self.store.rename_labels([fact_id], "User's evidence label")
        self.store.save_graph_positions([(fact_id, 0.25, -0.75)])
        self.store.save_caption(fact_id, "Saved evidence caption.")
        return fact_id, message

    def fact_state(self, fact_id):
        with connect(self.database) as connection:
            fact = dict(connection.execute(
                "SELECT * FROM citations WHERE id = ?", (fact_id,)
            ).fetchone())
            position = dict(connection.execute(
                "SELECT x, y FROM graph_positions WHERE citation_id = ?", (fact_id,)
            ).fetchone())
            history = [dict(row) for row in connection.execute(
                "SELECT * FROM graph_history ORDER BY id"
            )]
        return fact, position, history

    def test_chat_message_fact_keeps_ownership_and_knowledge_after_restarts(self):
        fact_id, message = self.add_chat_fact()
        before = self.fact_state(fact_id)
        uuid.UUID(before[0]["uid"])
        uuid.UUID(message["id"])

        for _ in range(2):
            initialize_database(self.database)
            self.assertEqual(self.fact_state(fact_id), before)
            fact = self.store.get(fact_id)
            self.assertIsNone(fact["document_id"])
            self.assertEqual(fact["chat_message_id"], message["id"])
            self.assertEqual(self.store.count("chat"), 1)
            self.assertEqual(self.store.count("document"), 0)
            self.assertEqual(self.store.list_documents(), [])
            with connect(self.database) as connection:
                self.assertEqual(connection.execute(
                    "SELECT COUNT(*) FROM documents WHERE recovered = 1"
                ).fetchone()[0], 0)
                self.assertEqual(dict(connection.execute(
                    "SELECT * FROM chat_messages WHERE id = ?", (message["id"],)
                ).fetchone()), message)

    def test_genuine_legacy_document_fact_still_recovers(self):
        highlight = "Legacy document evidence."
        fact_id = self.store.add(
            "legacy-paper.md", highlight, highlight, self.analysis
        )

        initialize_database(self.database)
        fact = self.store.get(fact_id)
        document_id = fact["document_id"]
        self.assertIsNotNone(document_id)
        self.assertIsNone(fact["chat_message_id"])
        document = self.store.get_document(document_id)
        self.assertEqual(document["recovered"], 1)
        self.assertEqual(document["name"], "legacy-paper.md")
        self.assertEqual(
            document["content"][fact["document_start"]:fact["document_end"]], highlight
        )
        initialize_database(self.database)
        self.assertEqual(self.store.get(fact_id)["document_id"], document_id)
        self.assertEqual(len(self.store.list_documents()), 1)

    def test_shared_display_source_recovers_only_the_legacy_fact(self):
        source = "Research chat"
        legacy_text = "Legacy evidence with the same display name."
        legacy_id = self.store.add(source, legacy_text, legacy_text, self.analysis)
        chat_id, _ = self.add_chat_fact(source)
        before = self.fact_state(chat_id)

        for _ in range(2):
            initialize_database(self.database)
            self.assertEqual(self.fact_state(chat_id), before)
            self.assertIsNone(self.store.get(chat_id)["document_id"])
            legacy = self.store.get(legacy_id)
            document = self.store.get_document(legacy["document_id"])
            self.assertEqual(document["content"], legacy_text)
            self.assertEqual([fact["id"] for fact in document["facts"]], [legacy_id])
            self.assertEqual(len(self.store.list_documents()), 1)
            self.assertEqual(self.store.count("chat"), 1)
            self.assertEqual(self.store.count("document"), 1)


if __name__ == "__main__":
    unittest.main()
