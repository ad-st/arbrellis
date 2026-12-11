"""Versioning, backups, and portable workspace archives for Arbrellis."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sqlite3
import tempfile
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable


CURRENT_SCHEMA_VERSION = 2
PORTABLE_FORMAT = "arbrellis-workspace"
PORTABLE_FORMAT_VERSION = 2
MAX_ARCHIVE_BYTES = 250 * 1024 * 1024


class DatabaseVersionError(RuntimeError):
    """Raised when an app is too old to safely open a database."""


class ArchiveError(ValueError):
    """Raised when a portable archive is invalid or unsupported."""


def source_fingerprint(content: str) -> str:
    """Identify the exact stored source text, without Unicode normalization."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def reference_state(
    reference: dict[str, Any], document: dict[str, Any] | None, *, fingerprint: str | None = None
) -> str:
    """Expose live navigation only for explicitly tracked, matching provenance."""
    state = reference.get("state", "unverified")
    if state != "current":
        return state if state in {"historical", "unverified"} else "unverified"
    if document is None:
        return "unverified"
    content = document.get("content")
    start, end = reference.get("document_start"), reference.get("document_end")
    revision = reference.get("source_revision")
    if (
        not isinstance(content, str)
        or type(start) is not int or type(end) is not int
        or start < 0 or end <= start or end > len(content)
        or type(revision) is not int
        or revision != document.get("revision", 0)
        or reference.get("source_uid") != document.get("uid")
        or not reference.get("source_uid")
        or reference.get("source_fingerprint") != (fingerprint if fingerprint is not None else source_fingerprint(content))
        or content[start:end] != reference.get("quote")
        or (reference.get("document_uid") is not None
            and reference["document_uid"] != document.get("uid"))
    ):
        return "unverified"
    return "current"


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


def _backup_to(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with _connect(source) as source_connection, sqlite3.connect(destination) as target:
        source_connection.backup(target)


def prepare_database_upgrade(db_path: Path, supported_version: int) -> Path | None:
    """Validate a database and create a consistent backup before an upgrade."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    with _connect(db_path) as connection:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version > supported_version:
        raise DatabaseVersionError(
            f"This database uses schema {version}, but this Arbrellis build supports "
            f"schema {supported_version}. Install a newer Arbrellis build."
        )
    if version == supported_version:
        return None
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup = db_path.parent / "backups" / (
        f"{db_path.stem}.before-schema-{supported_version}.{timestamp}.sqlite3"
    )
    suffix = 1
    while backup.exists():
        backup = backup.with_name(f"{backup.stem}.{suffix}{backup.suffix}")
        suffix += 1
    _backup_to(db_path, backup)
    return backup


def migrate_database_location(legacy_path: Path, current_path: Path) -> bool:
    """Copy a legacy database once without removing the recoverable source."""
    if current_path.exists() or not legacy_path.exists() or legacy_path.stat().st_size == 0:
        return False
    _backup_to(legacy_path, current_path)
    return True


def backup_database_bytes(db_path: Path) -> bytes:
    """Return a consistent SQLite snapshot, including committed WAL changes."""
    with tempfile.TemporaryDirectory(prefix="arbrellis-backup-") as directory:
        target = Path(directory) / "workspace.sqlite3"
        _backup_to(db_path, target)
        return target.read_bytes()


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"$binary": base64.b64encode(value).decode("ascii")}
    return value


def _decode_value(value: Any) -> Any:
    if isinstance(value, dict) and set(value) == {"$binary"}:
        return base64.b64decode(str(value["$binary"]), validate=True)
    return value


def _rows(connection: sqlite3.Connection, query: str) -> list[dict[str, Any]]:
    return [{key: _json_value(row[key]) for key in row.keys()} for row in connection.execute(query)]


def _jsonl(records: Iterable[dict[str, Any]]) -> bytes:
    return b"".join(
        (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        for record in records
    )


def _add_text_anchors(records: list[dict[str, Any]], documents: dict[int, str], *, start_key: str, end_key: str, document_key: str) -> None:
    for record in records:
        document_id = record.get(document_key)
        start = record.get(start_key)
        end = record.get(end_key)
        content = documents.get(int(document_id)) if document_id is not None else None
        if content is None or not isinstance(start, int) or not isinstance(end, int):
            continue
        record["text_anchor"] = {
            "exact": content[start:end],
            "prefix": content[max(0, start - 64):start],
            "suffix": content[end:end + 64],
        }


def create_portable_archive(db_path: Path) -> bytes:
    """Export durable knowledge plus optional embeddings into a portable archive."""
    with _connect(db_path) as connection:
        connection.execute("BEGIN")
        documents = _rows(connection, "SELECT * FROM documents ORDER BY id")
        documents_by_id = {int(row["id"]): row for row in documents}
        document_text = {int(row["id"]): str(row["content"]) for row in documents}
        facts = _rows(connection, "SELECT * FROM citations ORDER BY id")
        document_annotations = _rows(connection, "SELECT * FROM document_annotations ORDER BY id")
        chat_annotations = _rows(connection, "SELECT * FROM chat_annotations ORDER BY id")
        references = _rows(connection, "SELECT * FROM chat_message_references ORDER BY id")
        fingerprints = {
            document_id: source_fingerprint(str(documents_by_id[document_id]["content"]))
            for document_id in {int(row["document_id"]) for row in references if row["state"] == "current"}
            if document_id in documents_by_id
        }
        messages = _rows(connection, "SELECT * FROM chat_messages ORDER BY chat_id, ordinal")
        _add_text_anchors(facts, document_text, start_key="document_start", end_key="document_end", document_key="document_id")
        _add_text_anchors(document_annotations, document_text, start_key="document_start", end_key="document_end", document_key="document_id")
        for reference in references:
            document = documents_by_id.get(int(reference["document_id"]))
            reference["state"] = reference_state(reference, document, fingerprint=fingerprints.get(int(reference["document_id"])))
            # A historical/unverified quote is still a saved snapshot. Its old
            # offsets must never manufacture an anchor from unrelated live text.
            reference["text_anchor"] = {"exact": reference["quote"]}
            if reference["state"] == "current":
                _add_text_anchors([reference], document_text, start_key="document_start", end_key="document_end", document_key="document_id")
        message_text = {str(row["id"]): str(row["content"]) for row in messages}
        for record in chat_annotations:
            content = message_text.get(str(record.get("chat_message_id")))
            start, end = record.get("message_start"), record.get("message_end")
            if content is not None and isinstance(start, int) and isinstance(end, int):
                record["text_anchor"] = {
                    "exact": content[start:end],
                    "prefix": content[max(0, start - 64):start],
                    "suffix": content[end:end + 64],
                }

        doc_uids = {int(row["id"]): row["uid"] for row in documents}
        fact_uids = {int(row["id"]): row["uid"] for row in facts}
        for record in facts + document_annotations + references:
            if record.get("document_id") is not None:
                record["document_uid"] = doc_uids.get(int(record["document_id"]))
        threads = _rows(connection, "SELECT * FROM chat_threads ORDER BY created_at, id")
        for thread in threads:
            if thread.get("workspace_document_id") is not None:
                thread["workspace_document_uid"] = doc_uids.get(int(thread["workspace_document_id"]))
        chats = (
            [{"kind": "thread", **row} for row in threads]
            + [{"kind": "message", **row} for row in messages]
            + [{"kind": "reference", **row} for row in references]
        )
        annotations = (
            [{"kind": "document", **row} for row in document_annotations]
            + [{"kind": "chat", **row} for row in chat_annotations]
        )
        positions = []
        for table, kind in (("graph_positions", "graph"), ("fact_positions", "fact")):
            for row in _rows(connection, f"SELECT * FROM {table} ORDER BY citation_id"):
                row["kind"] = kind
                row["citation_uid"] = fact_uids.get(int(row["citation_id"]))
                positions.append(row)
        settings = _rows(
            connection,
            "SELECT key, value FROM app_settings WHERE key IN ('workspace_id', 'model_profile') ORDER BY key",
        )
        workspace_id = next((row["value"] for row in settings if row["key"] == "workspace_id"), str(uuid.uuid4()))
        files = {
            "documents.jsonl": _jsonl(documents),
            "facts.jsonl": _jsonl(facts),
            "annotations.jsonl": _jsonl(annotations),
            "chats.jsonl": _jsonl(chats),
            "positions.jsonl": _jsonl(positions),
            "settings.jsonl": _jsonl(settings),
        }
        checksums = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}
        manifest = {
            "format": PORTABLE_FORMAT,
            "format_version": PORTABLE_FORMAT_VERSION,
            "schema_version": CURRENT_SCHEMA_VERSION,
            "workspace_id": workspace_id,
            "created_at": datetime.now(UTC).isoformat(),
            "counts": {
                "documents": len(documents),
                "facts": len(facts),
                "annotations": len(annotations),
                "chats": len(threads),
            },
        }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        archive.writestr("checksums.json", json.dumps(checksums, indent=2) + "\n")
        for name, body in files.items():
            archive.writestr(name, body)
    return output.getvalue()


def _read_archive(data: bytes) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise ArchiveError("Archive is empty or too large.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            expected = {"manifest.json", "checksums.json", "documents.jsonl", "facts.jsonl", "annotations.jsonl", "chats.jsonl", "positions.jsonl", "settings.jsonl"}
            if names != expected or any("/" in name or "\\" in name for name in names):
                raise ArchiveError("Archive contains unexpected files.")
            if sum(item.file_size for item in archive.infolist()) > MAX_ARCHIVE_BYTES:
                raise ArchiveError("Expanded archive is too large.")
            manifest = json.loads(archive.read("manifest.json"))
            checksums = json.loads(archive.read("checksums.json"))
            if (manifest.get("format") != PORTABLE_FORMAT
                or type(manifest.get("format_version")) is not int
                or manifest["format_version"] not in {1, PORTABLE_FORMAT_VERSION}):
                raise ArchiveError("Unsupported Arbrellis archive format.")
            if (type(manifest.get("schema_version")) is not int
                or manifest["schema_version"] > CURRENT_SCHEMA_VERSION):
                raise ArchiveError("Unsupported Arbrellis archive schema.")
            result: dict[str, list[dict[str, Any]]] = {}
            for name in sorted(expected - {"manifest.json", "checksums.json"}):
                body = archive.read(name)
                if hashlib.sha256(body).hexdigest() != checksums.get(name):
                    raise ArchiveError(f"Checksum mismatch for {name}.")
                result[name] = [json.loads(line) for line in body.decode("utf-8").splitlines() if line]
            return manifest, result
    except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        if isinstance(error, ArchiveError):
            raise
        raise ArchiveError("Invalid Arbrellis archive.") from error


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in connection.execute(f"PRAGMA table_info({table})")}


def _insert(connection: sqlite3.Connection, table: str, record: dict[str, Any], *, omit_id: bool = True) -> int:
    allowed = _columns(connection, table)
    values = {key: _decode_value(value) for key, value in record.items() if key in allowed and not (omit_id and key == "id")}
    keys = list(values)
    placeholders = ",".join("?" for _ in keys)
    cursor = connection.execute(
        f"INSERT INTO {table} ({','.join(keys)}) VALUES ({placeholders})",
        tuple(values[key] for key in keys),
    )
    return int(cursor.lastrowid)


def _existing_id(connection: sqlite3.Connection, table: str, key: str, value: Any) -> int | str | None:
    row = connection.execute(f"SELECT id FROM {table} WHERE {key} = ?", (value,)).fetchone()
    return row["id"] if row else None


def import_portable_archive(db_path: Path, data: bytes, mode: str = "merge") -> dict[str, Any]:
    """Merge or replace durable workspace data from a validated archive."""
    if mode not in {"merge", "replace"}:
        raise ArchiveError("Import mode must be merge or replace.")
    manifest, files = _read_archive(data)
    imported = {"documents": 0, "facts": 0, "annotations": 0, "chats": 0}
    skipped = 0
    with _connect(db_path) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if mode == "replace":
                for table in (
                    "graph_history", "graph_positions", "fact_positions",
                    "chat_message_references", "chat_annotations", "chat_messages", "chat_threads",
                    "document_edit_events", "document_annotations", "citations", "documents",
                    "concept_similarities", "concept_similarity_dirty", "concept_similarity_state",
                    "fact_similarity_edges", "fact_similarity_dirty", "fact_similarity_state",
                ):
                    connection.execute(f"DELETE FROM {table}")

            document_map: dict[int, int] = {}
            incoming_documents: dict[int, dict[str, Any]] = {}
            conflicting_documents: set[int] = set()
            incoming_fingerprints: dict[int, str] = {}
            retained_fingerprints: dict[int, str] = {}
            retained_documents: dict[int, dict[str, Any]] = {}
            for record in files["documents.jsonl"]:
                old_id = int(record["id"])
                incoming_documents[old_id] = record
                existing = _existing_id(connection, "documents", "uid", record["uid"])
                if existing is not None:
                    document_map[old_id] = int(existing)
                    retained = dict(connection.execute(
                        "SELECT uid, content, revision FROM documents WHERE id = ?", (existing,)
                    ).fetchone())
                    retained_documents[int(existing)] = retained
                    if retained["content"] != record["content"] or retained["revision"] != record.get("revision", 0):
                        conflicting_documents.add(old_id)
                    skipped += 1
                else:
                    document_map[old_id] = _insert(connection, "documents", record)
                    retained_documents[document_map[old_id]] = record
                    imported["documents"] += 1

            chats = files["chats.jsonl"]
            for record in (row for row in chats if row.get("kind") == "thread"):
                if connection.execute("SELECT 1 FROM chat_threads WHERE id = ?", (record["id"],)).fetchone():
                    skipped += 1
                    continue
                record = dict(record)
                record["workspace_document_id"] = document_map.get(record.get("workspace_document_id"))
                _insert(connection, "chat_threads", record, omit_id=False)
                imported["chats"] += 1
            for record in (row for row in chats if row.get("kind") == "message"):
                if connection.execute("SELECT 1 FROM chat_messages WHERE id = ?", (record["id"],)).fetchone():
                    skipped += 1
                    continue
                if connection.execute("SELECT 1 FROM chat_threads WHERE id = ?", (record["chat_id"],)).fetchone():
                    _insert(connection, "chat_messages", record, omit_id=False)

            fact_map: dict[int, int] = {}
            for record in files["facts.jsonl"]:
                old_id = int(record["id"])
                existing = _existing_id(connection, "citations", "uid", record["uid"])
                if existing is not None:
                    fact_map[old_id] = int(existing)
                    skipped += 1
                else:
                    record = dict(record)
                    record["document_id"] = document_map.get(record.get("document_id"))
                    if record.get("chat_message_id") and not connection.execute(
                        "SELECT 1 FROM chat_messages WHERE id = ?", (record["chat_message_id"],)
                    ).fetchone():
                        record["chat_message_id"] = None
                    fact_map[old_id] = _insert(connection, "citations", record)
                    imported["facts"] += 1

            for record in files["annotations.jsonl"]:
                record = dict(record)
                kind = record.pop("kind", None)
                table = "document_annotations" if kind == "document" else "chat_annotations"
                if _existing_id(connection, table, "uid", record["uid"]) is not None:
                    skipped += 1
                    continue
                if kind == "document":
                    record["document_id"] = document_map.get(record.get("document_id"))
                elif not connection.execute("SELECT 1 FROM chat_messages WHERE id = ?", (record.get("chat_message_id"),)).fetchone():
                    continue
                _insert(connection, table, record)
                imported["annotations"] += 1

            for record in (row for row in chats if row.get("kind") == "reference"):
                if _existing_id(connection, "chat_message_references", "uid", record["uid"]) is not None:
                    skipped += 1
                    continue
                record = dict(record)
                old_document_id = record.get("document_id")
                record["document_id"] = document_map.get(old_document_id)
                if manifest["format_version"] == 1:
                    # V1 contains no evidence of whether its offsets ever
                    # tracked the original quote through working-document edits.
                    record.update(state="unverified", source_uid=None, source_revision=None, source_fingerprint=None)
                elif record.get("state") == "current":
                    incoming = incoming_documents.get(old_document_id)
                    retained = retained_documents.get(record["document_id"])
                    if incoming is not None and old_document_id not in incoming_fingerprints:
                        incoming_fingerprints[old_document_id] = source_fingerprint(str(incoming["content"]))
                    if retained is not None and record["document_id"] not in retained_fingerprints:
                        retained_fingerprints[record["document_id"]] = source_fingerprint(str(retained["content"]))
                    if (
                        not record.get("document_uid")
                        or old_document_id in conflicting_documents
                        or reference_state(record, incoming, fingerprint=incoming_fingerprints.get(old_document_id)) != "current"
                        or reference_state(record, retained,
                                           fingerprint=retained_fingerprints.get(record["document_id"])) != "current"
                    ):
                        record["state"] = "unverified"
                elif record.get("state") not in {"historical", "unverified"}:
                    record["state"] = "unverified"
                if record["document_id"] and connection.execute(
                    "SELECT 1 FROM chat_messages WHERE id = ?", (record.get("chat_message_id"),)
                ).fetchone():
                    _insert(connection, "chat_message_references", record)
                else:
                    raise ArchiveError("A saved chat reference is missing its source or message.")

            for record in files["positions.jsonl"]:
                citation_id = fact_map.get(record.get("citation_id"))
                table = "graph_positions" if record.get("kind") == "graph" else "fact_positions"
                if citation_id is not None:
                    connection.execute(
                        f"INSERT INTO {table}(citation_id,x,y,updated_at) VALUES (?,?,?,?) "
                        "ON CONFLICT(citation_id) DO UPDATE SET x=excluded.x,y=excluded.y,updated_at=excluded.updated_at",
                        (citation_id, record["x"], record["y"], record.get("updated_at") or datetime.now(UTC).isoformat()),
                    )
            if mode == "replace":
                connection.execute("DELETE FROM app_settings WHERE key IN ('workspace_id', 'model_profile')")
                for setting in files["settings.jsonl"]:
                    connection.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES (?,?)", (setting["key"], setting["value"]))
            connection.execute("DELETE FROM concept_similarities")
            connection.execute("DELETE FROM fact_similarity_edges")
            connection.execute("DELETE FROM concept_similarity_state")
            connection.execute("DELETE FROM fact_similarity_state")
            connection.execute(
                "INSERT OR IGNORE INTO concept_similarity_dirty(embedding_model,label) "
                "SELECT DISTINCT embedding_model,label FROM citations WHERE embedding_model != '' AND label != ''"
            )
            connection.execute(
                "INSERT OR IGNORE INTO fact_similarity_dirty(embedding_model,label) "
                "SELECT DISTINCT embedding_model,label FROM citations WHERE embedding_model != '' AND label != ''"
            )
    return {"mode": mode, "workspace_id": manifest.get("workspace_id"), "imported": imported, "skipped": skipped}
