# Managed source updates on macOS

Arbrellis uses a separate managed-source mechanism until signed and notarized macOS packages are
available. Electron's packaged auto-updater cannot safely update an unsigned source checkout.

## Installation layout

The installer creates:

```text
~/Library/Application Support/Arbrellis/source/
├── repository.git
├── config.json
├── current -> versions/v0.2.0
├── versions/
│   └── v0.2.0/
├── bin/arbrellis
├── bin/arbrellis-rollback
├── update.log
└── launch.log
```

`~/Applications/Arbrellis Source.app` is a small stable launcher pointing at `bin/arbrellis`.
Personal knowledge and downloaded model weights remain in their normal application-data and cache
locations, outside every source version.

## Update process

The desktop checks the latest stable GitHub Release at most once every 24 hours. It never installs
prereleases or an arbitrary branch. Selecting **Update and restart** performs these steps:

1. Fetch the immutable release tag into the managed bare repository.
2. Check that the tag and application version agree.
3. Create a detached Git worktree for the new version.
4. Build a fresh Python virtual environment and install locked Node dependencies.
5. Run the source test suite.
6. Report readiness to the still-running application.
7. After Arbrellis exits, atomically move the `current` symlink and relaunch.

Failure before step 7 leaves the running version unchanged. Only the current and immediately
previous prepared versions are retained to limit disk use. Update diagnostics are written to
`update.log`.

Developers can run `npm run test:upgrade` on any supported development platform. The test performs
a source-version switch and launches the real server against a disposable legacy database, then
checks preserved documents, facts, annotations, chats, graph positions, the migration backup, and
the portable workspace export. It does not require model weights.

## Rollback

Quit Arbrellis, then run:

```sh
"$HOME/Library/Application Support/Arbrellis/source/bin/arbrellis-rollback"
open "$HOME/Applications/Arbrellis Source.app"
```

Pass a version number as the optional first argument when choosing between retained versions.
Application startup will refuse a database created by a newer schema, rather than opening it with
older code. Pre-schema-upgrade database snapshots remain available in the application data
directory's `backups/` folder.

## Development checkouts

Running `npm run dev` remains a development workflow. Arbrellis may report that a release exists,
but it will not rewrite, clean, or switch an ordinary Git checkout. Run the managed installer when
automatic source updates are desired.
