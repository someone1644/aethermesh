"""Regression tests for the runtime correctness fixes:

- final output is the real deliverable, never a simulated placeholder;
- a node added by a policy runs right after the step that triggered it;
- confidence ignores simulated agents and is not hidden by averaging;
- reviewer/evaluator judge the actual deliverable;
- downstream agents see every earlier agent's output;
- a run with a crashed agent reports "failed";
- the offline workflow picker matches whole words only;
- live (/execute/start) runs are saved to history.
"""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

from agents.base_agent import BaseAgent
from agents.context_utils import format_shared_context
from agents.registry import AgentRegistry
from models.agent_result import AgentResult
from models.event import EventType
from models.execution import ExecutionState
from models.node import NodeStatus, WorkflowNode
from models.workflow import Workflow
from policies import LowSourcesPolicy
from runtime.engine import RuntimeEngine
from runtime.policy_engine import PolicyEngine
from services.bootstrap import registry as real_registry
from services.workflow_generator import WorkflowGenerator


class ScriptedAgent(BaseAgent):
    def __init__(self, name: str, result: AgentResult):
        super().__init__(name)
        self.result = result
        self.seen: list[WorkflowNode] = []

    def run(self, node: WorkflowNode) -> AgentResult:
        self.seen.append(node)
        return self.result


class CrashingAgent(BaseAgent):
    def run(self, node: WorkflowNode) -> AgentResult:
        raise RuntimeError("boom")


def _linear(*specs: tuple[str, str]) -> tuple[Workflow, list[WorkflowNode]]:
    wf = Workflow()
    nodes = [WorkflowNode(name=n, agent_type=t) for n, t in specs]
    for node in nodes:
        wf.add_node(node)
    for a, b in zip(nodes, nodes[1:]):
        wf.add_edge(a.id, b.id)
    return wf, nodes


def _names_in_run_order(state: ExecutionState) -> list[str]:
    by_id = {n.id: n.name for n in state.workflow.nodes}
    return [by_id[i] for i in state.workflow.history]


def _run_default(task: str) -> ExecutionState:
    wf = WorkflowGenerator._default_workflow(task)
    state = ExecutionState(task=task, workflow=wf)
    return RuntimeEngine(PolicyEngine([LowSourcesPolicy()]), real_registry).execute(state)


def test_security_run_output_is_not_the_sandbox_placeholder():
    result = _run_default("Audit our Express API for SQL injection vulnerabilities")
    assert "SIMULATED" not in result.final_output
    assert result.final_output.startswith("ARTIFACT_TYPE: vulnerability report")


def test_recovery_research_does_not_overwrite_the_deliverable():
    result = _run_default("Write a python function to reverse a linked list")
    assert "ARTIFACT_TYPE: solution" in result.final_output


def test_added_node_runs_right_after_the_step_that_triggered_it():
    result = _run_default("Write a python function to reverse a linked list")
    order = _names_in_run_order(result)
    # LowSourcesPolicy fires after the researcher (1 source < 3).
    assert order.index("Gather more sources") == order.index("Researcher") + 1
    assert order.index("Gather more sources") < order.index("Coder")

    added = next(
        e for e in result.events if e.event_type == EventType.NODE_ADDED
    )
    researcher = next(n for n in result.workflow.nodes if n.name == "Researcher")
    coder = next(n for n in result.workflow.nodes if n.name == "Coder")
    assert added.details["after"] == researcher.id
    assert added.details["before"] == [coder.id]


def test_simulated_agents_do_not_count_toward_confidence():
    wf, _ = _linear(("Plan", "planner"), ("Sandbox", "sandbox_runner"))
    reg = AgentRegistry()
    reg.register("planner", ScriptedAgent("planner", AgentResult(answer="plan", confidence=0.5)))
    reg.register("sandbox_runner", real_registry.get("sandbox_runner"))

    result = RuntimeEngine(PolicyEngine([]), reg).execute(ExecutionState(task="t", workflow=wf))
    assert result.confidence == 0.5
    assert result.final_output == "plan"


def test_one_weak_agent_lowers_confidence_instead_of_being_averaged_away():
    wf, _ = _linear(("Plan", "planner"), ("Research", "researcher"))
    reg = AgentRegistry()
    reg.register("planner", ScriptedAgent("planner", AgentResult(answer="p", confidence=0.9)))
    reg.register("researcher", ScriptedAgent("researcher", AgentResult(answer="r", confidence=0.3)))

    result = RuntimeEngine(PolicyEngine([]), reg).execute(ExecutionState(task="t", workflow=wf))
    assert result.confidence == 0.3


def test_reviewer_judges_the_deliverable_not_the_plan():
    wf, _ = _linear(("Plan", "planner"), ("Summarize", "summarizer"), ("Review", "reviewer"))
    reviewer = ScriptedAgent("reviewer", AgentResult(answer="ok", confidence=0.9))
    reg = AgentRegistry()
    reg.register("planner", ScriptedAgent("planner", AgentResult(answer="the plan", confidence=0.9)))
    reg.register("summarizer", ScriptedAgent("summarizer", AgentResult(answer="the report", confidence=0.9)))
    reg.register("reviewer", reviewer)

    RuntimeEngine(PolicyEngine([]), reg).execute(ExecutionState(task="t", workflow=wf))
    assert reviewer.seen[0].metadata["artifact"] == "the report"


def test_shared_context_includes_specialist_agents():
    text = format_shared_context({"planner": "p", "security_auditor": "s", "analyst": "a"})
    assert "=== SECURITY_AUDITOR ===" in text
    assert "=== ANALYST ===" in text


def test_run_with_a_crashed_agent_is_reported_as_failed():
    wf, _ = _linear(("Plan", "planner"), ("Code", "coder"))
    reg = AgentRegistry()
    reg.register("planner", ScriptedAgent("planner", AgentResult(answer="p", confidence=0.9)))
    reg.register("coder", CrashingAgent("coder"))

    result = RuntimeEngine(PolicyEngine([]), reg).execute(ExecutionState(task="t", workflow=wf))
    assert result.status.value == "failed"
    assert result.metrics.failed_agents == 1


def test_offline_workflow_keywords_match_whole_words_only():
    def agents(task: str) -> set[str]:
        return {n.agent_type for n in WorkflowGenerator._default_workflow(task).nodes}

    specialists = {"security_auditor", "optimizer", "analyst"}
    assert not agents("Teach my monkey to type on a keyboard") & specialists
    assert not agents("Trace why the page is blank") & specialists
    assert "security_auditor" in agents("Audit the S3 bucket policy")
    assert "optimizer" in agents("Find the data race in this goroutine")


def test_live_run_is_saved_to_history():
    from app import app

    with TestClient(app) as client:
        res = client.post("/execute/start", json={"task": "Write a python function to add two numbers"})
        assert res.status_code == 200
        workflow_id = res.json()["workflow_id"]

        deadline = time.time() + 30
        while time.time() < deadline:
            state = client.get(f"/execute/{workflow_id}").json()
            if state["status"] in ("completed", "failed"):
                break
            time.sleep(0.1)
        assert state["status"] == "completed"

        # Saving happens right after the run finishes; give it a moment.
        deadline = time.time() + 10
        ids: list[str] = []
        while time.time() < deadline:
            ids = [r["summary"]["id"] for r in client.get("/history").json()]
            if workflow_id in ids:
                break
            time.sleep(0.1)
        assert workflow_id in ids
