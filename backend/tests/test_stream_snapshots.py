"""The SSE stream sends each event with the state as it was when the event
was logged, even when the client connects after the run has finished."""
from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient


def test_late_subscriber_sees_historical_status_not_final():
    from app import app

    with TestClient(app) as client:
        workflow_id = client.post(
            "/execute/start", json={"task": "Write a python function to add two numbers"}
        ).json()["workflow_id"]

        # Let the (offline, instant) run finish before subscribing.
        deadline = time.time() + 15
        while time.time() < deadline:
            if client.get(f"/execute/{workflow_id}").json()["status"] == "completed":
                break
            time.sleep(0.05)

        payloads = []
        with client.stream("GET", f"/execute/{workflow_id}/stream") as res:
            for line in res.iter_lines():
                if line.startswith("data:"):
                    payloads.append(json.loads(line[len("data:"):].strip()))
                    if payloads[-1]["event"]["event_type"] == "workflow_completed":
                        break

    statuses = [p["state"]["status"] for p in payloads]
    assert payloads[0]["event"]["event_type"] == "workflow_started"
    # Every event before the end was logged while the run was running.
    assert set(statuses[:-1]) == {"running"}
    assert statuses[-1] == "completed"

    # Confidence also evolves instead of showing the final value throughout.
    confidences = [p["state"]["confidence"] for p in payloads]
    assert confidences[0] == 0.0
    assert len(set(confidences)) > 1
