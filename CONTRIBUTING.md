# Contributing to Arbrellis

Arbrellis is an early-stage project. Open an issue before substantial behavior or design changes,
and never commit user documents, databases, credentials, model caches, or build output.

By contributing, you agree that your contribution is licensed under Apache-2.0.

## Requirements

- Node.js 22.12 or newer
- Python 3.12
- Apple Silicon and macOS 14 or newer when developing on macOS
- An authenticated Codex CLI only when testing chat

## Development setup

```sh
python -m venv .venv
.venv/bin/python -m pip install -r requirements/runtime.txt
source .venv/bin/activate
npm install
npm run dev
```

On Apple Silicon macOS, install `requirements/runtime-macos.txt` instead of
`requirements/runtime.txt`. On Windows, activate `.venv\Scripts\activate` instead. Set
`ARBRELLIS_PYTHON=/absolute/path/to/python` to override interpreter discovery.

The first integration opens the model-setup flow for Qwen3-0.6B and BGE-large-en-v1.5. Model weights
and personal databases do not belong in this repository. To test the Enhanced profile, accept the
T5Gemma terms on Hugging Face and authenticate with `hf auth login`. The
`ARBRELLIS_ENABLE_T5GEMMA=1` environment variable remains available for development overrides.

## Verification

Run the source checks before submitting a change:

```sh
npm run check
```

To exercise the upgrade path on its own:

```sh
npm run test:upgrade
```

This end-to-end test creates a disposable legacy database and two fake managed-source versions,
switches to the new version, starts the real server, and verifies migrated data through both the
HTTP API and a portable export. It also verifies that the untouched pre-upgrade backup remains
usable. It downloads no models and never opens personal Arbrellis data.

For interface changes, install Playwright's browser once and run the deterministic UI suite:

```sh
npx playwright install chromium
npm run test:ui
npm run test:ui:headed
```

The suite uses a disposable fixture database, downloads no models, and does not touch personal
Arbrellis data. Failed tests retain screenshots, video, and a Playwright trace under
`test-results/`. Include a short recording or before/after screenshots with visible interface
changes.

## Linux packages

```sh
.venv/bin/python -m pip install -r requirements/build.txt
npm run build:server
npm run dist:linux
```

The build produces an AppImage, Debian package, portable archive, and `SHA256SUMS`. Installers and
frozen runtimes are release artifacts and must not be committed.

The [Linux release workflow](./.github/workflows/release-linux.yml) builds on Ubuntu, verifies
checksums on a clean runner, tests the frozen backend, installs the `.deb`, and opens the installed
application under Xvfb. For a `v*` tag it also creates a managed source installation on a macOS
runner and launches that installation before publishing. A manual workflow run builds and tests
without publishing. A tag publishes only after both platform smoke paths succeed.

## macOS packages

On an Apple Silicon Mac:

```sh
.venv/bin/python -m pip install -r requirements/build-macos.txt
npm run build:server
npm run dist:mac
```

The [macOS build workflow](./.github/workflows/build-macos.yml) performs the same native build on an
Apple Silicon runner, verifies its checksums, and smoke-tests both the frozen backend and packaged
desktop application. It currently runs manually and uploads short-lived unsigned DMG and ZIP test
artifacts. Do not publish them as a release: public macOS distribution requires Developer ID signing
and Apple notarization.

The public source-install path is intentionally separate from a development checkout. Test its pure
version and symlink helpers through `npm run check`; run `npm run install:source:mac` only on an
Apple Silicon Mac and preferably with `ARBRELLIS_SOURCE_ROOT` pointing at a disposable directory.
The updater accepts only stable GitHub Release tags and must keep the currently running version
untouched until the new version has passed its checks.

## Pull requests

1. Explain the user-visible behavior or design decision.
2. Keep the change focused and preserve unrelated local work.
3. Run `npm run check` and any relevant UI tests.
4. Include a short recording or before/after screenshots for interface changes.
