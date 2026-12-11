from __future__ import annotations

from copy import deepcopy

from models.node import NodeStatus
from models.runtime_decision import (
    DecisionAction,
    RuntimeDecision,
)
from models.workflow import Workflow
from runtime.state_manager import StateManager
from runtime.workflow_graph import is_valid_dag

_NOT_STARTED = (NodeStatus.PENDING, NodeStatus.READY)


class MutationEngine:

    def apply(
        self,
        manager: StateManager,
        decision: RuntimeDecision,
    ) -> bool:

        workflow = manager.state.workflow

        if decision.action == DecisionAction.NONE:
            return False

        if decision.action == DecisionAction.ADD and decision.new_node is None:
            return False

        if decision.action == DecisionAction.REMOVE and decision.target_node is None:
            return False

        if decision.action == DecisionAction.REPLACE and (
            decision.target_node is None or decision.new_node is None
        ):
            return False

        if decision.action == DecisionAction.SKIP and not decision.target_nodes:
            return False

        # Simulate on a scratch copy first — reject the mutation outright
        # if it would leave the workflow graph with a cycle, rather than
        # committing a broken graph and discovering it during execution.
        scratch = deepcopy(workflow)
        self._mutate(scratch, decision)

        if not is_valid_dag(scratch):
            return False

        self._mutate(workflow, decision)

        manager.increment_mutations()

        return True

    @staticmethod
    def insertion_targets(workflow: Workflow) -> list[str]:
        """Not-yet-started nodes that directly follow the current node.

        An added node is spliced in between the current node and these, so
        it runs next instead of at some arbitrary later point.
        """
        current = workflow.current_node
        if not current:
            return []
        targets = []
        for edge in workflow.edges:
            if edge.source != current:
                continue
            node = workflow.get_node(edge.target)
            if node is not None and node.status in _NOT_STARTED:
                targets.append(edge.target)
        return targets

    @classmethod
    def _mutate(
        cls,
        workflow: Workflow,
        decision: RuntimeDecision,
    ) -> None:
        """Apply *decision*'s node/edge change to *workflow* in place."""

        if decision.action == DecisionAction.ADD:

            new_id = decision.new_node.id
            current = workflow.current_node
            successors = cls.insertion_targets(workflow)

            workflow.add_node(decision.new_node)

            # Splice the new node in right after whatever was just
            # executing: current -> new -> (current's pending successors).
            # Without this it only depended on the current node, so the
            # topological order could run it after the rest of the
            # workflow, e.g. extra research after the coder had finished.
            if current:
                workflow.edges = [
                    edge
                    for edge in workflow.edges
                    if not (edge.source == current and edge.target in successors)
                ]
                workflow.add_edge(current, new_id)
                for target in successors:
                    workflow.add_edge(new_id, target)

        elif decision.action == DecisionAction.REMOVE:

            workflow.remove_node(decision.target_node)

        elif decision.action == DecisionAction.REPLACE:

            workflow.replace_node(
                decision.target_node,
                decision.new_node,
            )

        elif decision.action == DecisionAction.SKIP:

            for node_id in decision.target_nodes:
                node = workflow.get_node(node_id)
                if node is not None and node.status in _NOT_STARTED:
                    node.status = NodeStatus.SKIPPED
