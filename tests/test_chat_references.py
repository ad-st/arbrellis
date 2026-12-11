import hashlib
import http.client
import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))

import document_capture_server as server  # noqa: E402
import workspace_persistence as persistence  # noqa: E402
from local_knowledge_models import KnowledgeAnalysis  # noqa: E402


class ChatReferenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "workspace.sqlite3"
        server.initialize_database(self.database)
        self.store = server.CaptureStore(self.database)
        self.chat = self.store.create_chat("synthetic-no-provider")
        self.document_id = self.chat["workspace_document_id"]
        self.original = "😀 Intro\n\nAlpha\n\nEnding"
        self.store.apply_document_commands(self.document_id, 0, [{"op": "insert", "at": 0, "text": self.original}])

    def selection(self, quote="Alpha", *, start=None):
        document = self.store.get_document(self.document_id)
        start = document["content"].index(quote) if start is None else start
        return {"document_id": self.document_id, "document_uid": document["uid"],
                "document_revision": document["revision"], "document_start": start,
                "document_end": start + len(quote), "quote": quote}

    def add_reference(self, selection=None):
        return self.store.add_chat_message(self.chat["id"], "user", "Discuss this passage", [selection or self.selection()])

    def reference(self, database=None):
        store = server.CaptureStore(database or self.database)
        messages = store.get_chat(self.chat["id"])["messages"]
        return next(message["references"][0] for message in messages if message["references"])

    def stored_reference(self):
        with server.connect(self.database) as connection:
            return dict(connection.execute("SELECT * FROM chat_message_references ORDER BY id LIMIT 1").fetchone())

    def apply(self, commands):
        revision = self.store.get_document(self.document_id)["revision"]
        return self.store.apply_document_commands(self.document_id, revision, commands)

    def assert_current(self, reference=None):
        reference = reference or self.reference()
        document = self.store.get_document(self.document_id)
        self.assertEqual(reference["state"], "current")
        self.assertEqual(reference["source_uid"], document["uid"])
        self.assertEqual(reference["source_revision"], document["revision"])
        self.assertEqual(reference["source_fingerprint"], hashlib.sha256(document["content"].encode()).hexdigest())
        self.assertEqual(document["content"][reference["document_start"]:reference["document_end"]], reference["quote"])

    def archive_records(self, archive):
        with zipfile.ZipFile(io.BytesIO(archive)) as exported:
            manifest = json.loads(exported.read("manifest.json"))
            records = {name: [json.loads(line) for line in exported.read(name).decode().splitlines()]
                       for name in exported.namelist() if name.endswith(".jsonl")}
        return manifest, records

    def rewrite_archive(self, archive, transform):
        with zipfile.ZipFile(io.BytesIO(archive)) as original:
            files = {name: original.read(name) for name in original.namelist()}
        manifest, records = self.archive_records(archive)
        transform(manifest, records)
        for name, rows in records.items():
            files[name] = b"".join((json.dumps(row, ensure_ascii=False) + "\n").encode() for row in rows)
        files["manifest.json"] = json.dumps(manifest).encode()
        files["checksums.json"] = json.dumps({name: hashlib.sha256(body).hexdigest()
                                               for name, body in files.items() if name.endswith(".jsonl")}).encode()
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as modified:
            for name, body in files.items():
                modified.writestr(name, body)
        return output.getvalue()

    def test_creation_records_exact_quote_and_source_identity(self):
        self.add_reference(self.selection("\nAlpha\n"))
        self.assert_current()
        self.assertEqual(self.reference()["quote"], "\nAlpha\n")
        server.initialize_database(self.database)
        self.assert_current()

    def test_before_and_boundary_edits_track_the_same_quote(self):
        self.add_reference()
        original_start = self.reference()["document_start"]
        self.apply([{"op": "insert", "at": original_start, "text": "Before "}])
        self.assert_current()
        self.assertEqual(self.reference()["document_start"], original_start + 7)
        end = self.reference()["document_end"]
        self.apply([{"op": "insert", "at": end, "text": " after"}])
        self.assert_current()
        self.assertEqual(self.reference()["document_end"], end)
        self.apply([{"op": "delete", "start": 0, "end": 2}])
        self.assert_current()
        self.assertEqual(self.reference()["document_start"], original_start + 5)

    def test_descending_batch_uses_original_coordinates_for_repeated_quotes(self):
        self.apply([{"op": "insert", "at": len(self.original), "text": "\n\nAlpha"}])
        first = self.selection()
        self.store.add_chat_message(self.chat["id"], "user", "Two occurrences", [first, self.selection(start=len(self.original) + 2)])
        self.apply([
            {"op": "insert", "at": 0, "text": "Prefix "},
            {"op": "replace", "start": first["document_end"], "end": first["document_end"] + 2, "text": "\nBetween\n"},
        ])
        references = self.store.get_chat(self.chat["id"])["messages"][0]["references"]
        for reference in references:
            self.assert_current(reference)
        self.assertNotEqual(references[0]["document_start"], references[1]["document_start"])

    def test_overlap_freezes_last_valid_provenance_and_never_revives(self):
        self.add_reference()
        before = self.stored_reference()
        start, end = before["document_start"], before["document_end"]
        self.apply([{"op": "insert", "at": 0, "text": "Prefix "},
                    {"op": "replace", "start": start, "end": end, "text": "Omega"}])
        historical = self.stored_reference()
        self.assertEqual(historical, {**before, "state": "historical"})
        self.assertEqual(self.reference()["state"], "historical")
        self.apply([{"op": "replace", "start": start + 7, "end": end + 7, "text": "Alpha"}])
        server.initialize_database(self.database)
        self.assertEqual(self.stored_reference(), historical)
        self.assertEqual(self.reference()["state"], "historical")

    def test_inside_insert_and_deletion_are_historical_but_noop_is_safe(self):
        self.add_reference()
        before = self.stored_reference()
        self.apply([{"op": "insert", "at": before["document_start"] + 1, "text": ""}])
        self.assert_current()
        self.apply([{"op": "insert", "at": before["document_start"] + 1, "text": "x"}])
        self.assertEqual(self.reference()["state"], "historical")
        self.assertEqual(self.reference()["quote"], "Alpha")
        self.apply([{"op": "delete", "start": 0, "end": len(self.store.get_document(self.document_id)["content"])}])
        self.assertEqual(self.reference()["state"], "historical")
        self.assertEqual(self.reference()["document_start"], before["document_start"])

    def test_source_mismatch_fails_closed_even_if_quote_and_revision_match(self):
        self.add_reference()
        other = self.store.add_document("same.txt", self.original)
        with server.connect(self.database) as connection:
            connection.execute("UPDATE documents SET revision=1 WHERE id=?", (other["id"],))
            connection.execute("UPDATE chat_message_references SET document_id=?", (other["id"],))
        self.assertEqual(self.reference()["state"], "unverified")
        archive = persistence.create_portable_archive(self.database)
        _, records = self.archive_records(archive)
        exported = next(row for row in records["chats.jsonl"] if row["kind"] == "reference")
        self.assertEqual(exported["state"], "unverified")
        self.assertEqual(exported["source_uid"], self.stored_reference()["source_uid"])

    def test_rejected_protected_edit_leaves_reference_and_document_unchanged(self):
        self.add_reference()
        selection = self.selection()
        analysis = KnowledgeAnalysis("saved evidence", np.array([1., 0.], dtype=np.float32), [], True, {})
        self.store.add("Working document", "Alpha", "", analysis, document_id=self.document_id,
                       document_start=selection["document_start"], document_end=selection["document_end"],
                       expected_revision=selection["document_revision"])
        before = self.stored_reference(), self.store.get_document(self.document_id)
        with self.assertRaisesRegex(ValueError, "protected"):
            self.apply([{"op": "replace", "start": selection["document_start"], "end": selection["document_end"], "text": "Omega"}])
        self.assertEqual((self.stored_reference(), self.store.get_document(self.document_id)), before)

    def test_stale_pending_source_uid_is_rejected_transactionally(self):
        selected = self.selection()
        with server.connect(self.database) as connection:
            connection.execute("UPDATE documents SET uid='different-source-uid' WHERE id=?", (self.document_id,))
        with self.assertRaisesRegex(ValueError, "identity"):
            self.add_reference(selected)
        self.assertEqual(self.store.get_chat(self.chat["id"])["messages"], [])
        application = server.CaptureApplication(self.database)
        with self.assertRaisesRegex(ValueError, "identity"):
            application.start_chat_turn(self.chat["id"], {"content": "Question", "mode": "chat_only", "references": [selected]})
        with self.assertRaisesRegex(ValueError, "identity"):
            application.start_chat_turn(self.chat["id"], {"content": "Question", "mode": "chat_only", "references": [{key: value for key, value in selected.items() if key != "document_uid"}]})

    def test_optional_source_uid_guards_annotation_and_fact_commits(self):
        selected = self.selection()
        with server.connect(self.database) as connection:
            connection.execute("UPDATE documents SET uid='replacement-source' WHERE id=?", (self.document_id,))
        with self.assertRaisesRegex(ValueError, "identity"):
            self.store.add_document_annotation(
                self.document_id, selected["document_start"], selected["document_end"], "Stale note",
                expected_revision=selected["document_revision"], expected_uid=selected["document_uid"], quote="Alpha",
            )
        analysis = KnowledgeAnalysis("saved evidence", np.array([1., 0.], dtype=np.float32), [], True, {})
        with self.assertRaisesRegex(ValueError, "identity"):
            self.store.add(
                "Working document", "Alpha", "", analysis, document_id=self.document_id,
                document_start=selected["document_start"], document_end=selected["document_end"],
                expected_revision=selected["document_revision"], expected_uid=selected["document_uid"],
            )
        with server.connect(self.database) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM citations").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM document_annotations").fetchone()[0], 0)

    def test_capture_keeps_validated_source_uid_across_slow_inference(self):
        entered, release = threading.Event(), threading.Event()
        application = server.CaptureApplication(self.database)
        analysis = KnowledgeAnalysis("saved evidence", np.array([1., 0.], dtype=np.float32), [], True, {})
        class FakeModels:
            t5_enabled = False
            def embed(self, texts):
                return np.array([[1., 0.] for _ in texts], dtype=np.float32)
            def analyze(self, text, progress=None):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("Timed out waiting for synthetic source replacement")
                return analysis
        application.models = FakeModels()
        selected = self.selection()
        result = {}
        def capture():
            try:
                result["capture"] = application.capture({
                    "source": "Working document", "highlight": "Alpha", "document_id": self.document_id,
                    "document_start": selected["document_start"], "document_end": selected["document_end"],
                    "document_revision": selected["document_revision"],
                })
            except Exception as error:
                result["error"] = error
        thread = threading.Thread(target=capture)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            with server.connect(self.database) as connection:
                connection.execute("UPDATE documents SET uid='replacement-source' WHERE id=?", (self.document_id,))
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(result.get("error"), ValueError)
        self.assertIn("identity", str(result["error"]))
        self.assertEqual(self.store.count(), 0)

    def migrate_legacy_reference(self, version):
        self.add_reference()
        before = self.stored_reference()
        with server.connect(self.database) as connection:
            for column in ("state", "source_uid", "source_revision", "source_fingerprint"):
                connection.execute(f"ALTER TABLE chat_message_references DROP COLUMN {column}")
            connection.execute(f"PRAGMA user_version={version}")
        backup = server.initialize_database(self.database)
        self.assertIsNotNone(backup)
        with sqlite3.connect(backup) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], version)
            self.assertNotIn("state", {row[1] for row in connection.execute("PRAGMA table_info(chat_message_references)")})
            self.assertEqual(connection.execute("SELECT quote FROM chat_message_references").fetchone()[0], "Alpha")
        reference = self.reference()
        self.assertEqual(reference["state"], "unverified")
        for key in ("source_uid", "source_revision", "source_fingerprint"):
            self.assertIsNone(reference[key])
        self.assertEqual(reference["document_start"], before["document_start"])
        self.assertEqual(reference["document_end"], before["document_end"])
        self.assertEqual(reference["quote"], before["quote"])
        self.assertIsNone(server.initialize_database(self.database))
        self.assertEqual(self.reference(), reference)
        self.apply([{"op": "insert", "at": 0, "text": "Prefix "}])
        self.assertEqual(self.reference(), reference)

    def test_schema_one_upgrade_keeps_accidentally_matching_legacy_reference_unverified(self):
        self.migrate_legacy_reference(1)

    def test_schema_zero_upgrade_applies_reference_migration_after_legacy_foundation(self):
        self.migrate_legacy_reference(0)

    def test_newer_schema_is_refused_again_after_write_lock(self):
        real_prepare = server.prepare_database_upgrade
        def concurrent_upgrade(database, supported):
            result = real_prepare(database, supported)
            with server.connect(database) as connection:
                connection.execute(f"PRAGMA user_version={supported + 1}")
            return result
        with patch.object(server, "prepare_database_upgrade", concurrent_upgrade):
            with self.assertRaises(persistence.DatabaseVersionError):
                server.initialize_database(self.database)
        with server.connect(self.database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], persistence.CURRENT_SCHEMA_VERSION + 1)

    def test_v2_round_trip_preserves_current_and_historical_snapshots_and_original_anchor(self):
        self.add_reference()
        self.apply([{"op": "replace", "start": self.selection()["document_start"], "end": self.selection()["document_end"], "text": "Omega"}])
        self.add_reference(self.selection("Omega"))
        before = [message["references"] for message in self.store.get_chat(self.chat["id"])["messages"]]
        archive = persistence.create_portable_archive(self.database)
        manifest, records = self.archive_records(archive)
        self.assertEqual(manifest["format_version"], 2)
        exported = [row for row in records["chats.jsonl"] if row["kind"] == "reference"]
        self.assertEqual(exported[0]["text_anchor"], {"exact": "Alpha"})
        self.assertEqual(exported[0]["state"], "historical")
        target = self.root / "import.sqlite3"
        server.initialize_database(target)
        persistence.import_portable_archive(target, archive, "replace")
        server.initialize_database(target)
        after = [message["references"] for message in server.CaptureStore(target).get_chat(self.chat["id"])["messages"]]
        self.assertEqual(after, before)
        persistence.import_portable_archive(target, archive, "merge")
        self.assertEqual([message["references"] for message in server.CaptureStore(target).get_chat(self.chat["id"])["messages"]], before)

    def test_v1_unicode_import_preserves_offsets_but_never_infers_current_state(self):
        self.add_reference()
        selected = self.selection()
        analysis = KnowledgeAnalysis("unicode evidence", np.array([1., 0.], dtype=np.float32), [], True, {})
        self.store.add("Working document", "Alpha", "", analysis, document_id=self.document_id,
                       document_start=selected["document_start"], document_end=selected["document_end"],
                       source_segments=[[selected["document_start"], selected["document_end"]]], expected_revision=1)
        self.store.add_document_annotation(self.document_id, selected["document_start"], selected["document_end"], "Unicode note", expected_revision=1, quote="Alpha")
        def legacy(manifest, records):
            manifest.update(format_version=1, schema_version=1)
            for row in records["chats.jsonl"]:
                if row["kind"] == "reference":
                    for column in ("state", "source_uid", "source_revision", "source_fingerprint"):
                        row.pop(column, None)
        archive = self.rewrite_archive(persistence.create_portable_archive(self.database), legacy)
        target = self.root / "legacy-import.sqlite3"
        server.initialize_database(target)
        persistence.import_portable_archive(target, archive, "replace")
        reference = self.reference(target)
        self.assertEqual(reference["state"], "unverified")
        self.assertEqual((reference["document_start"], reference["document_end"]), (selected["document_start"], selected["document_end"]))
        imported = server.CaptureStore(target).get_chat(self.chat["id"])["document"]
        self.assertEqual(imported["content"], self.original)
        self.assertEqual(imported["facts"][0]["source_segments"], [[selected["document_start"], selected["document_end"]]])
        self.assertEqual(imported["annotations"][0]["document_start"], selected["document_start"])

    def test_merge_against_conflicting_retained_source_is_unverified_even_for_matching_quote(self):
        self.add_reference()
        archive = persistence.create_portable_archive(self.database)
        target = self.root / "branch.sqlite3"
        server.initialize_database(target)
        persistence.import_portable_archive(target, archive)
        with server.connect(target) as connection:
            connection.execute("DELETE FROM chat_message_references")
            connection.execute("UPDATE documents SET content=content || ' Other branch.' WHERE id=?", (self.document_id,))
        persistence.import_portable_archive(target, archive)
        self.assertEqual(self.reference(target)["state"], "unverified")
        # A duplicate UUID also fails closed at read/export when the retained
        # source changes behind a stored-current reference.
        with server.connect(target) as connection:
            connection.execute("UPDATE chat_message_references SET state='current'")
        persistence.import_portable_archive(target, archive)
        self.assertEqual(self.reference(target)["state"], "unverified")
        _, records = self.archive_records(persistence.create_portable_archive(target))
        self.assertEqual(next(row for row in records["chats.jsonl"] if row["kind"] == "reference")["state"], "unverified")

    def test_archive_source_uid_mismatch_does_not_bind_identical_text(self):
        self.add_reference()
        def change_uid(manifest, records):
            for row in records["chats.jsonl"]:
                if row["kind"] == "reference":
                    row["document_uid"] = "different-source"
        archive = self.rewrite_archive(persistence.create_portable_archive(self.database), change_uid)
        target = self.root / "uid-import.sqlite3"
        server.initialize_database(target)
        persistence.import_portable_archive(target, archive)
        self.assertEqual(self.reference(target)["state"], "unverified")

    def test_future_archive_and_missing_reference_parent_refuse_without_partial_import(self):
        self.add_reference()
        archive = persistence.create_portable_archive(self.database)
        target = self.root / "invalid-import.sqlite3"
        server.initialize_database(target)
        store = server.CaptureStore(target)
        saved = store.add_unintegrated("simple fact", "Keep this knowledge", "")
        before = store.get(saved)
        def future(manifest, records):
            manifest["format_version"] = persistence.PORTABLE_FORMAT_VERSION + 1
        def missing(manifest, records):
            for record in records["chats.jsonl"]:
                if record["kind"] == "reference":
                    record["document_id"] = 99999
        for transform in (future, missing):
            with self.subTest(transform=transform.__name__):
                with self.assertRaises(persistence.ArchiveError):
                    persistence.import_portable_archive(target, self.rewrite_archive(archive, transform))
                self.assertEqual(store.get(saved), before)
                self.assertEqual(store.list_chats(), [])
                self.assertEqual(store.list_documents(), [])

    def test_reference_hashing_is_cached_per_source_operation(self):
        selection = self.selection()
        self.store.add_chat_message(self.chat["id"], "user", "Many refs", [selection] * 8)
        with patch.object(server, "source_fingerprint", wraps=persistence.source_fingerprint) as fingerprint:
            self.store.get_chat(self.chat["id"])
            self.assertEqual(fingerprint.call_count, 1)
        with patch.object(persistence, "source_fingerprint", wraps=persistence.source_fingerprint) as fingerprint:
            persistence.create_portable_archive(self.database)
            self.assertEqual(fingerprint.call_count, 1)
        with patch.object(server, "source_fingerprint", wraps=persistence.source_fingerprint) as fingerprint:
            self.apply([{"op": "insert", "at": 0, "text": "Prefix "}])
            self.assertEqual(fingerprint.call_count, 2)

    def test_http_chat_response_exposes_reference_and_displayed_source_identity(self):
        self.add_reference()
        application = server.CaptureApplication(self.database)
        http_server = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(application, "test-token"))
        thread = threading.Thread(target=http_server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(http_server.server_close)
        self.addCleanup(http_server.shutdown)
        connection = http.client.HTTPConnection(*http_server.server_address, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", f"/api/chats/{self.chat['id']}", headers={"Authorization": "Bearer test-token"})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        chat = json.loads(response.read())["chat"]
        reference = chat["messages"][0]["references"][0]
        self.assertEqual(reference["source_uid"], chat["document"]["uid"])
        self.assertEqual(reference["source_revision"], chat["document"]["revision"])
        self.assertEqual(reference["state"], "current")

        # Public requests need the original selected quote even for an ordinary
        # immutable document; only trusted internal store callers may omit it.
        document = self.store.add_document("unicode.txt", "😀 Alpha text")
        annotation = {"document_start": 3, "document_end": 8, "note": "An old UTF-16 selection"}
        connection.request("POST", f"/api/documents/{document['id']}/annotations", json.dumps(annotation),
                           headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
        self.assertEqual(self.store.get_document(document["id"])["annotations"], [])

    def test_get_chat_snapshot_stays_coherent_during_concurrent_edit(self):
        self.add_reference()
        entered, release = threading.Event(), threading.Event()
        original_connect = server.connect
        result = {}
        class Cursor:
            def __init__(self, cursor):
                self.cursor = cursor
            def fetchall(self):
                rows = self.cursor.fetchall()
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("Timed out waiting for synthetic edit")
                return rows
        class Connection:
            def __init__(self, connection):
                self.connection = connection
            def __enter__(self):
                self.connection.__enter__()
                return self
            def __exit__(self, *args):
                return self.connection.__exit__(*args)
            def execute(self, query, *args):
                cursor = self.connection.execute(query, *args)
                return Cursor(cursor) if "FROM chat_message_references WHERE chat_message_id" in query else cursor
        def connect(database):
            connection = original_connect(database)
            return Connection(connection) if threading.current_thread().name == "reference-reader" else connection
        def read():
            try:
                result["chat"] = self.store.get_chat(self.chat["id"])
            except Exception as error:
                result["error"] = error
        with patch.object(server, "connect", connect):
            thread = threading.Thread(target=read, name="reference-reader")
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.apply([{"op": "insert", "at": 0, "text": "Added paragraph.\n\n"}])
            finally:
                release.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", result)
        chat = result["chat"]
        reference = chat["messages"][0]["references"][0]
        self.assertEqual(chat["document"]["content"], self.original)
        self.assertEqual(reference["source_revision"], chat["document"]["revision"])
        self.assertEqual(reference["source_fingerprint"], hashlib.sha256(chat["document"]["content"].encode()).hexdigest())
        self.assert_current()


if __name__ == "__main__":
    unittest.main()
