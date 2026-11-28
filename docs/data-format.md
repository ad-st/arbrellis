# Data format and recovery

Arbrellis treats the SQLite database as its fast local working store and `.arbrellis` as its
portable interchange format. Model weights are never part of either export flow.

## Upgrades

The SQLite `user_version` is the authoritative schema version. When Arbrellis encounters an older
schema, it creates a consistent snapshot in the database directory's `backups/` folder before
running the upgrade and checking database and foreign-key integrity. It refuses to open a schema
newer than the application understands.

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
it. Source selections include their offsets plus exact text and surrounding prefix/suffix anchors.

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
