from __future__ import annotations

import logging
from typing import Optional

from agents.base_agent import BaseAgent
from models.agent_result import AgentResult
from models.node import WorkflowNode

logger = logging.getLogger(__name__)


class SandboxRunnerAgent(BaseAgent):
    """Simulated placeholder: it executes no code and runs no tests."""

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("sandbox_runner", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        task: str = node.metadata.get("task", node.name)

        # Simulated placeholder: it did no work, so it claims no confidence
        # (and StateManager leaves it out of the run's confidence).
        conf_score = 0.0

        raw = (
            "ARTIFACT_TYPE: sandbox_verification\n"
            f"VERIFICATION RESULT:\nSIMULATED - no code was executed for task: {task}\n\n"
            "## Sandbox Verification Test\n"
            "- Test Environment: none (placeholder)\n"
            "- Execution Result: NOT RUN\n"
            "- Assertion Checks: NOT RUN\n\n"
            "EXPLANATION: SandboxRunnerAgent is a simulated placeholder; nothing was verified.\n"
            f"CONFIDENCE: {conf_score:.2f}"
        )

        return AgentResult(
            answer=raw,
            confidence=conf_score,
            metadata={
                "agent_type": "sandbox_runner",
                "node_id": node.id,
                "sandbox_verified": False,
                "simulated": True,
            },
        )
