"""Human-in-the-loop: the engine really pauses, and approve / reject /
abort / timeout each do what they say."""
from __future__ import annotations

import threading
import time

from fastapi.testclient import TestClient

from agents.base_agent import BaseAgent
from agents.registry import AgentRegistry
from config import settings
from models.agent_result import AgentResult
from models.event import EventType
from models.execution import ExecutionState, ExecutionStatus
from models.node import NodeStatus, WorkflowNode
from models.workflow import Workflow
from policies import MissingRepoPolicy
from runtime.approval_gate import ApprovalAction, ApprovalGate
from runtime.engine import RuntimeEngine
from runtime.policy_engine import PolicyEngine


class Scripted(BaseAgent):
    def __init__(self, name: str, result: AgentResult):
        super().__init__(name)
        self.result = result
        self.calls = 0

    def run(self, node: WorkflowNode) -> AgentResult:
        self.calls += 1
        return self.result


def _setup():
    """planner -> researcher(repo missing) -> coder. MissingRepoPolicy
    (priority 3) fires after the researcher and needs approval."""
    wf = Workflow()
    nodes = [
        WorkflowNode(name="Plan", agent_type="planner"),
        WorkflowNode(name="Research", agent_type="researcher"),
        WorkflowNode(name="Code", agent_type="coder"),
    ]
    for n in nodes:
        wf.add_node(n)
    wf.add_edge(nodes[0].id, nodes[1].id)
    wf.add_edge(nodes[1].id, nodes[2].id)

    researcher = Scripted(
        "researcher",
        AgentResult(answer="no repo", confidence=0.9, metadata={"repository_found": False}),
    )
    coder = Scripted("coder", AgentResult(answer="code", confidence=0.9))
    registry = AgentRegistry()
    registry.register("planner", Scripted("planner", AgentResult(answer="plan", confidence=0.9)))
    registry.register("researcher", researcher)
    registry.register("coder", coder)
    return ExecutionState(task="t", workflow=wf), registry, researcher, coder


def _run_in_thread(gate: ApprovalGate, timeout: float | None = 5.0):
    state, registry, researcher, coder = _setup()
    engine = RuntimeEngine(
        PolicyEngine([MissingRepoPolicy()]),
        registry,
        approval_gate=gate,
        approval_min_priority=3,
        approval_timeout=timeout,
    )
    thread = threading.Thread(target=engine.execute, args=(state,))
    thread.start()
    return state, thread, researcher, coder


def _wait_for_pause(state: ExecutionState, gate: ApprovalGate) -> None:
    deadline = time.time() + 5
    while time.time() < deadline:
        if state.status == ExecutionStatus.PAUSED_FOR_APPROVAL and gate.is_waiting(state.workflow.id):
            return
        time.sleep(0.01)
    raise AssertionError("run never paused for approval")


def _events(state, event_type):
    return [e for e in state.events if e.event_type == event_type]


def test_run_pauses_and_approve_applies_the_mutation():
    gate = ApprovalGate()
    state, thread, researcher, _ = _run_in_thread(gate)
    _wait_for_pause(state, gate)

    requested = _events(state, EventType.APPROVAL_REQUESTED)
    assert len(requested) == 1
    assert requested[0].details["policy"] == "MissingRepoPolicy"
    assert requested[0].details["new_node_name"] == "Repository search"
    # Nothing has been mutated while waiting.
    assert _events(state, EventType.NODE_ADDED) == []

    assert gate.resolve(state.workflow.id, ApprovalAction.APPROVE)
    thread.join(5)

    assert state.status == ExecutionStatus.COMPLETED
    assert _events(state, EventType.APPROVAL_RESOLVED)[0].details["outcome"] == "approve"
    assert len(_events(state, EventType.NODE_ADDED)) == 1
    assert researcher.calls == 2  # the approved repository search ran


def test_reject_continues_without_the_mutation_and_does_not_ask_again():
    gate = ApprovalGate()
    state, thread, researcher, coder = _run_in_thread(gate)
    _wait_for_pause(state, gate)
    gate.resolve(state.workflow.id, ApprovalAction.REJECT)
    thread.join(5)

    assert state.status == ExecutionStatus.COMPLETED
    assert _events(state, EventType.NODE_ADDED) == []
    assert len(_events(state, EventType.APPROVAL_REQUESTED)) == 1
    assert coder.calls == 1
    assert researcher.calls == 1


def test_abort_while_paused_skips_the_rest_and_fails_the_run():
    gate = ApprovalGate()
    state, thread, _, coder = _run_in_thread(gate)
    _wait_for_pause(state, gate)
    gate.abort(state.workflow.id)
    thread.join(5)

    assert state.status == ExecutionStatus.FAILED
    assert coder.calls == 0
    code_node = next(n for n in state.workflow.nodes if n.name == "Code")
    assert code_node.status == NodeStatus.SKIPPED


def test_no_answer_times_out_as_reject():
    gate = ApprovalGate()
    state, thread, _, coder = _run_in_thread(gate, timeout=0.2)
    thread.join(5)

    assert state.status == ExecutionStatus.COMPLETED
    assert _events(state, EventType.APPROVAL_RESOLVED)[0].details["outcome"] == "timeout"
    assert _events(state, EventType.NODE_ADDED) == []
    assert coder.calls == 1


def test_waiting_time_does_not_count_toward_execution_time():
    gate = ApprovalGate()
    state, thread, _, _ = _run_in_thread(gate)
    _wait_for_pause(state, gate)
    time.sleep(0.5)
    gate.resolve(state.workflow.id, ApprovalAction.REJECT)
    thread.join(5)
    assert state.metrics.execution_time < 0.4


def test_without_a_gate_the_engine_never_pauses():
    state, registry, _, _ = _setup()
    result = RuntimeEngine(PolicyEngine([MissingRepoPolicy()]), registry).execute(state)
    assert result.status == ExecutionStatus.COMPLETED
    assert _events(result, EventType.APPROVAL_REQUESTED) == []
    assert len(_events(result, EventType.NODE_ADDED)) == 1


def test_api_approve_flow(monkeypatch):
    """Live run through the real API: pause, then approve via the endpoint."""
    from app import app

    monkeypatch.setattr(settings, "DEBUG_FORCE_SCENARIO", "missing_repo")
    with TestClient(app) as client:
        res = client.post("/execute/start", json={"task": "Write a python function to add two numbers"})
        workflow_id = res.json()["workflow_id"]

        deadline = time.time() + 15
        state = {}
        while time.time() < deadline:
            state = client.get(f"/execute/{workflow_id}").json()
            if state["status"] == "paused_for_approval":
                break
            time.sleep(0.05)
        assert state["status"] == "paused_for_approval"

        assert client.post(f"/execute/{workflow_id}/approve?action=bogus").status_code == 400
        res = client.post(f"/execute/{workflow_id}/approve?action=approve")
        assert res.status_code == 200 and res.json()["status"] == "approved"

        deadline = time.time() + 15
        while time.time() < deadline:
            state = client.get(f"/execute/{workflow_id}").json()
            if state["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)
        assert state["status"] == "completed"
        assert any(e["event_type"] == "node_added" for e in state["events"])

        # Too late to approve a finished run.
        assert client.post(f"/execute/{workflow_id}/approve?action=approve").status_code == 409
