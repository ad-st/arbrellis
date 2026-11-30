#!/usr/bin/env python3
"""Small Codex app-server double used by provider boundary tests."""

import json
import sys


for line in sys.stdin:
    request = json.loads(line)
    request_id = request.get("id")
    method = request.get("method")
    if method == "initialize":
        print(json.dumps({"id": request_id, "result": {}}), flush=True)
    elif method == "thread/resume":
        print(
            json.dumps({"id": request_id, "error": {"message": "thread is unavailable"}}),
            flush=True,
        )
    elif method == "thread/start":
        print(
            json.dumps({"id": request_id, "result": {"thread": {"id": "fake-thread"}}}),
            flush=True,
        )
    elif method == "turn/start":
        prompt = request["params"]["input"][0]["text"]
        answer = "history recovered" if "locally stored transcript" in prompt else "history missing"
        print(json.dumps({"id": request_id, "result": {}}), flush=True)
        print(
            json.dumps({"method": "item/agentMessage/delta", "params": {"delta": answer}}),
            flush=True,
        )
        print(
            json.dumps({"method": "turn/completed", "params": {"turn": {"status": "completed"}}}),
            flush=True,
        )
