<p align="center">
  <img src="./apps/desktop/assets/icon.png" width="120" alt="Arbrellis">
</p>

<h1 align="center">Arbrellis</h1>

<p align="center"><strong>Your knowledge, growing into a graph.</strong></p>

<p align="center">
  Save the passages and ideas that matter to you. Arbrellis connects them in a private,
  visual workspace while keeping every idea tied to its source.
</p>

<p align="center">
  <a href="https://github.com/ad-st/arbrellis/releases/latest"><strong>Download for Linux</strong></a>
  · <a href="#see-how-your-ideas-connect">How it works</a>
  · <a href="./CONTRIBUTING.md">Contribute</a>
</p>

<p align="center">
  <a href="https://github.com/ad-st/arbrellis/releases/latest"><img alt="Early preview release" src="https://img.shields.io/badge/release-early_preview-6adbb0"></a>
  <a href="./LICENSE"><img alt="Apache 2.0 license" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <img alt="Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20%7C%20macOS-FCC624?logo=linux&logoColor=black">
</p>

> **Early preview:** Arbrellis supports Linux x86-64 packages and running from source on Apple
> Silicon Macs. Its interface may change; use the built-in portable export for important material.

## What is Arbrellis?

Arbrellis is a local-first personal knowledge manager for people who learn from documents and AI
conversations.

Imagine that you are reading about transformers. You highlight one passage about attention and
another about residual connections. Arbrellis turns each passage into a short, editable concept,
places related concepts near one another, and remembers exactly where each idea came from. As you
keep reading, the graph becomes a map of **what you chose to learn**—not an automatically generated
map of an entire document.

The graph is the workspace, not a decorative view added to a notes app. Move concepts where they
make sense to you, open one to revisit its evidence, and rename concepts to merge or separate them.

![Opening a multi-fact concept and returning to the knowledge graph](./docs/assets/graph-demo.gif)

<p align="center"><em>Open a concept to see the individual facts behind it.</em></p>

## Install on Linux

Arbrellis currently provides x86-64 packages. Choose one of the following methods.

### Debian or Ubuntu

Install the tested `.deb` package and launch Arbrellis from your application menu or terminal:

```sh
VERSION=0.2.0
curl -fLO "https://github.com/ad-st/arbrellis/releases/download/v${VERSION}/arbrellis_${VERSION}_amd64.deb"
sudo apt install "./arbrellis_${VERSION}_amd64.deb"
arbrellis
```

### AppImage

The AppImage works across many Linux distributions without installing Arbrellis system-wide:

```sh
VERSION=0.2.0
curl -fLO "https://github.com/ad-st/arbrellis/releases/download/v${VERSION}/Arbrellis-${VERSION}.AppImage"
chmod +x "Arbrellis-${VERSION}.AppImage"
./Arbrellis-${VERSION}.AppImage
```

### Portable archive

Use the portable build when AppImage or FUSE is unavailable. It stays inside the extracted folder:

```sh
VERSION=0.2.0
curl -fLO "https://github.com/ad-st/arbrellis/releases/download/v${VERSION}/arbrellis-${VERSION}-linux-x64.tar.gz"
tar -xzf "arbrellis-${VERSION}-linux-x64.tar.gz"
./Arbrellis-${VERSION}/arbrellis
```

You can also download these files and `SHA256SUMS` from the
[latest release](https://github.com/ad-st/arbrellis/releases/latest).

### Run from source on Linux

This is useful for contributors and distributions without a suitable package. It requires Git,
Python 3.12, and Node.js 22.12 or newer:

```sh
git clone https://github.com/ad-st/arbrellis.git
cd arbrellis
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements/runtime.txt
npm ci
npm run dev
```

## Run on macOS from source

Apple Silicon Macs running macOS 14 or newer are supported. Install Git, Python 3.12, and Node.js
22.12 or newer, then create a managed source installation:

```sh
git clone https://github.com/ad-st/arbrellis.git
cd arbrellis
npm run install:source:mac
open "$HOME/Applications/Arbrellis Source.app"
```

The installer prepares an isolated released version and its dependencies under
`~/Library/Application Support/Arbrellis/source/`. Arbrellis checks GitHub Releases once per day.
When an update is available, open **Data**, choose **Update and restart**, and continue working while
the new version is prepared beside the running one. The switch happens only after its checks pass.
The previous version is retained for rollback.

Intel Macs are not currently supported because the pinned local-model runtime does not provide a
compatible Intel macOS wheel. A signed macOS installer is also not available yet.

Ordinary development clones are never modified automatically. Development setup remains in
[CONTRIBUTING.md](./CONTRIBUTING.md). See [Managed source updates](./docs/source-updates.md) for
storage, rollback, and troubleshooting details.

## Local model setup

On first launch, Arbrellis explains which local models it needs before anything is downloaded. The
recommended Standard setup uses Qwen and BGE (about 3 GB); later facts reuse that local cache. An
optional Enhanced setup adds T5Gemma captions and guides you through its separate Hugging Face
access requirement. You can cancel setup and browse first; integrating a fact will reopen it.

## Keep and move your data

Open **Data** from the lower-left graph controls to:

- export a portable `.arbrellis` archive for upgrades or another computer;
- merge an archive into the current workspace, or replace the workspace from one;
- download an exact SQLite recovery snapshot.

Portable archives preserve documents, source passages, manually entered facts, annotations, chats,
labels, embeddings, and graph positions. Downloaded model weights and rebuildable similarity caches
are deliberately excluded. Arbrellis also creates a dated database backup automatically before a
schema upgrade, and an older app will refuse to open data written by a newer schema.

See [Data format and recovery](./docs/data-format.md) for archive contents and recovery details.

## See how your ideas connect

1. **Keep something worth remembering.** Add a thought directly, or select an exact passage in a
   Markdown or HTML document.
2. **Let Arbrellis place it.** Local models create a short label and position the fact near related
   knowledge.
3. **Shape the map yourself.** Move nodes, edit labels, and undo graph changes without deleting the
   source material.
4. **Return to the evidence.** Open any concept to see the facts and source passages behind it.

When several facts have the same label, Arbrellis groups them into one concept instead of filling
the graph with duplicate nodes. Open that concept to explore its individual facts and their
relationships.

![Opening a source document and following extracted passages into the graph](./docs/assets/document-demo.gif)

<p align="center"><em>Source passages remain connected to their concepts in the graph.</em></p>

## Built around your sources

| Capture | What Arbrellis preserves |
| --- | --- |
| **A fact you type** | Your original statement and its place in the graph |
| **A document passage** | The exact, read-only extract and its source document |
| **An annotation** | Your private note on a passage, separate from the graph |
| **An agent session** | A conversation for coordination and a protected working document for durable knowledge |

Document-focused views temporarily show only the relevant part of your graph. Your full layout
returns exactly as it was when you close the document.

## Local and private by default

Documents, facts, annotations, graph positions, embeddings, and model inference stay on your
computer. The core application does not require an account or a hosted AI service.

Agent chat is optional and requires a separately installed provider plugin. Only chat and its
working-document context are sent to the provider you configure; the rest of Arbrellis continues to
work locally.

Agent integrations use a vendor-neutral subprocess protocol. Codex uses the same boundary as
external enterprise or local adapters; see [agent provider development](./docs/agent-provider-development.md)
for the protocol, example, and implementation handoff.

For the short technical rationale behind the bundled local models, see
[model selection](./docs/model-selection.md).

## Project status

Arbrellis is being developed in public as an early preview. Please use
[GitHub Issues](https://github.com/ad-st/arbrellis/issues) for reproducible bugs and focused feature
proposals.

Want to build or change Arbrellis? Development setup, tests, packaging, and pull-request guidance
live in [CONTRIBUTING.md](./CONTRIBUTING.md).

## License

Arbrellis is licensed under the [Apache License 2.0](./LICENSE). Models downloaded by the application
retain their own licenses and usage terms.
