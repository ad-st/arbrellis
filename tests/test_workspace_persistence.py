import sqlite3
import sys
import tempfile
import unittest
import uuid
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "server"))

from document_capture_server import connect, initialize_database  # noqa: E402
from workspace_persistence import (  # noqa: E402
    CURRENT_SCHEMA_VERSION,
    DatabaseVersionError,
    create_portable_archive,
    import_portable_archive,
    migrate_database_location,
)


class WorkspacePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_upgrade_creates_one_backup_and_stable_ids(self):
        database = self.root / "workspace.sqlite3"
        initialize_database(database)
        with connect(database) as connection:
            connection.execute("INSERT INTO documents(name, content) VALUES ('Notes', 'Durable text')")
            connection.execute("PRAGMA user_version = 0")

        backup = initialize_database(database)
        self.assertIsNotNone(backup)
        self.assertTrue(backup.is_file())
        self.assertIsNone(initialize_database(database))
        with connect(database) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION)
            uid = connection.execute("SELECT uid FROM documents WHERE name = 'Notes'").fetchone()[0]
            uuid.UUID(uid)

    def test_newer_database_is_refused(self):
        database = self.root / "future.sqlite3"
        initialize_database(database)
        with sqlite3.connect(database) as connection:
            connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION + 1}")
        with self.assertRaises(DatabaseVersionError):
            initialize_database(database)

    def test_portable_archive_round_trip_and_idempotent_merge(self):
        source = self.root / "source.sqlite3"
        target = self.root / "target.sqlite3"
        initialize_database(source)
        initialize_database(target)
        with connect(source) as connection:
            document_id = connection.execute(
                "INSERT INTO documents(name, content) VALUES (?, ?)",
                ("Attention.md", "Attention connects queries to relevant values."),
            ).lastrowid
            fact_id = connection.execute(
                """INSERT INTO citations(
                       source, highlight, context, label, embedding_model, embedding,
                       document_id, document_start, document_end
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "Attention.md",
                    "Attention connects queries to relevant values.",
                    "",
                    "attention",
                    "test-model",
                    b"\x00\x01\x02\x03",
                    document_id,
                    0,
                    47,
                ),
            ).lastrowid
            connection.execute(
                "INSERT INTO document_annotations(document_id, document_start, document_end, note) VALUES (?, 0, 9, ?)",
                (document_id, "Core mechanism"),
            )
            connection.execute(
                "INSERT INTO graph_positions(citation_id, x, y) VALUES (?, .25, -.5)",
                (fact_id,),
            )

        archive = create_portable_archive(source)
        result = import_portable_archive(target, archive, "replace")
        self.assertEqual(result["imported"]["documents"], 1)
        self.assertEqual(result["imported"]["facts"], 1)
        with connect(target) as connection:
            self.assertEqual(connection.execute("SELECT content FROM documents").fetchone()[0], "Attention connects queries to relevant values.")
            self.assertEqual(connection.execute("SELECT embedding FROM citations").fetchone()[0], b"\x00\x01\x02\x03")
            self.assertEqual(connection.execute("SELECT note FROM document_annotations").fetchone()[0], "Core mechanism")
            self.assertEqual(connection.execute("SELECT x FROM graph_positions").fetchone()[0], .25)

        merged = import_portable_archive(target, archive, "merge")
        self.assertGreaterEqual(merged["skipped"], 3)
        with connect(target) as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM documents").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM citations").fetchone()[0], 1)

    def test_legacy_location_copy_is_non_destructive(self):
        legacy = self.root / "legacy.sqlite3"
        current = self.root / "current" / "workspace.sqlite3"
        initialize_database(legacy)
        with connect(legacy) as connection:
            connection.execute("INSERT INTO documents(name, content) VALUES ('Old', 'Still here')")
        self.assertTrue(migrate_database_location(legacy, current))
        self.assertTrue(legacy.exists())
        self.assertFalse(migrate_database_location(legacy, current))
        with connect(current) as connection:
            self.assertEqual(connection.execute("SELECT content FROM documents").fetchone()[0], "Still here")


if __name__ == "__main__":
    unittest.main()
