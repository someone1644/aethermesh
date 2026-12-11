"""Shared Gemini path for the specialist agents (analyst, optimizer,
debugger, security auditor).

Each specialist supplies a role prompt; this module adds the task and the
relevant upstream context, calls Gemini, and parses the CONFIDENCE line.
When Gemini is unavailable (no key, rate limit, error, empty reply) the
agent's honest placeholder is returned instead, which is marked simulated
and so stays out of the run's confidence.
"""
from __future__ import annotations

import logging
from typing import Callable

from agents.context_utils import excerpt, parse_float
from models.agent_result import AgentResult
from models.node import WorkflowNode
from services.gemini_client import GeminiRateLimitError

logger = logging.getLogger(__name__)

_COMMON_RULES = """\
RULES
- Work only from the task and the context given. Do not invent files,
  measurements, benchmark numbers, CVEs or test results you were not shown.
- You cannot run code. If sandbox_execution is provided it is real output
  from running the code; treat failures in it as facts.
- If the context is not enough to do the job properly, say exactly what is
  missing and lower your CONFIDENCE.
- End with: CONFIDENCE: <0.00-1.00, how confident you are your output is
  correct and useful>
"""

# Upstream outputs worth showing to specialists, with a size budget each.
_CONTEXT_KEYS = (
    ("planner", "plan", 1500),
    ("researcher", "research", 2500),
    ("coder", "code", 6000),
    ("sandbox_runner", "sandbox_execution", 2000),
    ("reviewer", "review", 1500),
    ("security_auditor", "security_audit", 1500),
    ("analyst", "analysis", 1500),
)


def run_specialist(
    *,
    agent_name: str,
    gemini: object | None,
    node: WorkflowNode,
    role_prompt: str,
    placeholder: Callable[[WorkflowNode], AgentResult],
    max_output_tokens: int = 3072,
) -> AgentResult:
    if gemini is None or not getattr(gemini, "has_api_key", False):
        return placeholder(node)

    task: str = node.metadata.get("task", node.name)
    domain: str = node.metadata.get("domain", "general problem-solving")
    shared: dict = node.metadata.get("shared_context", {}) or {}

    parts = [role_prompt.strip(), "", _COMMON_RULES, f"task: {task}", f"domain: {domain}"]
    included: list[str] = []
    for key, label, budget in _CONTEXT_KEYS:
        value = shared.get(key)
        if key == agent_name or not value:
            continue
        parts.append(f"\n{label}:\n{excerpt(str(value), max_chars=budget)}")
        included.append(key)
    if not included:
        parts.append("\n(no upstream context was produced)")
    prompt = "\n".join(parts)

    try:
        raw = gemini.generate(prompt, temperature=0.2, max_output_tokens=max_output_tokens)
    except GeminiRateLimitError as exc:
        logger.warning("%s rate limited: %s", agent_name, exc)
        return _fallback(placeholder, node, "Gemini was rate-limited")
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s Gemini call failed: %s", agent_name, exc)
        return _fallback(placeholder, node, "the Gemini call failed")

    text = (raw or "").strip()
    if not text:
        return _fallback(placeholder, node, "Gemini returned an empty reply")

    confidence = max(0.0, min(1.0, parse_float(text, "CONFIDENCE", default=0.5)))
    return AgentResult(
        answer=text,
        confidence=confidence,
        metadata={
            "agent_type": agent_name,
            "node_id": node.id,
            "domain": domain,
            "context_used": included,
            "simulated": False,
        },
    )


def _fallback(placeholder: Callable[[WorkflowNode], AgentResult], node: WorkflowNode, reason: str) -> AgentResult:
    result = placeholder(node)
    result.metadata["fallback_reason"] = reason
    return result
