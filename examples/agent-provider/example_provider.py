#!/usr/bin/env python3
"""Minimal standalone implementation of the Arbrellis agent-provider protocol."""

from __future__ import annotations

import json
import sys
import uuid


def emit(payload: dict[str, object]) -> None:
    print(json.dumps(payload, separators=(",", ":")), flush=True)


def main() -> int:
    try:
        envelope = json.loads(sys.stdin.readline())
        if envelope.get("protocol") != "arbrellis.agent-provider" or envelope.get("version") != 1:
            raise ValueError("Unsupported protocol or version.")
        request = envelope["request"]
        prompt = str(request["prompt"])
        history_size = len(request.get("messages", []))
        answer = f"Example provider received {history_size} earlier messages and: {prompt[:80]}"
        for word in answer.split(" "):
            emit({"type": "delta", "text": word + " "})
        emit(
            {
                "type": "result",
                "conversation_id": request.get("conversation_id") or uuid.uuid4().hex,
                "answer": answer,
                "usage": {"input_units": len(prompt), "output_units": len(answer)},
            }
        )
        return 0
    except Exception as error:
        emit({"type": "error", "message": str(error)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
