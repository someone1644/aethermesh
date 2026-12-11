"""The security auditor runs after the code is written, so it audits it."""
from __future__ import annotations

from services.workflow_generator import WorkflowGenerator, _audit_after_code


def _types(defs):
    return [d["agent_type"] for d in defs]


def test_default_security_workflow_audits_after_code():
    wf = WorkflowGenerator._default_workflow("Audit our Express API for SQL injection vulnerabilities")
    order = [n.agent_type for n in wf.nodes]
    assert order.index("security_auditor") > order.index("coder")
    assert order.index("security_auditor") > order.index("sandbox_runner")
    assert order.index("security_auditor") < order.index("reviewer")


def test_gemini_plan_with_early_auditor_is_reordered():
    defs = [{"agent_type": t} for t in
            ["planner", "researcher", "security_auditor", "coder", "sandbox_runner", "reviewer", "evaluator"]]
    assert _types(_audit_after_code(defs)) == [
        "planner", "researcher", "coder", "sandbox_runner", "security_auditor", "reviewer", "evaluator"]


def test_plans_without_code_or_already_ordered_are_unchanged():
    no_code = [{"agent_type": t} for t in ["planner", "security_auditor", "summarizer"]]
    assert _types(_audit_after_code(no_code)) == _types(no_code)
    ordered = [{"agent_type": t} for t in ["planner", "coder", "security_auditor", "reviewer"]]
    assert _types(_audit_after_code(ordered)) == _types(ordered)


def test_built_workflow_edges_follow_new_order():
    gen = WorkflowGenerator(None)
    defs = [{"agent_type": t} for t in ["planner", "security_auditor", "coder"]]
    wf = gen._build_workflow(defs, task="t", domain="d", artifact_type="a")
    by_id = {n.id: n.agent_type for n in wf.nodes}
    assert [(by_id[e.source], by_id[e.target]) for e in wf.edges] == [
        ("planner", "coder"), ("coder", "security_auditor")]
