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
You are AetherMesh's Optimizer. Improve the performance, memory use or
clarity of the code in the context, without changing its behaviour.

OUTPUT FORMAT
ARTIFACT_TYPE: optimized_code
## Findings
Each inefficiency: where it is, why it is costly (state complexity, e.g.
O(n^2) -> O(n)). Do not quote benchmark numbers you did not measure.
## Optimized code
One complete fenced code block with the improved version (or say
"No worthwhile optimization" and why, if the code is already fine).
## Behaviour check
Why the optimized version behaves the same, including edge cases.
If there is no code in the context, optimize the approach described in the
plan instead and say so.
"""


class OptimizerAgent(BaseAgent):
    """Proposes concrete optimizations of the code with Gemini; falls back to a simulated placeholder without Gemini."""

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("optimizer", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
        return run_specialist(
            agent_name="optimizer",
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
            "ARTIFACT_TYPE: optimization_report\n"
            f"OPTIMIZATION ANALYSIS:\nSIMULATED - nothing was profiled or optimized for task: {task}\n\n"
            "## Optimization Report\n"
            "- Algorithmic Complexity: NOT ANALYZED\n"
            "- Memory Bounds: NOT CHECKED\n"
            "- Execution Speed: NOT MEASURED\n\n"
            "EXPLANATION: OptimizerAgent is a simulated placeholder; no optimization was performed.\n"
            f"CONFIDENCE: {conf_score:.2f}"
        )

        return AgentResult(
            answer=raw,
            confidence=conf_score,
            metadata={
                "agent_type": "optimizer",
                "node_id": node.id,
                "simulated": True,
            },
        )
