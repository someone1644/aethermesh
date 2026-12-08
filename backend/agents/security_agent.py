from __future__ import annotations

import logging
from typing import Optional

from agents.base_agent import BaseAgent
from models.agent_result import AgentResult
from models.node import WorkflowNode

logger = logging.getLogger(__name__)


class SecurityAuditorAgent(BaseAgent):
    """Simulated placeholder: it scans nothing."""

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("security_auditor", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        task: str = node.metadata.get("task", node.name)

        conf_score = round(min(0.97, max(0.75, 0.88 + min(0.08, len(task) / 300.0))), 2)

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
