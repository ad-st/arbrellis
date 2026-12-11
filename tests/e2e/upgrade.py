#!/usr/bin/env python3
"""Exercise a managed source switch and real database upgrade in isolation."""

from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE_MANAGEMENT = (ROOT / "scripts" / "source-management.mjs").as_uri()
sys.path.insert(0, str(ROOT / "src" / "server"))

from workspace_persistence import CURRENT_SCHEMA_VERSION, PORTABLE_FORMAT_VERSION  # noqa: E402


LEGACY_SCHEMA = """
PRAGMA user_version = 0;
CREATE TABLE documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    content TEXT NOT NULL,
    recovered INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE document_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL,
    document_start INTEGER NOT NULL,
    document_end INTEGER NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE chat_threads (
    id TEXT PRIMARY KEY,
    agent_plugin_id TEXT NOT NULL,
    provider_conversation_id TEXT,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE chat_messages (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE chat_message_references (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_message_id TEXT NOT NULL,
    document_id INTEGER NOT NULL,
    document_start INTEGER NOT NULL,
    document_end INTEGER NOT NULL,
    quote TEXT NOT NULL,
    ordinal INTEGER NOT NULL
);
CREATE TABLE chat_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_message_id TEXT NOT NULL,
    message_start INTEGER NOT NULL,
    message_end INTEGER NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE citations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    highlight TEXT NOT NULL,
    context TEXT NOT NULL,
    label TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    embedding BLOB NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE graph_positions (
    citation_id INTEGER PRIMARY KEY,
    x REAL NOT NULL,
    y REAL NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def reserve_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def request_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.loads(response.read())


def wait_for_health(origin: str, process: subprocess.Popen[str]) -> None:
    # A clean Apple Silicon runner can spend over 30 seconds importing the
    # native ML stack before the HTTP server starts accepting connections.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = process.stdout.read() if process.stdout else ""
            raise RuntimeError(f"Upgraded server exited early.\n{output}")
        try:
            if request_json(f"{origin}/api/health").get("status") == "ok":
                return
        except (OSError, urllib.error.URLError):
            time.sleep(0.15)
    raise RuntimeError("Upgraded server did not become healthy.")


def create_legacy_database(database: Path) -> None:
    content = "PagedAttention stores KV cache pages without requiring contiguous memory."
    with sqlite3.connect(database) as connection:
        connection.executescript(LEGACY_SCHEMA)
        document_id = connection.execute(
            "INSERT INTO documents(name, content) VALUES (?, ?)",
            ("serving.md", content),
        ).lastrowid
        connection.execute(
            "INSERT INTO document_annotations(document_id, document_start, document_end, note) VALUES (?, 0, 14, ?)",
            (document_id, "Important serving idea"),
        )
        connection.execute(
            "INSERT INTO chat_threads(id, agent_plugin_id, title) VALUES ('chat-1', 'fixture', 'Serving research')"
        )
        connection.execute(
            "INSERT INTO chat_messages(id, chat_id, role, content, ordinal) VALUES ('message-1', 'chat-1', 'assistant', ?, 0)",
            (content,),
        )
        connection.execute(
            """INSERT INTO chat_message_references(
                   chat_message_id, document_id, document_start, document_end, quote, ordinal
               ) VALUES ('message-1', ?, 0, 14, ?, 0)""",
            (document_id, content[:14]),
        )
        connection.execute(
            "INSERT INTO chat_annotations(chat_message_id, message_start, message_end, note) VALUES ('message-1', 0, 14, ?)",
            ("Connect this to quantization",),
        )
        fact_id = connection.execute(
            """INSERT INTO citations(
                   source, highlight, context, label, embedding_model, embedding
               ) VALUES ('simple fact', ?, '', 'paged attention', 'fixture-embedding', ?)""",
            (content, struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)),
        ).lastrowid
        connection.execute(
            "INSERT INTO graph_positions(citation_id, x, y) VALUES (?, ?, ?)",
            (fact_id, 0.25, -0.5),
        )


def switch_managed_version(managed_root: Path, version_directory: Path) -> None:
    script = (
        f"import {{ switchCurrent }} from {json.dumps(SOURCE_MANAGEMENT)}; "
        f"switchCurrent({json.dumps(str(managed_root))}, {json.dumps(str(version_directory))});"
    )
    subprocess.run(
        ["node", "--input-type=module", "--eval", script],
        cwd=ROOT,
        check=True,
    )


def assert_upgraded(database: Path, backup: Path, archive: bytes) -> None:
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        assert connection.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
        document = connection.execute("SELECT * FROM documents WHERE name = 'serving.md'").fetchone()
        assert document and document["content"].startswith("PagedAttention") and document["uid"]
        fact = connection.execute("SELECT * FROM citations WHERE label = 'paged attention'").fetchone()
        assert fact and fact["highlight"].startswith("PagedAttention") and fact["uid"]
        assert connection.execute("SELECT note FROM document_annotations").fetchone()[0] == "Important serving idea"
        assert connection.execute("SELECT note FROM chat_annotations").fetchone()[0] == "Connect this to quantization"
        assert connection.execute("SELECT title FROM chat_threads").fetchone()[0] == "Serving research"
        reference = connection.execute("SELECT * FROM chat_message_references").fetchone()
        assert reference["state"] == "unverified"
        assert reference["source_uid"] is None
        assert reference["source_revision"] is None
        assert reference["source_fingerprint"] is None
        position = connection.execute("SELECT x, y FROM graph_positions").fetchone()
        assert tuple(position) == (0.25, -0.5)
    with sqlite3.connect(backup) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM citations").fetchone()[0] == 1
        assert "uid" not in {row[1] for row in connection.execute("PRAGMA table_info(citations)")}
        assert "state" not in {row[1] for row in connection.execute("PRAGMA table_info(chat_message_references)")}
    with zipfile.ZipFile(BytesIO(archive)) as exported:
        manifest = json.loads(exported.read("manifest.json"))
        assert manifest["schema_version"] == CURRENT_SCHEMA_VERSION
        assert manifest["format_version"] == PORTABLE_FORMAT_VERSION
        assert manifest["counts"]["documents"] == 1
        assert manifest["counts"]["facts"] == 1
        assert manifest["counts"]["annotations"] == 2
        assert manifest["counts"]["chats"] == 1


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="arbrellis-upgrade-e2e-") as temporary:
        root = Path(temporary)
        managed = root / "managed-source"
        old_version = managed / "versions" / "v0.1.1"
        new_version = managed / "versions" / "v0.1.2"
        old_version.mkdir(parents=True)
        new_version.mkdir(parents=True)
        (new_version / "src").symlink_to(ROOT / "src", target_is_directory=True)
        switch_managed_version(managed, old_version)

        data = root / "application-data"
        data.mkdir()
        database = data / "knowledge-captures.sqlite3"
        create_legacy_database(database)
        switch_managed_version(managed, new_version)
        assert (managed / "current").resolve() == new_version.resolve()

        port = reserve_port()
        origin = f"http://127.0.0.1:{port}"
        environment = {
            **os.environ,
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_CACHE_HOME": str(root / "cache"),
        }
        server = subprocess.Popen(
            [
                sys.executable,
                str(managed / "current" / "src" / "server" / "document_capture_server.py"),
                "--host", "127.0.0.1",
                "--port", str(port),
                "--db", str(database),
            ],
            cwd=ROOT,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            wait_for_health(origin, server)
            documents = request_json(f"{origin}/api/documents")
            facts = request_json(f"{origin}/api/citations?summary=1&limit=50&offset=0")
            chats = request_json(f"{origin}/api/chats")
            assert documents["total"] == 1 and documents["documents"][0]["name"] == "serving.md"
            assert facts["total"] == 1 and facts["citations"][0]["label"] == "paged attention"
            assert chats["total"] == 1 and chats["chats"][0]["title"] == "Serving research"
            with urllib.request.urlopen(f"{origin}/api/workspace/export", timeout=10) as response:
                archive = response.read()
        finally:
            if server.poll() is None:
                server.send_signal(signal.SIGINT)
            output, _ = server.communicate(timeout=15)
            if server.returncode not in (0, -signal.SIGINT):
                raise RuntimeError(f"Upgraded server failed.\n{output}")

        backups = list((data / "backups").glob("*.sqlite3"))
        assert len(backups) == 1
        assert_upgraded(database, backups[0], archive)
        print("Managed source switch and data-preserving upgrade passed.")


if __name__ == "__main__":
    main()
