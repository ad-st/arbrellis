from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "src" / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

from agent_plugins import (  # noqa: E402
    AGENT_PROVIDER_PROTOCOL,
    AgentMessage,
    AgentPlugin,
    AgentPluginRegistry,
    AgentTurnRequest,
    AgentTurnResult,
    SubprocessAgentPlugin,
    built_in_codex_plugin,
    load_external_agent_plugins,
    serve_agent_provider,
)
from document_capture_server import CaptureApplication, initialize_database  # noqa: E402


class StaticProvider(AgentPlugin):
    id = "static"
    name = "Static"

    def run_turn(self, request, on_delta):
        on_delta("hello ")
        on_delta("world")
        return AgentTurnResult("thread-2", "hello world", {"output_tokens": 2})


class RecordingProvider(AgentPlugin):
    id = "recording"
    name = "Recording"

    def __init__(self) -> None:
        self.requests: list[AgentTurnRequest] = []

    def run_turn(self, request, on_delta):
        self.requests.append(request)
        answer = f"answer {len(self.requests)}"
        on_delta(answer)
        return AgentTurnResult("recording-thread", answer)


class AgentProviderTests(unittest.TestCase):
    def request(self) -> AgentTurnRequest:
        return AgentTurnRequest(
            conversation_id="thread-1",
            system_instructions="Keep durable knowledge in the document.",
            messages=(AgentMessage("user", "Earlier question"), AgentMessage("assistant", "Earlier answer")),
            prompt="Current question",
            metadata={"mode": "document_first"},
        )

    def test_turn_request_round_trip(self) -> None:
        request = self.request()
        self.assertEqual(AgentTurnRequest.from_payload(request.to_payload()), request)

    def test_provider_server_emits_delta_and_result(self) -> None:
        envelope = {
            "protocol": AGENT_PROVIDER_PROTOCOL,
            "version": 1,
            "type": "turn",
            "request": self.request().to_payload(),
        }
        output = io.StringIO()
        status = serve_agent_provider(StaticProvider(), io.StringIO(json.dumps(envelope) + "\n"), output)
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(status, 0)
        self.assertEqual([event["type"] for event in events], ["delta", "delta", "result"])
        self.assertEqual(events[-1]["conversation_id"], "thread-2")
        self.assertEqual(events[-1]["usage"], {"output_tokens": 2})

    def test_subprocess_provider_streams_and_returns_result(self) -> None:
        example = ROOT / "examples" / "agent-provider" / "example_provider.py"
        plugin = SubprocessAgentPlugin("example", "Example", [sys.executable, str(example)])
        deltas: list[str] = []
        result = plugin.run_turn(self.request(), deltas.append)
        self.assertIn("2 earlier messages", result.answer)
        self.assertEqual("".join(deltas).strip(), result.answer)
        self.assertTrue(result.conversation_id)
        self.assertIn("input_units", result.usage)

    def test_manifest_loads_relative_provider_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            executable = directory / "provider"
            executable.write_text("", encoding="utf-8")
            manifest = {
                "protocol_version": 1,
                "id": "company-agent",
                "name": "Company agent",
                "command": ["./provider", "--model", "configured-elsewhere"],
                "cwd": ".",
            }
            (directory / "company.json").write_text(json.dumps(manifest), encoding="utf-8")
            plugins = load_external_agent_plugins(directory)
        self.assertEqual(len(plugins), 1)
        self.assertEqual(plugins[0].id, "company-agent")
        self.assertTrue(Path(plugins[0].command[0]).is_absolute())

    def test_codex_is_configured_as_the_same_subprocess_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            fake_cli = ROOT / "tests" / "fixtures" / "fake_codex_cli.py"
            executable = directory / "fake-codex"
            executable.write_text(
                f"#!{sys.executable}\nexec(compile(open({str(fake_cli)!r}).read(), {str(fake_cli)!r}, 'exec'))\n",
                encoding="utf-8",
            )
            executable.chmod(0o700)
            with patch.dict("os.environ", {"ARBRELLIS_CODEX_PATH": str(executable)}):
                plugin = built_in_codex_plugin(directory / "workspace")
                self.assertIsInstance(plugin, SubprocessAgentPlugin)
                deltas: list[str] = []
                result = plugin.run_turn(self.request(), deltas.append)
        self.assertEqual(result.answer, "history recovered")
        self.assertEqual(deltas, ["history recovered"])
        self.assertEqual(result.conversation_id, "fake-thread")

    def test_application_supplies_local_history_to_every_provider(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "workspace.sqlite3"
            initialize_database(database)
            application = CaptureApplication(database)
            provider = RecordingProvider()
            application.agent_plugins = AgentPluginRegistry([provider])
            chat = application.create_chat({"agent_plugin_id": "recording"})["chat"]

            for content in ("first question", "second question"):
                application.start_chat_turn(chat["id"], {"content": content, "mode": "chat_only"})
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    state = application.get_chat(chat["id"])["chat"]["active_turn"]["state"]
                    if state == "complete":
                        break
                    time.sleep(0.01)
                self.assertEqual(state, "complete")

        self.assertEqual(provider.requests[0].messages, ())
        self.assertEqual(
            provider.requests[1].messages,
            (
                AgentMessage("user", "first question"),
                AgentMessage("assistant", "answer 1"),
            ),
        )
        self.assertIn("second question", provider.requests[1].prompt)


if __name__ == "__main__":
    unittest.main()
