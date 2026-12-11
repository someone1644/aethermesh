from __future__ import annotations

import logging
import time
from copy import deepcopy
from typing import Any

from agents.context_utils import format_shared_context
from agents.registry import AgentRegistry
from config import settings

from models.agent_result import AgentResult
from models.event import EventType
from models.execution import ExecutionState, ExecutionStatus
from models.node import NodeStatus, WorkflowNode
from models.runtime_decision import DecisionAction, RuntimeDecision

from runtime.approval_gate import ApprovalAction, ApprovalGate
from runtime.decision_engine import DecisionEngine
from runtime.event_logger import EventLogger
from runtime.mutation_engine import MutationEngine
from runtime.policy_engine import PolicyEngine
from runtime.state_manager import StateManager
from runtime.workflow_graph import next_ready_node

logger = logging.getLogger(__name__)

# Agents that call Gemini. Only these are paced by GEMINI_AGENT_DELAY_SECONDS;
# local and simulated agents have no API rate limit to respect.
_GEMINI_AGENTS = frozenset({
    "planner", "researcher", "coder", "reviewer", "evaluator", "critic",
    "analyst", "optimizer", "debugger", "security_auditor",
})


class RuntimeEngine:

    def __init__(
        self,
        policy_engine: PolicyEngine,
        registry: AgentRegistry,
        event_logger: EventLogger | None = None,
        *,
        approval_gate: ApprovalGate | None = None,
        approval_min_priority: int = 0,
        approval_timeout: float | None = None,
    ):
        self.policy_engine = policy_engine
        self.registry = registry

        # Human-in-the-loop: when a gate is given, a policy decision with
        # priority >= approval_min_priority (> 0) pauses the run until a
        # human approves, rejects or aborts it through the API.
        self.approval_gate = approval_gate
        self.approval_min_priority = approval_min_priority
        self.approval_timeout = approval_timeout
        self._declined_policies: set[str] = set()
        self._paused_seconds = 0.0
        self._aborted = False

        self.decision_engine = DecisionEngine()
        self.mutation_engine = MutationEngine()
        self.logger = event_logger or EventLogger()

    def execute(
        self,
        state: ExecutionState,
    ) -> ExecutionState:

        manager = StateManager(state)

        manager.start_execution()

        self.logger.workflow_started(state)

        start_time = time.time()
        self._declined_policies = set()
        self._paused_seconds = 0.0
        self._aborted = False

        workflow = state.workflow
        shared_context: dict[str, str] = {}
        delay_s = max(0.0, settings.GEMINI_AGENT_DELAY_SECONDS)

        while workflow.has_next():

            if self._abort_requested(state):
                self._abort(manager, state, "Run aborted by a human operator.")
                break

            # Graph-aware selection: the next PENDING/READY node in
            # topological order (networkx), not just list position — same
            # result as before for today's linear workflows, but correct
            # if a workflow ever branches.
            node = next_ready_node(workflow)

            if node is None:
                break

            workflow.current_node = node.id

            if delay_s > 0 and self._calls_gemini(node.agent_type):
                time.sleep(delay_s)

            prepared = self._prepare_node(
                node,
                shared_context,
                deliverable=state.final_output if manager.deliverable_agent else "",
            )

            manager.mark_node_active(prepared)

            self.logger.agent_started(
                state,
                prepared.id,
                prepared.agent_type,
            )

            try:
                result = self.execute_agent(prepared)
            except Exception as exc:
                logger.error(
                    "Agent '%s' (node=%s) crashed: %s",
                    prepared.agent_type,
                    prepared.id,
                    exc,
                )
                manager.mark_node_failed(prepared)
                self.logger.agent_completed(
                    state,
                    prepared.id,
                    prepared.agent_type,
                    confidence=0.0,
                    failed=True,
                )
                continue

            shared_context[prepared.agent_type] = result.answer

            self.process_result(
                manager,
                prepared,
                result,
            )

            # Update current elapsed execution time before evaluating
            # policies. Time spent waiting for a human does not count.
            manager.set_execution_time(time.time() - start_time - self._paused_seconds)

            # Evaluate policies and apply mutations while node is active
            try:
                self._evaluate_and_mutate(manager, state)
            except Exception as exc:
                logger.error(
                    "Policy evaluation failed: %s",
                    exc,
                )

            # Mark node completed after policy evaluation
            manager.mark_node_completed(prepared)

            self.logger.agent_completed(
                state,
                prepared.id,
                prepared.agent_type,
                confidence=result.confidence,
            )

        elapsed = time.time() - start_time - self._paused_seconds
        manager.set_execution_time(elapsed)

        # A run that was aborted or where an agent crashed did not complete
        # normally; say so instead of reporting it as a success.
        if self._aborted or state.metrics.failed_agents > 0:
            manager.fail_execution()
        else:
            manager.complete_execution()

        self.logger.workflow_completed(state)

        return manager.get_state()

    # ------------------------------------------------------------------
    # Human-in-the-loop
    # ------------------------------------------------------------------

    def _needs_approval(self, decision: RuntimeDecision) -> bool:
        return (
            self.approval_gate is not None
            and self.approval_min_priority > 0
            and decision.priority >= self.approval_min_priority
        )

    def _abort_requested(self, state: ExecutionState) -> bool:
        return (
            self.approval_gate is not None
            and self.approval_gate.abort_requested(state.workflow.id)
        )

    def _request_approval(
        self,
        manager: StateManager,
        state: ExecutionState,
        decision: RuntimeDecision,
    ) -> ApprovalAction | None:
        """Pause the run until a human answers (or the timeout passes).

        Returns the human's action, or None on timeout (treated as reject:
        an unattended run never applies a gated mutation).
        """
        details: dict[str, Any] = {
            "policy": decision.policy_name,
            "action": decision.action.value,
            "priority": decision.priority,
            "proposal": decision.reason,
            "timeout_seconds": self.approval_timeout,
        }
        if decision.new_node is not None:
            details["new_node_name"] = decision.new_node.name
            details["new_node_agent_type"] = decision.new_node.agent_type
        if decision.target_nodes:
            details["target_nodes"] = list(decision.target_nodes)

        state.status = ExecutionStatus.PAUSED_FOR_APPROVAL
        self.logger.log(
            state,
            EventType.APPROVAL_REQUESTED,
            f"Waiting for human approval: {decision.reason}",
            details,
        )

        paused_at = time.time()
        answer = self.approval_gate.wait(state.workflow.id, self.approval_timeout)
        self._paused_seconds += time.time() - paused_at

        manager.start_execution()
        outcome = answer.value if answer is not None else "timeout"
        reason = {
            "approve": "Human approved the mutation.",
            "reject": "Human rejected the mutation; continuing without it.",
            "abort": "Human aborted the run.",
            "timeout": "No human answer before the timeout; continuing without the mutation.",
        }[outcome]
        self.logger.log(
            state,
            EventType.APPROVAL_RESOLVED,
            reason,
            {"policy": decision.policy_name, "outcome": outcome},
        )
        return answer

    def _abort(self, manager: StateManager, state: ExecutionState, reason: str) -> None:
        """Skip every step that has not started and mark the run aborted."""
        if self._aborted:
            return
        self._aborted = True
        for node in state.workflow.nodes:
            if node.status in (NodeStatus.PENDING, NodeStatus.READY):
                node.status = NodeStatus.SKIPPED
                self.logger.node_skipped(state, node.id, reason=reason)

    def _calls_gemini(self, agent_type: str) -> bool:
        if agent_type not in _GEMINI_AGENTS:
            return False
        agent = self.registry.get(agent_type)
        client = getattr(agent, "gemini", None)
        return bool(getattr(client, "has_api_key", False))

    @staticmethod
    def _prepare_node(
        node: WorkflowNode,
        shared_context: dict[str, str],
        *,
        deliverable: str = "",
    ) -> WorkflowNode:
        """Inject accumulated context before an agent runs."""
        prepared = deepcopy(node)
        metadata: dict[str, Any] = dict(prepared.metadata)
        metadata["shared_context"] = dict(shared_context)

        if prepared.agent_type in ("coder", "reviewer", "evaluator"):
            metadata["context"] = format_shared_context(shared_context)

        if prepared.agent_type in ("reviewer", "evaluator"):
            # Judge the actual deliverable (e.g. the summarizer's report in
            # an analysis workflow), not always the coder's or planner's text.
            metadata["artifact"] = deliverable or shared_context.get(
                "coder",
                shared_context.get("planner", ""),
            )

        prepared.metadata = metadata
        return prepared

    def execute_agent(
        self,
        node: WorkflowNode,
    ) -> AgentResult:

        agent = self.registry.get(node.agent_type)

        if agent is None:
            raise ValueError(
                f"No registered agent for '{node.agent_type}'"
            )

        return agent.run(node)

    def process_result(
        self,
        manager: StateManager,
        node: WorkflowNode,
        result: AgentResult,
    ) -> None:

        manager.apply_agent_result(result, agent_type=node.agent_type)

    def _evaluate_and_mutate(
        self,
        manager: StateManager,
        state: ExecutionState,
    ) -> None:
        """Run policies, pick the winning decision, apply mutation."""

        decisions = [
            d
            for d in self.policy_engine.evaluate(manager.state)
            # A policy a human declined is not re-asked on every later step.
            if d.policy_name not in self._declined_policies
        ]

        decision = self.decision_engine.select(
            decisions,
        )

        if decision is not None:

            self.logger.policy_triggered(
                state,
                decision.policy_name,
                decision.reason,
            )

            if self._needs_approval(decision):
                answer = self._request_approval(manager, state, decision)
                if answer == ApprovalAction.ABORT:
                    self._abort(manager, state, "Run aborted by a human operator.")
                    return
                if answer != ApprovalAction.APPROVE:
                    self._declined_policies.add(decision.policy_name)
                    return

            # Where an added node gets spliced in, captured before the
            # mutation so the UI can draw the same edges as the runtime.
            insert_after = state.workflow.current_node
            insert_before = MutationEngine.insertion_targets(state.workflow)

            applied = self.mutation_engine.apply(
                manager,
                decision,
            )

            if applied:

                if decision.action == DecisionAction.ADD:

                    self.logger.node_added(
                        state,
                        decision.new_node.id,
                        name=decision.new_node.name,
                        agent_type=decision.new_node.agent_type,
                        after=insert_after,
                        before=insert_before,
                    )

                elif decision.action == DecisionAction.SKIP:

                    for node_id in decision.target_nodes:
                        self.logger.node_skipped(
                            state,
                            node_id,
                            reason=decision.reason,
                        )

                elif decision.action == DecisionAction.REMOVE:

                    self.logger.node_removed(
                        state,
                        decision.target_node,
                    )

                elif decision.action == DecisionAction.REPLACE:

                    self.logger.node_replaced(
                        state,
                        decision.target_node,
                        decision.new_node.id,
                        name=decision.new_node.name,
                        agent_type=decision.new_node.agent_type,
                    )

            else:

                # MutationEngine rejects a mutation that would leave the
                # workflow graph with a cycle (or is otherwise malformed) —
                # don't silently drop it, record why.
                self.logger.log(
                    state,
                    EventType.POLICY_TRIGGERED,
                    (
                        f"Mutation rejected — applying it would break the "
                        f"workflow graph (policy={decision.policy_name}, "
                        f"action={decision.action.value})."
                    ),
                    {
                        "policy": decision.policy_name,
                        "action": decision.action.value,
                        "rejected": True,
                    },
                )