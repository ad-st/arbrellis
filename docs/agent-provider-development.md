# Developing an agent provider

Use the external provider protocol when connecting Arbrellis to a hosted model, an enterprise
gateway, or a local agent runtime. Start with the normative
[protocol](./agent-provider-protocol.md) and the standalone
[example provider](../examples/agent-provider/example_provider.py).

## Implementation checklist

- Implement a small executable that reads one request and writes NDJSON events.
- Keep provider SDKs and company-specific configuration outside the Arbrellis process.
- Apply `system_instructions` using the strongest instruction role supported by the service.
- For a stateless API, send `messages` followed by `prompt`; return `null` for
  `conversation_id` if the service has no useful state identifier.
- For a stateful API, resume `conversation_id` when possible and recover from local history when it
  is missing or expired.
- Stream only user-visible answer text. Return the complete, identical answer in `result`.
- Preserve document command blocks exactly. Arbrellis owns validation and persistence.
- Use the platform's standard credential chain. Never put credentials in the provider manifest,
  protocol output, logs, or the portable Arbrellis archive.
- Convert provider failures into short actionable errors without leaking sensitive details.
- Use a least-privilege identity and make region/model selection explicit where policy requires it.

Copy [the example manifest](../examples/agent-provider/example-provider.json) and adjust its ID,
name, command, and working directory. During source development, point Arbrellis at it with:

```bash
export ARBRELLIS_AGENT_PROVIDER_DIR=/absolute/path/to/provider-manifests
npm run dev
```

When more than one provider is available, Arbrellis asks which one to use when a chat is created.
The choice is stored with that chat and is not silently changed later.

## Handoff for another coding agent

Give the following task to the agent working in the provider's private environment:

> Implement an external conversational provider for Arbrellis protocol version 1. Read
> `docs/agent-provider-protocol.md`, `docs/agent-provider-development.md`, and
> `examples/agent-provider/example_provider.py` before changing code. Keep all vendor SDK,
> authentication, model, region, and organizational policy details inside the external provider;
> do not add them to Arbrellis core. Consume local history plus the authoritative current prompt,
> stream visible deltas, return the complete answer, preserve document-command blocks, and expose
> only safe errors. Authenticate through the environment's native credential chain and never store
> credentials in the manifest. Create a provider manifest and test a new conversation, a second
> turn, state-loss recovery, document-first editing, streaming, and an authorization failure.

The private adapter may be implemented in any language that can read and write NDJSON. It does not
need to import Arbrellis or use Python.

## Security boundary

An external provider is code explicitly trusted by the user and runs with that user's operating
system permissions. The protocol itself provides no filesystem tools and sends only the selected
chat history, current working-document context, references, and instructions. Review an adapter
before registering it and use an absolute executable path for managed installations.

Arbrellis does not manage provider credentials. Removing a manifest disables creation of new chats
with that provider; existing locally stored chats and documents remain readable.
