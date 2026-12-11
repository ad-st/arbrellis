# Data format and recovery

Arbrellis treats the SQLite database as its fast local working store and `.arbrellis` as its
portable interchange format. Model weights are never part of either export flow.

## Upgrades

The SQLite `user_version` is the authoritative schema version. When Arbrellis encounters an older
schema, it creates a consistent snapshot in the database directory's `backups/` folder before
running the upgrade and checking database and foreign-key integrity. It refuses to open a schema
newer than the application understands.

Schema 2 adds provenance to saved chat references: the source UUID, source revision, SHA-256 of
the exact UTF-8 source text, and a `current`, `historical`, or `unverified` state. Upgrading a
schema-0 or schema-1 workspace keeps its quotes and offsets but marks existing references
`unverified`; a coincidentally matching current quote cannot establish their original location.

Desktop development and packaged builds use Electron's platform data directory. On first use they
copy the former Linux database from `~/.local/share/arbrellis/` when necessary; the source is left
untouched as a recovery copy.

## Portable archives

An `.arbrellis` file is a ZIP archive with this versioned structure:

```text
manifest.json
checksums.json
documents.jsonl
facts.jsonl
annotations.jsonl
chats.jsonl
positions.jsonl
settings.jsonl
```

`manifest.json` identifies the format version, database schema version, workspace UUID, creation
time, and record counts. `checksums.json` contains SHA-256 digests for every JSON Lines payload.
Every durable integer-backed entity also has a stable UUID, so a repeated merge does not duplicate
it. Archive version 2 preserves explicit chat-reference state and provenance. Arbrellis still reads
version-1 archives, importing their references as unverified without changing their offset units.
Unknown newer archive formats or schemas are refused.

Source selections retain their offsets and exact text. Current verified references can include
surrounding prefix/suffix anchors from the matching source. Historical and unverified references
export only their saved quote as an exact-text anchor; old offsets never generate an anchor from
unrelated live text. Importing a reference against a different retained source UUID, revision, or
content leaves it unresolved instead of silently attaching its quote to matching text elsewhere.

An edit before a current reference shifts its location and updates its source provenance. An edit
through the passage marks the reference historical while preserving the original quote and last
valid locator. Historical and unverified references are snapshots, and later matching text does not
automatically revive their live navigation. References do not protect working-document text from
editing; extracted facts and annotations retain that separate protection.

The current archive includes cached fact embeddings so an imported graph is immediately useful.
Similarity edges and model weights are excluded; the former are invalidated and rebuilt from the
facts after import.

## Import modes

- **Import and merge** keeps the current workspace and adds archive entities that are not already
  present. Stable IDs make importing the same archive again safe.
- **Replace from archive** removes current durable workspace entities, imports the archive, and
  invalidates derived similarity data. Download a database backup first if the current workspace
  may still be needed.

Imports validate the archive layout and every payload checksum before changing the database. The
actual import runs in one SQLite transaction.

## Exact database snapshots

The **Download database backup** action uses SQLite's online backup API, which includes committed
WAL data and produces a consistent `.sqlite3` file. It is best for same-version disaster recovery;
use `.arbrellis` for long-term portability and transfer between installations.

Model downloads live in the model cache and can always be downloaded again. They should not be
backed up as personal knowledge.
