"""Run confidence: the offline evaluator no longer invents a score, and
hard evidence (failed sandbox run, reviewer rejection) caps confidence."""
from __future__ import annotations

from agents.evaluator_agent import EvaluatorAgent
from models.agent_result import AgentResult
from models.execution import ExecutionState
from models.node import WorkflowNode
from policies import LowSourcesPolicy
from runtime.engine import RuntimeEngine
from runtime.policy_engine import PolicyEngine
from runtime.state_manager import StateManager
from services.bootstrap import registry
from services.workflow_generator import WorkflowGenerator


def _manager() -> StateManager:
    return StateManager(ExecutionState(task="t"))


def test_offline_evaluator_is_unscored():
    node = WorkflowNode(
        name="Evaluator",
        agent_type="evaluator",
        metadata={"artifact": "```python\nprint(1)\n```", "shared_context": {"coder": "x"}},
    )
    result = EvaluatorAgent(None).run(node)
    assert result.metadata["unscored"] is True
    assert result.confidence == 0.0
    assert "UNSCORED" in result.answer
    assert "OVERALL_CONFIDENCE" not in result.answer


def test_unscored_result_does_not_change_confidence():
    m = _manager()
    m.apply_agent_result(AgentResult(answer="p", confidence=0.6), agent_type="planner")
    m.apply_agent_result(
        AgentResult(answer="e", confidence=0.0, metadata={"unscored": True}), agent_type="evaluator"
    )
    assert m.state.confidence == 0.6


def test_offline_run_no_longer_reports_high_confidence():
    task = "Write a python function to reverse a linked list"
    state = ExecutionState(task=task, workflow=WorkflowGenerator._default_workflow(task))
    result = RuntimeEngine(PolicyEngine([LowSourcesPolicy()]), registry).execute(state)
    # Was ~0.87 from the evaluator's length/agent-count formula.
    assert result.confidence < 0.6


def test_failed_sandbox_caps_even_a_confident_evaluator():
    m = _manager()
    m.apply_agent_result(AgentResult(answer="code", confidence=0.9), agent_type="coder")
    m.apply_agent_result(
        AgentResult(
            answer="FAILED",
            confidence=0.2,
            metadata={"executed": True, "sandbox_verified": False},
        ),
        agent_type="sandbox_runner",
    )
    m.apply_agent_result(AgentResult(answer="great", confidence=0.95), agent_type="evaluator")
    assert m.state.confidence == 0.3
    assert m.cap_reasons == ["sandbox run failed"]


def test_sandbox_not_run_does_not_cap():
    m = _manager()
    m.apply_agent_result(
        AgentResult(
            answer="NOT RUN",
            confidence=0.0,
            metadata={"executed": False, "sandbox_verified": False, "simulated": True},
        ),
        agent_type="sandbox_runner",
    )
    m.apply_agent_result(AgentResult(answer="ok", confidence=0.9), agent_type="evaluator")
    assert m.state.confidence == 0.9


def test_reviewer_verdict_caps_later_scores():
    m = _manager()
    m.apply_agent_result(
        AgentResult(answer="r", confidence=0.6, metadata={"verdict": "REQUEST_CHANGES"}),
        agent_type="reviewer",
    )
    m.apply_agent_result(AgentResult(answer="e", confidence=0.9), agent_type="evaluator")
    assert m.state.confidence == 0.6

    m = _manager()
    m.apply_agent_result(AgentResult(answer="c", confidence=0.9), agent_type="coder")
    m.apply_agent_result(
        AgentResult(answer="r", confidence=0.3, metadata={"verdict": "REJECT"}),
        agent_type="reviewer",
    )
    m.apply_agent_result(AgentResult(answer="e", confidence=0.95), agent_type="evaluator")
    assert m.state.confidence == 0.3


def test_approved_and_passing_run_is_not_capped():
    m = _manager()
    m.apply_agent_result(
        AgentResult(answer="ok", confidence=0.9, metadata={"executed": True, "sandbox_verified": True}),
        agent_type="sandbox_runner",
    )
    m.apply_agent_result(
        AgentResult(answer="r", confidence=0.9, metadata={"verdict": "APPROVE"}), agent_type="reviewer"
    )
    m.apply_agent_result(AgentResult(answer="e", confidence=0.88), agent_type="evaluator")
    assert m.state.confidence == 0.88
