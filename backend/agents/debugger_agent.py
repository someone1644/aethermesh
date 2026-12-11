from __future__ import annotations

import logging
from typing import Optional

from agents.base_agent import BaseAgent
from agents.specialist import run_specialist
from agents.context_utils import excerpt, format_shared_context
from models.agent_result import AgentResult
from models.node import WorkflowNode

logger = logging.getLogger(__name__)

_ROLE_PROMPT = """\
ROLE
You are AetherMesh's Debugger. Find the root cause of failures in the code
in the context and propose a fix.

PRIORITIES
1. If sandbox_execution shows a failure, traceback or timeout, explain its
   root cause from the code first.
2. Otherwise check the code for bugs the review raised, and for crashes on
   edge cases (empty input, None, off-by-one, wrong types).

OUTPUT FORMAT
ARTIFACT_TYPE: debug_patch
## Diagnosis
Each bug: symptom, root cause, the exact lines involved.
## Patch
One complete fenced code block with the fixed code (or "No bug found"
with your reasoning).
## Verification
Inputs that would have failed before and pass after the patch.
"""


class DebuggerAgent(BaseAgent):
    """Diagnoses failures in the code with Gemini and proposes a patch; falls back to a simulated placeholder without Gemini."""

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("debugger", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        return run_specialist(
            agent_name="debugger",
            gemini=self.gemini,
            node=node,
            role_prompt=_ROLE_PROMPT,
            placeholder=self._placeholder,
        )

    def _placeholder(self, node: WorkflowNode) -> AgentResult:
        """Used without Gemini: honest, simulated, zero confidence."""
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
