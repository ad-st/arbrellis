# Agent provider protocol

Arbrellis talks to conversational agents through a provider-neutral subprocess protocol. Provider
implementations are separate executables: they are not imported into the local server and do not
receive database or filesystem access through the protocol.

The protocol name is `arbrellis.agent-provider`; this document defines version `1`.

## Process lifecycle

Arbrellis starts a fresh provider process for each turn. The process:

1. reads exactly one newline-delimited JSON request from standard input;
2. receives EOF on standard input;
3. writes zero or more `delta` events followed by one `result`, or one `error`, to standard output;
4. exits with status zero after a result and nonzero after an error.

Standard output is reserved for protocol events. Diagnostic logs belong on standard error. Arbrellis
inherits the parent environment when it launches the provider, allowing native credential chains
such as AWS SSO without putting secrets in a manifest.

The request line is limited to 32 MiB and each provider event to 4 MiB. Providers should emit
reasonably sized streaming deltas rather than one very large event.

## Turn request

```json
{
  "protocol": "arbrellis.agent-provider",
  "version": 1,
  "type": "turn",
  "request": {
    "conversation_id": "optional-provider-state-id",
    "system_instructions": "Provider-neutral safety and workspace instructions",
    "messages": [
      {"role": "user", "content": "Earlier visible message"},
      {"role": "assistant", "content": "Earlier visible response"}
    ],
    "prompt": "Authoritative current-turn prompt, including the working document contract",
    "metadata": {
      "chat_id": "local-chat-id",
      "mode": "document_first"
    }
  }
}
```

`messages` contains locally stored history before the current user message. Providers that are
stateless should send these messages to their model, followed by `prompt` as the current user
message. Stateful providers may resume `conversation_id`, but must be able to recover using local
history when provider state is unavailable.

`system_instructions` must be applied as the highest provider-supported instruction level. A
provider must not reinterpret or weaken them. `metadata` is optional context; providers must not
depend on unknown keys being present.

The prompt may ask the agent to return an XML-wrapped JSON document-command block. The provider
must return it verbatim in its answer. Arbrellis—not the provider—validates protected ranges,
revisions, and document edits.

### Source offset unit

All source ranges and document commands use zero-based Unicode **code-point** offsets, as in
Python `str` indexing. Ranges are half-open: `start` is included and `end` is excluded. This applies
to document and chat selections, every `source_segments` pair, annotations, references, protected
ranges, and command `at`/`start`/`end` fields. For example, in `😀 Alpha`, `Alpha` occupies `[2:7]`;
the emoji counts as one code point. A flag or joined emoji can contain several code points even
when it appears as one grapheme. Offsets never count UTF-16 code units or UTF-8 bytes.

This documents the existing version 1 Python/storage contract; it does not change the command
format or normalize source text. Browser clients explicitly convert at DOM/JavaScript UTF-16
boundaries and reject boundaries inside a surrogate pair. Existing stored ranges and archive
anchors remain in their original code-point representation; no blanket historical offset repair
is performed.

## Events

Streaming text:

```json
{"type":"delta","text":"A visible fragment"}
```

Successful completion:

```json
{
  "type": "result",
  "conversation_id": "new-or-resumed-provider-state-id",
  "answer": "The complete answer, including any document command block",
  "usage": {"input_tokens": 1200, "output_tokens": 180}
}
```

The complete `answer` is authoritative. It must be non-empty even when deltas were emitted.
`conversation_id` may be `null`. `usage` is an optional provider-defined JSON object and must not
contain secrets.

Failure:

```json
{"type":"error","message":"A safe, actionable error for the user"}
```

Do not include credentials, raw authorization headers, or sensitive SDK diagnostics in errors.

## Provider manifest

Provider manifests are JSON files in the `agent-providers` directory beside the Arbrellis database.
For development, set `ARBRELLIS_AGENT_PROVIDER_DIR` to an explicit directory.

```json
{
  "protocol_version": 1,
  "id": "company-agent",
  "name": "Company agent",
  "command": ["/absolute/path/to/company-agent-provider"],
  "cwd": "/optional/working/directory",
  "capabilities": ["conversation", "streaming", "local-history"]
}
```

The command is executed directly without a shell. Relative executable paths beginning with `./` or
`../`, and a relative `cwd`, are resolved from the manifest directory. Provider IDs are stable stored
identifiers and cannot collide with the built-in `codex` provider.

Do not place API keys, access keys, session tokens, or secret environment values in a manifest.

## Compatibility

Adding optional request fields or event metadata is backward-compatible. Removing fields, changing
their meaning, or adding required behavior needs a new protocol version. A provider must reject a
version it does not implement rather than guessing.
