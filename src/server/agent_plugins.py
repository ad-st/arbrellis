"""Provider-neutral conversational-agent protocol and plugin registry."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TextIO


AGENT_PROVIDER_PROTOCOL = "arbrellis.agent-provider"
AGENT_PROVIDER_PROTOCOL_VERSION = 1
MAX_PROVIDER_REQUEST_BYTES = 32 * 1024 * 1024
MAX_PROVIDER_EVENT_BYTES = 4 * 1024 * 1024
DeltaCallback = Callable[[str], None]


@dataclass(frozen=True)
class AgentMessage:
    role: str
    content: str

    def to_payload(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}

    @classmethod
    def from_payload(cls, payload: object) -> AgentMessage:
        if not isinstance(payload, dict):
            raise ValueError("Agent messages must be JSON objects.")
        role = str(payload.get("role", ""))
        content = payload.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str):
            raise ValueError("Agent messages require a user/assistant role and text content.")
        return cls(role, content)


@dataclass(frozen=True)
class AgentTurnRequest:
    conversation_id: str | None
    system_instructions: str
    messages: tuple[AgentMessage, ...]
    prompt: str
    metadata: dict[str, object] = field(default_factory=dict)

    def to_payload(self) -> dict[str, object]:
        return {
            "conversation_id": self.conversation_id,
            "system_instructions": self.system_instructions,
            "messages": [message.to_payload() for message in self.messages],
            "prompt": self.prompt,
            "metadata": self.metadata,
        }

    @classmethod
    def from_payload(cls, payload: object) -> AgentTurnRequest:
        if not isinstance(payload, dict):
            raise ValueError("Agent turn request must be a JSON object.")
        conversation_id = payload.get("conversation_id")
        system_instructions = payload.get("system_instructions")
        prompt = payload.get("prompt")
        raw_messages = payload.get("messages", [])
        metadata = payload.get("metadata", {})
        if conversation_id is not None and not isinstance(conversation_id, str):
            raise ValueError("conversation_id must be text or null.")
        if not isinstance(system_instructions, str) or not isinstance(prompt, str):
            raise ValueError("Agent turn requires system_instructions and prompt text.")
        if not isinstance(raw_messages, list) or not isinstance(metadata, dict):
            raise ValueError("Agent turn messages/metadata have an invalid shape.")
        return cls(
            conversation_id,
            system_instructions,
            tuple(AgentMessage.from_payload(message) for message in raw_messages),
            prompt,
            dict(metadata),
        )


@dataclass(frozen=True)
class AgentTurnResult:
    conversation_id: str | None
    answer: str
    usage: dict[str, object] = field(default_factory=dict)


class AgentPlugin(ABC):
    """Application-facing contract implemented by every chat provider."""

    id: str
    name: str

    @abstractmethod
    def run_turn(
        self,
        request: AgentTurnRequest,
        on_delta: DeltaCallback,
    ) -> AgentTurnResult:
        """Run one turn and stream visible answer deltas."""

    def metadata(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "available": True,
            "capabilities": ["conversation", "streaming", "local-history"],
        }


class SubprocessAgentPlugin(AgentPlugin):
    """Invoke a provider sidecar through the versioned NDJSON protocol."""

    def __init__(
        self,
        plugin_id: str,
        name: str,
        command: list[str],
        *,
        cwd: Path | None = None,
        capabilities: list[str] | None = None,
        unavailable_reason: str | None = None,
    ) -> None:
        self.id = plugin_id
        self.name = name
        self.command = command
        self.cwd = cwd
        self.capabilities = capabilities or ["conversation", "streaming", "local-history"]
        self.unavailable_reason = unavailable_reason

    def _availability_reason(self) -> str | None:
        if self.unavailable_reason:
            return self.unavailable_reason
        if not self.command:
            return "The provider command is empty."
        executable = self.command[0]
        if Path(executable).is_absolute():
            return None if Path(executable).is_file() else f"Provider executable not found: {executable}"
        return None if shutil.which(executable) else f"Provider executable not found on PATH: {executable}"

    def metadata(self) -> dict[str, object]:
        reason = self._availability_reason()
        return {
            "id": self.id,
            "name": self.name,
            "available": reason is None,
            "capabilities": self.capabilities,
            "reason": reason,
            "protocol_version": AGENT_PROVIDER_PROTOCOL_VERSION,
        }

    def run_turn(
        self,
        request: AgentTurnRequest,
        on_delta: DeltaCallback,
    ) -> AgentTurnResult:
        reason = self._availability_reason()
        if reason:
            raise RuntimeError(reason)
        process = subprocess.Popen(
            self.command,
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        if process.stdin is None or process.stdout is None:
            process.kill()
            raise RuntimeError("Could not open agent-provider pipes.")
        envelope = {
            "protocol": AGENT_PROVIDER_PROTOCOL,
            "version": AGENT_PROVIDER_PROTOCOL_VERSION,
            "type": "turn",
            "request": request.to_payload(),
        }
        try:
            process.stdin.write(json.dumps(envelope, separators=(",", ":")) + "\n")
            process.stdin.close()
            result: AgentTurnResult | None = None
            while line := process.stdout.readline(MAX_PROVIDER_EVENT_BYTES + 1):
                if len(line.encode("utf-8")) > MAX_PROVIDER_EVENT_BYTES:
                    raise RuntimeError("Agent provider emitted an oversized event.")
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as error:
                    raise RuntimeError("Agent provider emitted invalid JSON.") from error
                if not isinstance(event, dict):
                    raise RuntimeError("Agent provider events must be JSON objects.")
                event_type = event.get("type")
                if event_type == "delta":
                    delta = event.get("text")
                    if not isinstance(delta, str):
                        raise RuntimeError("Agent provider returned an invalid text delta.")
                    if delta:
                        on_delta(delta)
                elif event_type == "result":
                    conversation_id = event.get("conversation_id")
                    answer = event.get("answer")
                    usage = event.get("usage", {})
                    if conversation_id is not None and not isinstance(conversation_id, str):
                        raise RuntimeError("Agent provider returned an invalid conversation ID.")
                    if not isinstance(answer, str) or not answer.strip() or not isinstance(usage, dict):
                        raise RuntimeError("Agent provider returned an invalid result.")
                    result = AgentTurnResult(conversation_id, answer.strip(), dict(usage))
                elif event_type == "error":
                    message = event.get("message")
                    raise RuntimeError(str(message or "Agent provider rejected the turn."))
                else:
                    raise RuntimeError(f"Unknown agent-provider event: {event_type!r}")
            return_code = process.wait()
            if result is None:
                detail = f" (exit code {return_code})" if return_code else ""
                raise RuntimeError(f"Agent provider closed without a result{detail}.")
            if return_code != 0:
                raise RuntimeError(f"Agent provider exited with code {return_code}.")
            return result
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stdout.close()


def provider_command(*arguments: str) -> list[str]:
    """Return a command that re-enters this server binary/source as a provider."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *arguments]
    server = Path(__file__).with_name("document_capture_server.py")
    return [sys.executable, str(server), *arguments]


def built_in_codex_plugin(workspace: Path) -> SubprocessAgentPlugin:
    executable = os.environ.get("ARBRELLIS_CODEX_PATH", "codex")
    available = shutil.which(executable) is not None
    return SubprocessAgentPlugin(
        "codex",
        "Codex",
        provider_command(
            "--agent-provider",
            "codex",
            "--agent-workspace",
            str(workspace),
            "--provider-executable",
            executable,
        ),
        capabilities=["conversation", "streaming", "resume", "local-history"],
        unavailable_reason=None if available else "Install and authenticate the Codex CLI to use chat.",
    )


_PROVIDER_ID = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")


def load_external_agent_plugins(directory: Path) -> list[SubprocessAgentPlugin]:
    """Load explicitly configured provider manifests without importing provider code."""
    if not directory.exists():
        return []
    plugins: list[SubprocessAgentPlugin] = []
    seen_ids: set[str] = set()
    for manifest_path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("manifest must be a JSON object")
            if payload.get("enabled", True) is False:
                continue
            version = payload.get("protocol_version")
            plugin_id = payload.get("id")
            name = payload.get("name")
            command = payload.get("command")
            capabilities = payload.get("capabilities")
            if version != AGENT_PROVIDER_PROTOCOL_VERSION:
                raise ValueError(f"unsupported protocol_version {version!r}")
            if not isinstance(plugin_id, str) or not _PROVIDER_ID.fullmatch(plugin_id):
                raise ValueError("id must use lowercase letters, digits, dots, dashes, or underscores")
            if plugin_id in seen_ids:
                raise ValueError(f"duplicate provider id {plugin_id!r}")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("name must be non-empty text")
            if not isinstance(command, list) or not command or not all(isinstance(item, str) and item for item in command):
                raise ValueError("command must be a non-empty array of strings")
            if capabilities is not None and (
                not isinstance(capabilities, list)
                or not all(isinstance(item, str) for item in capabilities)
            ):
                raise ValueError("capabilities must be an array of strings")
            resolved_command = list(command)
            if resolved_command[0].startswith("./") or resolved_command[0].startswith("../"):
                resolved_command[0] = str((manifest_path.parent / resolved_command[0]).resolve())
            cwd_value = payload.get("cwd")
            cwd = None
            if cwd_value is not None:
                if not isinstance(cwd_value, str):
                    raise ValueError("cwd must be a string")
                cwd = (manifest_path.parent / cwd_value).resolve() if not Path(cwd_value).is_absolute() else Path(cwd_value)
            plugins.append(
                SubprocessAgentPlugin(
                    plugin_id,
                    name.strip(),
                    resolved_command,
                    cwd=cwd,
                    capabilities=list(capabilities) if capabilities is not None else None,
                )
            )
            seen_ids.add(plugin_id)
        except (OSError, ValueError, json.JSONDecodeError) as error:
            print(f"Ignoring agent provider manifest {manifest_path}: {error}", file=sys.stderr, flush=True)
    return plugins


def write_provider_event(writer: TextIO, event: dict[str, object]) -> None:
    writer.write(json.dumps(event, separators=(",", ":")) + "\n")
    writer.flush()


def serve_agent_provider(
    provider: AgentPlugin,
    reader: TextIO = sys.stdin,
    writer: TextIO = sys.stdout,
) -> int:
    """Serve exactly one turn for a sidecar provider process."""
    try:
        line = reader.readline(MAX_PROVIDER_REQUEST_BYTES + 1)
        if not line or len(line.encode("utf-8")) > MAX_PROVIDER_REQUEST_BYTES:
            raise ValueError("Missing or oversized agent-provider request.")
        envelope = json.loads(line)
        if not isinstance(envelope, dict):
            raise ValueError("Agent-provider envelope must be a JSON object.")
        if envelope.get("protocol") != AGENT_PROVIDER_PROTOCOL:
            raise ValueError("Unsupported agent-provider protocol.")
        if envelope.get("version") != AGENT_PROVIDER_PROTOCOL_VERSION:
            raise ValueError("Unsupported agent-provider protocol version.")
        if envelope.get("type") != "turn":
            raise ValueError("Unsupported agent-provider request type.")
        request = AgentTurnRequest.from_payload(envelope.get("request"))
        result = provider.run_turn(
            request,
            lambda delta: write_provider_event(writer, {"type": "delta", "text": delta}),
        )
        write_provider_event(
            writer,
            {
                "type": "result",
                "conversation_id": result.conversation_id,
                "answer": result.answer,
                "usage": result.usage,
            },
        )
        return 0
    except Exception as error:
        write_provider_event(writer, {"type": "error", "message": str(error)})
        return 1


class AgentPluginRegistry:
    def __init__(self, plugins: list[AgentPlugin]) -> None:
        self._plugins: dict[str, AgentPlugin] = {}
        for plugin in plugins:
            if plugin.id in self._plugins:
                raise ValueError(f"Duplicate agent plugin ID: {plugin.id}")
            self._plugins[plugin.id] = plugin

    def get(self, plugin_id: str) -> AgentPlugin:
        try:
            plugin = self._plugins[plugin_id]
        except KeyError as error:
            raise ValueError(f"Unknown agent plugin: {plugin_id}") from error
        metadata = plugin.metadata()
        if not metadata.get("available", True):
            raise ValueError(str(metadata.get("reason") or f"{plugin.name} is unavailable."))
        return plugin

    def list(self) -> list[dict[str, object]]:
        return [plugin.metadata() for plugin in self._plugins.values()]
