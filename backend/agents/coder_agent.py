from __future__ import annotations

import logging
import re
from typing import Optional

from agents.base_agent import BaseAgent
from agents.context_utils import excerpt, format_shared_context, parse_float
from models.agent_result import AgentResult
from models.node import WorkflowNode
from services.gemini_client import GeminiRateLimitError

logger = logging.getLogger(__name__)


_SYSTEM_PROMPT = """\
ROLE
You are AetherMesh's Coder: you produce the actual deliverable for the task.

INPUTS
- task, domain, artifact_type
- context: output of earlier agents (plan, research, specialist notes)

RESPONSIBILITIES
1. Produce the complete artifact the task asks for (code, report, design, ...).
2. When code is required, write complete, runnable code in fenced code blocks
   with the language tag. No placeholders, no TODOs, no elided sections.
3. Follow the plan and research context where they are relevant; ignore them
   where they are wrong, and say so in EXPLANATION.
4. Do not claim the code was executed or tested.

OUTPUT FORMAT (exactly these headers, in this order)
ARTIFACT_TYPE: <artifact type>
OUTPUT:
<the full artifact>
EXPLANATION: <one or two sentences on approach and any assumptions>
CONFIDENCE: <0.00-1.00, how likely the artifact fully solves the task>
"""


class CoderAgent(BaseAgent):
    """Produces the deliverable with Gemini, falling back to a local
    scaffold built from planner/researcher context when Gemini is
    unavailable (no key, rate-limited or erroring)."""

    def __init__(
        self,
        gemini_client: Optional[object] = None,
    ) -> None:
        super().__init__("coder", gemini_client)

    def run(
        self,
        node: WorkflowNode,
    ) -> AgentResult:
        if self.gemini is None or not getattr(self.gemini, "has_api_key", False):
            return self._run_local(node, rate_limited=False)

        task: str = node.metadata.get("task", node.name)
        domain: str = node.metadata.get("domain", "general problem-solving")
        artifact_type: str = node.metadata.get("artifact_type", "solution")
        shared = node.metadata.get("shared_context", {})
        context = node.metadata.get("context") or format_shared_context(shared)

        prompt = (
            f"{_SYSTEM_PROMPT}\n"
            f"task: {task}\n"
            f"domain: {domain}\n"
            f"artifact_type: {artifact_type}\n\n"
            f"context:\n{excerpt(context, max_chars=6000) or '(not available)'}\n"
        )
        try:
            raw = self.gemini.generate(prompt, temperature=0.2, max_output_tokens=8192)
        except GeminiRateLimitError as exc:
            logger.warning("CoderAgent rate limited: %s", exc)
            return self._run_local(node, rate_limited=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("CoderAgent Gemini call failed: %s", exc)
            return self._run_local(node, rate_limited=True)

        if not raw.strip() or not re.search(r"^OUTPUT:", raw, re.IGNORECASE | re.MULTILINE):
            logger.warning("CoderAgent: Gemini reply had no OUTPUT section; using local fallback.")
            return self._run_local(node, rate_limited=False)

        if not re.search(r"^ARTIFACT_TYPE:", raw, re.IGNORECASE | re.MULTILINE):
            raw = f"ARTIFACT_TYPE: {artifact_type}\n{raw}"

        confidence = parse_float(raw, "CONFIDENCE", default=0.7)
        return AgentResult(
            answer=raw.strip(),
            confidence=confidence,
            metadata={
                "domain": domain,
                "artifact_type": artifact_type,
                "node_id": node.id,
                "has_code": "```" in raw,
                "local_fallback": False,
            },
        )

    def _run_local(
        self,
        node: WorkflowNode,
        *,
        rate_limited: bool,
    ) -> AgentResult:
        task: str = node.metadata.get("task", node.name)
        domain: str = node.metadata.get("domain", "general problem-solving")
        artifact_type: str = node.metadata.get("artifact_type", "solution")
        shared = node.metadata.get("shared_context", {})
        context = node.metadata.get("context") or format_shared_context(shared)

        plan = excerpt(shared.get("planner", ""), max_chars=800)
        research = excerpt(shared.get("researcher", ""), max_chars=800)

        output_body = _build_artifact(
            task=task,
            domain=domain,
            artifact_type=artifact_type,
            plan=plan,
            research=research,
        )

        # A local scaffold restates the task and context; it does not solve
        # it, so it claims modest confidence.
        conf_score = 0.45

        raw = (
            f"ARTIFACT_TYPE: {artifact_type}\n"
            f"OUTPUT:\n{output_body}\n"
            "EXPLANATION: Generated locally from planner and researcher context"
            f"{' (Gemini rate-limited or unavailable)' if rate_limited else ''}. "
            f"Domain: {domain}.\n"
            f"CONFIDENCE: {conf_score:.2f}"
        )

        return AgentResult(
            answer=raw,
            confidence=conf_score,
            metadata={
                "domain": domain,
                "artifact_type": artifact_type,
                "node_id": node.id,
                "local_fallback": True,
                "rate_limited": rate_limited,
            },
        )


def _build_artifact(
    *,
    task: str,
    domain: str,
    artifact_type: str,
    plan: str,
    research: str,
) -> str:
    sections = [
        f"# {artifact_type.title()} — {domain}",
        "",
        f"## Task\n{task}",
        "",
    ]
    if plan:
        sections.extend(["## Execution Plan", plan, ""])
    if research:
        sections.extend(["## Research Summary", research, ""])
    sections.extend([
        f"## Deliverable ({artifact_type})",
        _artifact_scaffold(domain, artifact_type, task),
    ])
    return "\n".join(sections)


def _artifact_scaffold(domain: str, artifact_type: str, task: str) -> str:
    lowered = artifact_type.lower()
    if "api" in lowered or "rest" in lowered:
        return (
            "```python\n"
            "# FastAPI scaffold — extend with business logic\n"
            "from fastapi import FastAPI\n\n"
            "app = FastAPI(title='Generated API')\n\n"
            "@app.get('/health')\n"
            "def health():\n"
            "    return {'status': 'ok'}\n"
            "```"
        )
    if "react" in lowered or "component" in lowered:
        return (
            "```tsx\n"
            "export function GeneratedComponent() {\n"
            f"  return <section>{task}</section>;\n"
            "}\n"
            "```"
        )
    return (
        f"A structured {artifact_type} outline for {domain}, covering requirements, "
        f"approach, and next steps for: {task}"
    )
