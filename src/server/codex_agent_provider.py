"""Codex implementation of the generic Arbrellis agent-provider protocol."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import TextIO

from agent_plugins import (
    AgentPlugin,
    AgentTurnRequest,
    AgentTurnResult,
    DeltaCallback,
)


class CodexAgentProvider(AgentPlugin):
    id = "codex"
    name = "Codex"

    def __init__(self, workspace: Path, executable: str = "codex") -> None:
        self.workspace = workspace
        self.executable = executable

    @staticmethod
    def _write(writer: TextIO, message: dict[str, object]) -> None:
        writer.write(json.dumps(message, separators=(",", ":")) + "\n")
        writer.flush()

    @staticmethod
    def _read_response(reader: TextIO, request_id: int) -> dict[str, object]:
        while line := reader.readline():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if value.get("id") != request_id:
                continue
            if value.get("error"):
                error = value["error"]
                if isinstance(error, dict):
                    raise RuntimeError(str(error.get("message", "Codex rejected the request.")))
                raise RuntimeError(str(error))
            result = value.get("result")
            if not isinstance(result, dict):
                raise RuntimeError("Codex returned no result.")
            return result
        raise RuntimeError("Codex app-server closed unexpectedly.")

    def _start_or_resume(
        self,
        writer: TextIO,
        reader: TextIO,
        request: AgentTurnRequest,
    ) -> tuple[str, bool]:
        if request.conversation_id:
            self._write(
                writer,
                {
                    "id": 2,
                    "method": "thread/resume",
                    "params": {"threadId": request.conversation_id, "excludeTurns": True},
                },
            )
            try:
                result = self._read_response(reader, 2)
                resumed = result.get("thread")
                if isinstance(resumed, dict) and resumed.get("id"):
                    return str(resumed["id"]), True
            except RuntimeError:
                pass

        model_params: dict[str, str] = {}
        self._write(
            writer,
            {
                "id": 3,
                "method": "config/read",
                "params": {"cwd": str(self.workspace), "includeLayers": False},
            },
        )
        try:
            config_result = self._read_response(reader, 3)
            config = config_result.get("config")
            if isinstance(config, dict):
                model = config.get("model")
                model_provider = config.get("model_provider")
                if isinstance(model, str) and model.strip():
                    model_params["model"] = model.strip()
                if isinstance(model_provider, str) and model_provider.strip():
                    model_params["modelProvider"] = model_provider.strip()
        except RuntimeError:
            # Older Codex versions may not expose config/read. Preserve the previous
            # behavior for those installations; current versions receive the effective
            # model explicitly as required by the app-server integration contract.
            pass

        self._write(
            writer,
            {
                "id": 4,
                "method": "thread/start",
                "params": {
                    "cwd": str(self.workspace),
                    "approvalPolicy": "never",
                    "sandbox": "read-only",
                    "developerInstructions": request.system_instructions,
                    **model_params,
                },
            },
        )
        result = self._read_response(reader, 4)
        thread = result.get("thread")
        if not isinstance(thread, dict) or not thread.get("id"):
            raise RuntimeError("Codex did not return a conversation ID.")
        return str(thread["id"]), False

    @staticmethod
    def _prompt_with_recovery_history(request: AgentTurnRequest) -> str:
        if not request.messages:
            return request.prompt
        transcript = "\n\n".join(
            f"{message.role.upper()}:\n{message.content}" for message in request.messages
        )
        return (
            "The provider thread could not be resumed. Recover conversational context from this "
            f"locally stored transcript:\n\n{transcript}\n\nCURRENT TURN:\n{request.prompt}"
        )

    def run_turn(
        self,
        request: AgentTurnRequest,
        on_delta: DeltaCallback,
    ) -> AgentTurnResult:
        process = subprocess.Popen(
            [self.executable, "app-server", "--listen", "stdio://"],
            cwd=self.workspace,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        if process.stdin is None or process.stdout is None:
            process.kill()
            raise RuntimeError("Could not open Codex app-server pipes.")
        writer, reader = process.stdin, process.stdout
        try:
            self._write(
                writer,
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {
                            "name": "arbrellis-codex-provider",
                            "title": "Arbrellis Codex provider",
                            "version": "1.0.0",
                        }
                    },
                },
            )
            self._read_response(reader, 1)
            self._write(writer, {"method": "initialized", "params": {}})
            thread_id, resumed = self._start_or_resume(writer, reader, request)
            prompt = request.prompt if resumed else self._prompt_with_recovery_history(request)
            self._write(
                writer,
                {
                    "id": 5,
                    "method": "turn/start",
                    "params": {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": prompt}],
                        "approvalPolicy": "never",
                        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                    },
                },
            )
            self._read_response(reader, 5)

            answer: list[str] = []
            while line := reader.readline():
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    continue
                method = value.get("method")
                if method == "item/agentMessage/delta":
                    params = value.get("params")
                    delta = params.get("delta") if isinstance(params, dict) else None
                    if isinstance(delta, str) and delta:
                        answer.append(delta)
                        on_delta(delta)
                elif method == "turn/completed":
                    params = value.get("params")
                    turn = params.get("turn") if isinstance(params, dict) else None
                    status = turn.get("status") if isinstance(turn, dict) else None
                    if status != "completed":
                        detail = turn.get("error") if isinstance(turn, dict) else None
                        raise RuntimeError(str(detail or "Codex turn did not complete."))
                    text = "".join(answer).strip()
                    if not text:
                        raise RuntimeError("Codex completed without returning an answer.")
                    return AgentTurnResult(thread_id, text)
            raise RuntimeError("Codex app-server closed before completing the answer.")
        finally:
            try:
                writer.close()
            except OSError:
                pass
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
