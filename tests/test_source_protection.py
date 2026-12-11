"""Source writes serialize with document edits; no models/providers are used."""

import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))

import document_capture_server as server  # noqa: E402
from local_knowledge_models import KnowledgeAnalysis  # noqa: E402


class _PausedCursor:
    def __init__(self, cursor, pause):
        self.cursor = cursor
        self.pause = pause

    def fetchone(self):
        row = self.cursor.fetchone()
        self.pause()
        return row

    def __iter__(self):
        rows = list(self.cursor)
        self.pause()
        return iter(rows)

    def __getattr__(self, name):
        return getattr(self.cursor, name)


class _PausedConnection:
    def __init__(self, connection, predicate, pause):
        self.connection = connection
        self.predicate = predicate
        self.pause = pause

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, *args):
        return self.connection.__exit__(*args)

    def execute(self, sql, *args):
        cursor = self.connection.execute(sql, *args)
        if self.predicate(sql):
            return _PausedCursor(cursor, self.pause)
        return cursor

    def __getattr__(self, name):
        return getattr(self.connection, name)


class SourceProtectionTests(unittest.TestCase):
    def setUp(self):
        self.new_workspace()

    def new_workspace(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "workspace.sqlite3"
        server.initialize_database(self.database)
        self.store = server.CaptureStore(self.database)
        self.chat = self.store.create_chat("synthetic-no-provider")
        self.document_id = self.chat["document"]["id"]
        self.original = "Original passage."
        self.store.apply_document_commands(self.document_id, 0, [
            {"op": "insert", "at": 0, "text": self.original}
        ])
        self.analysis = KnowledgeAnalysis(
            "evidence", np.array([0.6, 0.8], dtype=np.float32), [], True, {}
        )

    def replace(self):
        return self.store.apply_document_commands(self.document_id, 1, [
            {"op": "replace", "start": 0, "end": len(self.original), "text": "Replaced passage."}
        ])

    def protect(self, kind):
        if kind == "fact":
            return self.store.add(
                "Working document", self.original, self.original, self.analysis,
                document_id=self.document_id, document_start=0, document_end=len(self.original),
                expected_revision=1,
            )
        return self.store.add_document_annotation(
            self.document_id, 0, len(self.original), "Protect evidence",
            expected_revision=1, quote=self.original,
        )

    def snapshot(self):
        with server.connect(self.database) as connection:
            return {
                table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
                for table in ("documents", "citations", "document_annotations", "document_edit_events", "graph_history")
            }

    def interleave(self, first, second, predicate):
        """Pause after the first read; start the competing write before release."""
        first_read = threading.Event()
        release = threading.Event()
        second_begin = threading.Event()
        observations = []
        outcomes = {}
        original_connect = server.connect

        def connect(path):
            connection = original_connect(path)
            if threading.current_thread().name == "second-source-writer":
                connection.set_trace_callback(
                    lambda sql: second_begin.set() if sql.strip() == "BEGIN IMMEDIATE" else None
                )
            if threading.current_thread().name == "first-source-writer":
                def pause():
                    observations.append(connection.in_transaction)
                    first_read.set()
                    if not release.wait(5):
                        raise RuntimeError("Timed out waiting to release the source transaction.")
                return _PausedConnection(connection, predicate, pause)
            return connection

        def run(name, operation):
            try:
                outcomes[name] = operation()
            except Exception as error:
                outcomes[name] = error

        first_thread = threading.Thread(target=run, args=("first", first), name="first-source-writer")
        second_thread = threading.Thread(target=run, args=("second", second), name="second-source-writer")
        with patch.object(server, "connect", connect):
            first_thread.start()
            try:
                self.assertTrue(first_read.wait(5), "First operation did not reach its validation read.")
                self.assertEqual(observations, [True], "Validation must hold the SQLite write transaction.")
                second_thread.start()
                self.assertTrue(second_begin.wait(5), "Competing source writer did not begin its transaction.")
            finally:
                release.set()
                first_thread.join(5)
                if second_thread.ident is not None:
                    second_thread.join(5)
        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())
        return outcomes

    def test_edit_wins_before_fact_or_annotation_and_rejects_stale_protection(self):
        for kind in ("fact", "annotation"):
            with self.subTest(kind=kind):
                # Each ordering gets a distinct source/revision, not a reused result.
                if kind == "annotation":
                    self.new_workspace()
                outcomes = self.interleave(
                    self.replace, lambda: self.protect(kind),
                    lambda sql: "UNION ALL" in sql and "FROM document_annotations" in sql,
                )
                self.assertIsInstance(outcomes["first"], dict)
                self.assertIsInstance(outcomes["second"], ValueError)
                self.assertIn("Document changed", str(outcomes["second"]))
                document = self.store.get_document(self.document_id)
                self.assertEqual(document["content"], "Replaced passage.")
                self.assertEqual(document["revision"], 2)
                self.assertEqual(document["facts"], [])
                self.assertEqual(document["annotations"], [])

    def test_fact_or_annotation_wins_and_overlapping_edit_is_rejected(self):
        for kind in ("fact", "annotation"):
            with self.subTest(kind=kind):
                if kind == "annotation":
                    self.new_workspace()
                outcomes = self.interleave(
                    lambda: self.protect(kind), self.replace,
                    lambda sql: "SELECT content, revision, is_workspace FROM documents" in sql,
                )
                self.assertNotIsInstance(outcomes["first"], Exception)
                self.assertIsInstance(outcomes["second"], ValueError)
                self.assertIn("protected", str(outcomes["second"]))
                document = self.store.get_document(self.document_id)
                self.assertEqual(document["content"], self.original)
                self.assertEqual(document["revision"], 1)
                self.assertEqual(len(document["facts"] if kind == "fact" else document["annotations"]), 1)
                with server.connect(self.database) as connection:
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM document_edit_events").fetchone()[0], 1)

    def test_same_revision_command_batches_cannot_both_commit(self):
        outcomes = self.interleave(
            self.replace, self.replace,
            lambda sql: "UNION ALL" in sql and "FROM document_annotations" in sql,
        )
        self.assertIsInstance(outcomes["first"], dict)
        self.assertIsInstance(outcomes["second"], ValueError)
        self.assertEqual(self.store.get_document(self.document_id)["revision"], 2)
        with server.connect(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM document_edit_events").fetchone()[0], 2)

    def test_stale_client_annotation_and_wrong_raw_quote_leave_no_changes(self):
        self.store.apply_document_commands(self.document_id, 1, [
            {"op": "insert", "at": len(self.original), "text": " More context."}
        ])
        before = self.snapshot()
        for revision, quote in ((1, self.original), (None, self.original), (2, None), (2, "Wrong passage.")):
            with self.subTest(revision=revision, quote=quote), self.assertRaises(ValueError):
                self.store.add_document_annotation(
                    self.document_id, 0, len(self.original), "Stale note",
                    expected_revision=revision, quote=quote,
                )
            self.assertEqual(self.snapshot(), before)

    def test_rejected_batch_rolls_back_all_offsets_segments_and_events(self):
        self.protect("fact")
        self.protect("annotation")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "protected"):
            self.store.apply_document_commands(self.document_id, 1, [
                {"op": "insert", "at": 0, "text": "Safe prefix "},
                {"op": "replace", "start": 1, "end": 3, "text": "Unsafe"},
            ])
        self.assertEqual(self.snapshot(), before)

    def test_nonoverlapping_unicode_edit_shifts_discontiguous_fact_and_note(self):
        content = "😀 Prelude α **β** tail."
        self.store.apply_document_commands(self.document_id, 1, [
            {"op": "replace", "start": 0, "end": len(self.original), "text": content}
        ])
        segments = [[content.index("α"), content.index("α") + 1], [content.index("β"), content.index("β") + 1]]
        fact_id = self.store.add(
            "Working document", "α\n\nβ", content, self.analysis,
            document_id=self.document_id, document_start=segments[0][0], document_end=segments[-1][1],
            source_segments=segments, expected_revision=2,
        )
        note_start = content.index("tail")
        self.store.add_document_annotation(
            self.document_id, note_start, note_start + 4, "Keep tail",
            expected_revision=2, quote="tail",
        )
        prefix = "🧠 e\u0301 "
        self.store.apply_document_commands(self.document_id, 2, [{"op": "insert", "at": 0, "text": prefix}])
        document = self.store.get_document(self.document_id)
        fact = next(fact for fact in document["facts"] if fact["id"] == fact_id)
        self.assertEqual(fact["source_segments"], [[a + len(prefix), b + len(prefix)] for a, b in segments])
        self.assertEqual(fact["document_start"], segments[0][0] + len(prefix))
        self.assertEqual(fact["document_end"], segments[-1][1] + len(prefix))
        self.assertEqual([document["content"][a:b] for a, b in fact["source_segments"]], ["α", "β"])
        note = document["annotations"][0]
        self.assertEqual(document["content"][note["document_start"]:note["document_end"]], "tail")

    def test_ordinary_documents_remain_read_only_and_allow_safe_internal_annotations(self):
        document = self.store.add_document("Paper", self.original)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "read-only"):
            self.store.apply_document_commands(document["id"], 0, [{"op": "insert", "at": 0, "text": "Changed"}])
        self.assertEqual(self.snapshot(), before)
        note = self.store.add_document_annotation(document["id"], 0, len(self.original), "Read-only evidence")
        self.assertEqual(note["document_end"], len(self.original))

    def test_reference_snapshots_validate_revision_and_quote_atomically(self):
        reference = {
            "document_id": self.document_id, "document_start": 0, "document_end": len(self.original),
            "document_revision": 1, "quote": self.original,
        }
        self.store.apply_document_commands(self.document_id, 1, [{"op": "insert", "at": len(self.original), "text": " More"}])
        for candidate in (reference, {**reference, "document_revision": 2, "quote": "Wrong"}, {**reference, "document_revision": None}):
            with self.subTest(reference=candidate), self.assertRaises(ValueError):
                self.store.add_chat_message(self.chat["id"], "user", "Question", [candidate])
            with server.connect(self.database) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM chat_message_references").fetchone()[0], 0)
        self.store.add_chat_message(self.chat["id"], "user", "Question", [{**reference, "document_revision": 2}])
        with server.connect(self.database) as connection:
            self.assertEqual(connection.execute("SELECT quote FROM chat_message_references").fetchone()[0], self.original)

    def test_reference_writer_cannot_commit_a_stale_snapshot_after_an_edit(self):
        reference = {
            "document_id": self.document_id, "document_start": 0, "document_end": len(self.original),
            "document_revision": 1, "quote": self.original,
        }
        outcomes = self.interleave(
            self.replace,
            lambda: self.store.add_chat_message(self.chat["id"], "user", "Question", [reference]),
            lambda sql: "UNION ALL" in sql and "FROM document_annotations" in sql,
        )
        self.assertIsInstance(outcomes["second"], ValueError)
        with server.connect(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0], 0)

    def test_source_offsets_reject_coercion_without_partial_writes(self):
        before = self.snapshot()
        for invalid in (True, 0.5, "0"):
            operations = (
                lambda: self.store.add_document_annotation(
                    self.document_id, invalid, len(self.original), "Note",
                    expected_revision=1, quote=self.original,
                ),
                lambda: self.store.add(
                    "Working document", self.original, self.original, self.analysis,
                    document_id=self.document_id, document_start=invalid, document_end=len(self.original),
                    expected_revision=1,
                ),
                lambda: self.store.add(
                    "Working document", self.original, self.original, self.analysis,
                    document_id=self.document_id, document_start=0, document_end=len(self.original),
                    source_segments=[[invalid, len(self.original)]], expected_revision=1,
                ),
                lambda: self.store.apply_document_commands(self.document_id, 1, [
                    {"op": "insert", "at": invalid, "text": "Changed"}
                ]),
                lambda: self.store.add_chat_message(self.chat["id"], "user", "Question", [{
                    "document_id": self.document_id, "document_start": invalid,
                    "document_end": len(self.original), "quote": self.original, "document_revision": 1,
                }]),
            )
            for operation in operations:
                with self.subTest(offset=invalid), self.assertRaisesRegex(ValueError, "integers"):
                    operation()
                self.assertEqual(self.snapshot(), before)
                with server.connect(self.database) as connection:
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0], 0)

    def test_annotation_quotes_keep_source_whitespace(self):
        content = "  Evidence with spaces.  "
        self.store.apply_document_commands(self.document_id, 1, [
            {"op": "replace", "start": 0, "end": len(self.original), "text": content}
        ])
        with self.assertRaisesRegex(ValueError, "quote"):
            self.store.add_document_annotation(
                self.document_id, 0, len(content), "Note", expected_revision=2, quote=content.strip()
            )
        self.store.add_document_annotation(
            self.document_id, 0, len(content), "Note", expected_revision=2, quote=content
        )

    def capture_during(self, change, *, chat_message=False):
        application = server.CaptureApplication(self.database)
        entered = threading.Event()
        release = threading.Event()
        analysis = self.analysis
        outcomes = {}

        class FakeModels:
            t5_enabled = False

            def embed(self, texts):
                return np.repeat(analysis.vector[None, :], len(texts), axis=0)

            def analyze(self, text, progress=None):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("Timed out waiting for synthetic inference.")
                return analysis

        application.models = FakeModels()
        payload = {
            "source": "Working document", "highlight": self.original, "context": self.original,
            "document_id": self.document_id, "document_start": 0, "document_end": len(self.original),
            "document_revision": 1,
        }
        if chat_message:
            message = self.store.add_chat_message(self.chat["id"], "assistant", self.original)
            payload = {
                "source": "Chat", "highlight": self.original, "context": self.original,
                "chat_message_id": message["id"], "chat_start": 0, "chat_end": len(self.original),
            }
            change = lambda: self.delete_message(message["id"])

        def capture():
            try:
                outcomes["capture"] = application.capture(payload)
            except Exception as error:
                outcomes["capture"] = error

        worker = threading.Thread(target=capture)
        worker.start()
        try:
            self.assertTrue(entered.wait(5))
            change()
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.store.count(), 0)
        return outcomes["capture"]

    def delete_message(self, message_id):
        with server.connect(self.database) as connection:
            connection.execute("DELETE FROM chat_messages WHERE id = ?", (message_id,))

    def test_capture_keeps_selected_revision_through_slow_inference(self):
        outcome = self.capture_during(lambda: self.store.apply_document_commands(
            self.document_id, 1, [{"op": "insert", "at": len(self.original), "text": " More context."}]
        ))
        self.assertIsInstance(outcome, ValueError)
        self.assertIn("expected revision 1, found 2", str(outcome))

    def test_capture_cannot_recreate_a_deleted_chat_source(self):
        self.assertIsInstance(self.capture_during(None, chat_message=True), KeyError)

    def test_capture_cannot_attach_to_a_deleted_document(self):
        def delete():
            with server.connect(self.database) as connection:
                connection.execute("DELETE FROM documents WHERE id = ?", (self.document_id,))
        self.assertIsInstance(self.capture_during(delete), KeyError)

    def test_stale_client_capture_is_rejected_before_inference(self):
        application = server.CaptureApplication(self.database)
        with patch.object(application.models, "analyze", side_effect=AssertionError("No inference expected")):
            payload = {
                "document_id": self.document_id, "document_start": 0, "document_end": len(self.original),
                "highlight": self.original, "document_revision": 0,
            }
            for revision in (None, 0, True, -1, "1"):
                with self.subTest(revision=revision), self.assertRaises(ValueError):
                    application.capture({**payload, "document_revision": revision})
        self.assertEqual(self.store.count(), 0)

    def test_annotation_http_payload_checks_raw_quote_and_revision(self):
        application = server.CaptureApplication(self.database)
        http_server = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(application, "test-token"))
        worker = threading.Thread(target=http_server.serve_forever, daemon=True)
        worker.start()
        try:
            for revision, quote, expected_status in ((0, self.original, 400), (1, "Wrong", 400), (1, self.original, 201)):
                connection = http.client.HTTPConnection("127.0.0.1", http_server.server_port)
                connection.request(
                    "POST", f"/api/documents/{self.document_id}/annotations",
                    json.dumps({"document_start": 0, "document_end": len(self.original), "document_revision": revision, "quote": quote, "note": "Evidence"}),
                    {"Authorization": "Bearer test-token", "Content-Type": "application/json"},
                )
                response = connection.getresponse()
                response.read()
                connection.close()
                self.assertEqual(response.status, expected_status)
        finally:
            http_server.shutdown()
            http_server.server_close()
            worker.join(5)
        self.assertEqual(len(self.store.get_document(self.document_id)["annotations"]), 1)


if __name__ == "__main__":
    unittest.main()
