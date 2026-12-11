from __future__ import annotations
from models.agent_result import AgentResult
from models.event import RuntimeEvent
from models.execution import (
    ExecutionState,
    ExecutionStatus,
)
from models.node import (
    WorkflowNode,
    NodeStatus,
)
# Agents whose answer is the run's actual deliverable.
DELIVERABLE_AGENTS = frozenset({
    "coder",
    "summarizer",
    "analyst",
    "security_auditor",
    "optimizer",
    "debugger",
})

# Agents that judge or verify the deliverable; their output is never the
# deliverable (the sandbox runner reports on the coder's code).
NON_OUTPUT_AGENTS = frozenset({"reviewer", "evaluator", "critic", "sandbox_runner"})


class StateManager:
    """
    Central interface for updating ExecutionState.
    No other component should directly modify the state.
    """
    def __init__(self, state: ExecutionState):
        self.state = state
        self._confidence_scores: list[float] = []
        # Agent type whose answer is currently the final output, if it is a
        # real deliverable rather than a planning/research fallback.
        self.deliverable_agent: str | None = None
    def start_execution(self) -> None:
        self.state.status = ExecutionStatus.RUNNING
    def complete_execution(self) -> None:
        self.state.status = ExecutionStatus.COMPLETED
    def fail_execution(self) -> None:
        self.state.status = ExecutionStatus.FAILED
    def update_confidence(self, confidence: float) -> None:
        self.state.confidence = confidence
        self.state.metrics.confidence = confidence
    def increment_completed_agents(self) -> None:
        self.state.metrics.completed_agents += 1
    def increment_failed_agents(self) -> None:
        self.state.metrics.failed_agents += 1
    def increment_mutations(self) -> None:
        self.state.metrics.mutations += 1
    def set_execution_time(self, execution_time: float) -> None:
        self.state.metrics.execution_time = execution_time
    def update_repository_status(
        self,
        repository_found: bool,
    ) -> None:
        self.state.repository_found = repository_found
    def update_contradiction_score(
        self,
        score: float,
    ) -> None:
        self.state.contradiction_score = score
    def update_sources(
        self,
        sources: int,
    ) -> None:
        self.state.sources = sources
    def update_final_output(
        self,
        output: str,
    ) -> None:
        self.state.final_output = output
    def apply_agent_result(
        self,
        result: AgentResult,
        *,
        agent_type: str | None = None,
    ) -> None:
        """
        Update execution state using an AgentResult.

        Confidence: simulated placeholder agents do no real work, so they
        are left out entirely. Once the evaluator has scored the output its
        score is the run's confidence. For any other agent, the run's
        confidence is the lower of the latest agent's confidence and the running average,
        so one weak result is not hidden by strong earlier ones (which is
        what kept LowConfidencePolicy from ever firing).

        Final output: only real deliverable agents set it, and a simulated
        placeholder (e.g. the sandbox runner) never overwrites it.
        """
        simulated = bool(result.metadata.get("simulated", False))

        if not simulated:
            self._confidence_scores.append(result.confidence)
            if agent_type == "evaluator":
                computed_conf = result.confidence
            else:
                average = sum(self._confidence_scores) / len(self._confidence_scores)
                computed_conf = min(result.confidence, average)
            self.update_confidence(round(computed_conf, 3))

        self.state.repository_found = result.metadata.get(
            "repository_found",
            self.state.repository_found,
        )
        self.state.contradiction_score = result.metadata.get(
            "contradiction_score",
            self.state.contradiction_score,
        )
        self.state.sources = result.metadata.get(
            "sources",
            self.state.sources,
        )

        if simulated:
            return

        if agent_type in DELIVERABLE_AGENTS:
            self.update_final_output(result.answer)
            self.deliverable_agent = agent_type
        elif self.deliverable_agent is None and agent_type not in NON_OUTPUT_AGENTS:
            # No deliverable yet: show the latest planning/research output
            # rather than an empty result.
            self.update_final_output(result.answer)
    def mark_node_active(
        self,
        node: WorkflowNode,
    ) -> None:
        self.state.workflow.mark_running(node.id)
    def mark_node_completed(
        self,
        node: WorkflowNode,
    ) -> None:
        self.state.workflow.mark_completed(node.id)
        self.increment_completed_agents()

    def mark_node_failed(
        self,
        node: WorkflowNode,
    ) -> None:
        self.state.workflow.mark_failed(node.id)
        self.increment_failed_agents()

    def mark_node_skipped(
        self,
        node: WorkflowNode,
    ) -> None:
        node.status = NodeStatus.SKIPPED
    def add_event(
        self,
        event: RuntimeEvent,
    ) -> None:
        self.state.events.append(event)
    def get_state(self) -> ExecutionState:
        return self.state