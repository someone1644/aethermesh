from __future__ import annotations

import logging
from typing import Optional

from agents.base_agent import BaseAgent
from models.agent_result import AgentResult
from models.node import WorkflowNode

logger = logging.getLogger(__name__)


class OptimizerAgent(BaseAgent):
    """Simulated placeholder: it profiles and optimizes nothing."""

    def __init__(self, gemini_client: Optional[object] = None) -> None:
        super().__init__("optimizer", gemini_client)

    def run(self, node: WorkflowNode) -> AgentResult:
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
