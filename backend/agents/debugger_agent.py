from __future__ import annotations

import logging
from typing import Optional

from agents.base_agent import BaseAgent
from agents.context_utils import excerpt, format_shared_context
from models.agent_result import AgentResult
from models.node import WorkflowNode

logger = logging.getLogger(__name__)


class DebuggerAgent(BaseAgent):
    """Simulated placeholder: it returns the same example patch and applies nothing."""

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("debugger", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        task: str = node.metadata.get("task", node.name)
        shared = node.metadata.get("shared_context", {})

        diagnostic_patch = (
            "```python\n"
            "# DebuggerAgent Hotfix\n"
            "def apply_hotfix(ctx):\n"
            "    ctx.set_error_handler(lambda err: print(f'[FIX] Handled: {err}'))\n"
            "    return True\n"
            "```"
        )
        # Simulated placeholder: it did no work, so it claims no confidence
        # (and StateManager leaves it out of the run's confidence).
        conf_score = 0.0

        raw = (
            "ARTIFACT_TYPE: debug_patch\n"
            f"DIAGNOSTIC ANALYSIS:\n"
            f"SIMULATED - no failure was analyzed for task: {task}\n"
            f"The patch below is a fixed example.\n\n"
            f"PATCH:\n{diagnostic_patch}\n\n"
            "EXPLANATION: DebuggerAgent is a simulated placeholder; no patch was applied.\n"
            f"CONFIDENCE: {conf_score:.2f}"
        )

        return AgentResult(
            answer=raw,
            confidence=conf_score,
            metadata={
                "agent_type": "debugger",
                "node_id": node.id,
                "patch_applied": False,
                "simulated": True,
            },
        )
