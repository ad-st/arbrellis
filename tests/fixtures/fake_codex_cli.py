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
    elif method == "config/read":
        print(
            json.dumps(
                {
                    "id": request_id,
                    "result": {
                        "config": {
                            "model": "configured-model",
                            "model_provider": "configured-provider",
                        },
                        "origins": {},
                    },
                }
            ),
            flush=True,
        )
    elif method == "thread/start":
        params = request.get("params", {})
        if (
            params.get("model") != "configured-model"
            or params.get("modelProvider") != "configured-provider"
        ):
            print(
                json.dumps({"id": request_id, "error": {"message": "effective model missing"}}),
                flush=True,
            )
        else:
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
