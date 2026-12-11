from __future__ import annotations

from typing import Optional

from policies.base_policy import BasePolicy
from models.execution import ExecutionState
from models.node import NodeStatus
from models.runtime_decision import RuntimeDecision, DecisionAction

DEFAULT_TIMEOUT_SECONDS = 120.0


class ExecutionTimeoutPolicy(BasePolicy):
    """Reads ExecutionState only. Never mutates Workflow or ExecutionState.

    Policies run after a node has already finished, so removing that node
    would save no time and only erase its result. Once the run is over
    budget, this policy instead skips every step that has not started yet,
    which actually stops the run.
    """

    name = "ExecutionTimeoutPolicy"

    def __init__(self, timeout_seconds: Optional[float] = None):
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else DEFAULT_TIMEOUT_SECONDS
        )

    def evaluate(self, state: ExecutionState) -> RuntimeDecision:
        # execution_time lives on state.metrics, not state directly
        if state.metrics.execution_time <= self.timeout_seconds:
            return RuntimeDecision(policy_name=self.name)

        current = state.workflow.current_node
        remaining = [
            node.id
            for node in state.workflow.nodes
            if node.id != current
            and node.status in (NodeStatus.PENDING, NodeStatus.READY)
        ]
        if not remaining:
            # Nothing left to cut: the run is finishing anyway.
            return RuntimeDecision(policy_name=self.name)

        return RuntimeDecision(
            action=DecisionAction.SKIP,
            target_nodes=remaining,
            reason=(
                f"Execution time {state.metrics.execution_time:.2f}s exceeded "
                f"timeout of {self.timeout_seconds:.2f}s; skipping "
                f"{len(remaining)} remaining step(s)."
            ),
            policy_name=self.name,
            priority=4,
            metadata={
                "execution_time": state.metrics.execution_time,
                "timeout_seconds": self.timeout_seconds,
                "skipped_nodes": remaining,
            },
        )
