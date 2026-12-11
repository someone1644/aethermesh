from __future__ import annotations

import logging
import re
from typing import Optional

from agents.base_agent import BaseAgent
from agents.context_utils import excerpt, parse_field, parse_float, parse_list_field
from models.agent_result import AgentResult
from models.node import WorkflowNode
from services.gemini_client import GeminiRateLimitError

logger = logging.getLogger(__name__)

_VERDICTS = ("APPROVE", "REQUEST_CHANGES", "REJECT")

_SYSTEM_PROMPT = """\
ROLE
You are AetherMesh's Reviewer: a strict senior reviewer of the deliverable.

INPUTS
- task, domain, artifact_type
- artifact: the deliverable produced by earlier agents

RESPONSIBILITIES
1. Check the artifact actually solves the task as stated.
2. For code: look for bugs, unhandled edge cases, security problems,
   missing imports, placeholders/TODOs, and anything that would not run.
3. For prose artifacts: check correctness, completeness and unsupported claims.
4. Only report issues you can point to in the artifact. Do not invent issues.
5. You cannot execute code; do not claim you did. If sandbox_execution is
   provided, it is real output from running the code: treat a failure,
   timeout or traceback there as a confirmed issue.

VERDICT RULES
- APPROVE: solves the task; at most minor issues.
- REQUEST_CHANGES: fixable problems that matter.
- REJECT: does not address the task, or is fundamentally broken.

OUTPUT FORMAT (exactly these headers)
VERDICT: <APPROVE | REQUEST_CHANGES | REJECT>
ISSUES:
- <issue, citing the relevant part of the artifact>  (or "- None")
SUGGESTIONS:
- <concrete fix>  (or "- None")
CONFIDENCE: <0.00-1.00, how confident you are the artifact is correct>
"""


class ReviewerAgent(BaseAgent):
    """Reviews the deliverable with Gemini, falling back to deterministic
    structural heuristics when Gemini is unavailable."""

    def __init__(
        self,
        gemini_client: Optional[object] = None,
    ) -> None:
        super().__init__("reviewer", gemini_client)

    def run(
        self,
        node: WorkflowNode,
    ) -> AgentResult:
        artifact: str = node.metadata.get(
            "artifact", node.metadata.get("task", node.name)
        )
        task: str = node.metadata.get("task", node.name)
        domain: str = node.metadata.get("domain", "general problem-solving")
        artifact_type: str = node.metadata.get("artifact_type", "output")

        if self.gemini is None or not getattr(self.gemini, "has_api_key", False):
            return _local_review(artifact, domain, artifact_type, node.id, rate_limited=False)

        sandbox = node.metadata.get("shared_context", {}).get("sandbox_runner", "")
        prompt = (
            f"{_SYSTEM_PROMPT}\n"
            f"task: {task}\n"
            f"domain: {domain}\n"
            f"artifact_type: {artifact_type}\n\n"
            f"artifact:\n{excerpt(artifact, max_chars=8000) or '(empty)'}\n"
        )
        if sandbox:
            # Real execution output: a failure here is hard evidence.
            prompt += (
                "\nsandbox_execution (the artifact's Python was actually run):\n"
                f"{excerpt(sandbox, max_chars=2000)}\n"
            )
        try:
            raw = self.gemini.generate(prompt, temperature=0.1, max_output_tokens=2048)
        except GeminiRateLimitError as exc:
            logger.warning("ReviewerAgent rate limited: %s", exc)
            return _local_review(artifact, domain, artifact_type, node.id, rate_limited=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("ReviewerAgent Gemini call failed: %s", exc)
            return _local_review(artifact, domain, artifact_type, node.id, rate_limited=True)

        verdict = _parse_verdict(raw)
        if verdict is None:
            logger.warning("ReviewerAgent: Gemini reply had no valid VERDICT; using local fallback.")
            return _local_review(artifact, domain, artifact_type, node.id, rate_limited=False)

        issues = [i for i in parse_list_field(raw, "ISSUES") if i.lower() != "none"]
        suggestions = [s for s in parse_list_field(raw, "SUGGESTIONS") if s.lower() != "none"]
        confidence = parse_float(raw, "CONFIDENCE", default=0.7)
        # A rejection with high stated confidence would otherwise read as a
        # confident run; cap the run-level signal by the verdict.
        if verdict == "REJECT":
            confidence = min(confidence, 0.3)
        elif verdict == "REQUEST_CHANGES":
            confidence = min(confidence, 0.6)

        return AgentResult(
            answer=raw.strip(),
            confidence=confidence,
            metadata={
                "verdict": verdict,
                "issues": issues,
                "suggestions": suggestions,
                "domain": domain,
                "artifact_type": artifact_type,
                "node_id": node.id,
                "local_fallback": False,
            },
        )


def _parse_verdict(raw: str) -> Optional[str]:
    value = parse_field(raw, "VERDICT").upper()
    value = re.sub(r"[^A-Z_ ]", "", value).strip().replace(" ", "_")
    for verdict in _VERDICTS:
        if value.startswith(verdict):
            return verdict
    return None


def _local_review(
    artifact: str,
    domain: str,
    artifact_type: str,
    node_id: str,
    *,
    rate_limited: bool,
) -> AgentResult:
    """Structural checks only: it cannot tell whether the artifact is right."""
    issues = _check_artifact(artifact)
    verdict = "APPROVE" if len(issues) <= 1 else "REQUEST_CHANGES"
    issue_lines = "\n".join(f"- {issue}" for issue in issues) or "- None"
    suggestions = (
        "- None"
        if verdict == "APPROVE"
        else "- Expand sections marked as incomplete\n- Add domain-specific validation"
    )
    note = " (rate-limited)" if rate_limited else " (local structural check only)"

    # Structural checks say nothing about correctness, so confidence stays
    # modest even when every check passes.
    conf_score = round(max(0.30, 0.55 - (len(issues) * 0.10)), 2)

    raw = (
        f"VERDICT: {verdict}{note}\n"
        f"ISSUES:\n{issue_lines}\n"
        f"SUGGESTIONS:\n{suggestions}\n"
        f"CONFIDENCE: {conf_score:.2f}"
    )

    return AgentResult(
        answer=raw,
        confidence=conf_score,
        metadata={
            "verdict": verdict,
            "issues": issues,
            "domain": domain,
            "artifact_type": artifact_type,
            "node_id": node_id,
            "local_fallback": True,
            "rate_limited": rate_limited,
        },
    )


def _check_artifact(artifact: str) -> list[str]:
    issues: list[str] = []
    text = (artifact or "").strip()
    if len(text) < 80:
        issues.append("Artifact is very short")
    if "## Task" not in text and "Task:" not in text:
        issues.append("Missing explicit task section")
    if "OUTPUT:" not in text and len(text) < 120:
        issues.append("Missing structured output block")
    if text.count("TODO") > 0:
        issues.append("Contains TODO placeholders")
    return issues
