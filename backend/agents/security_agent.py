from __future__ import annotations

import logging
from typing import Optional

from agents.base_agent import BaseAgent
from agents.specialist import run_specialist
from models.agent_result import AgentResult
from models.node import WorkflowNode

logger = logging.getLogger(__name__)

_ROLE_PROMPT = """\
ROLE
You are AetherMesh's Security Auditor. Find real security problems in the
code or design in the context (OWASP Top 10, injection, auth, secrets,
unsafe deserialization, input validation, dependency risks).

OUTPUT FORMAT
ARTIFACT_TYPE: security_audit
## Findings
Each finding: severity (CRITICAL/HIGH/MEDIUM/LOW), location, how it could
be exploited, and the fix. Only report what the context shows; if no code
was provided, audit the described design and list what to check in the
real code instead.
## Secure coding checklist
Specific checks for this task.
## Summary
Overall risk level and the most important fix.
"""


class SecurityAuditorAgent(BaseAgent):
    """Audits the task and any code with Gemini for security problems; falls back to a simulated placeholder without Gemini."""

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("security_auditor", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        return run_specialist(
            agent_name="security_auditor",
            gemini=self.gemini,
            node=node,
            role_prompt=_ROLE_PROMPT,
            placeholder=self._placeholder,
        )

    def _placeholder(self, node: WorkflowNode) -> AgentResult:
        """Used without Gemini: honest, simulated, zero confidence."""
        task: str = node.metadata.get("task", node.name)

        # Simulated placeholder: it did no work, so it claims no confidence
        # (and StateManager leaves it out of the run's confidence).
        conf_score = 0.0

        raw = (
            "ARTIFACT_TYPE: security_audit\n"
            f"SECURITY ANALYSIS:\nSIMULATED - nothing was scanned for task: {task}\n\n"
            "## Security Audit Report\n"
            "- Vulnerability Scan: NOT RUN\n"
            "- Secrets Exposure: NOT CHECKED\n"
            "- Sanitization Check: NOT CHECKED\n\n"
            "EXPLANATION: SecurityAuditorAgent is a simulated placeholder; no audit was performed.\n"
            f"CONFIDENCE: {conf_score:.2f}"
        )

        return AgentResult(
            answer=raw,
            confidence=conf_score,
            metadata={
                "agent_type": "security_auditor",
                "node_id": node.id,
                "audit_passed": False,
                "simulated": True,
            },
        )
