import { useCallback, useMemo, useEffect, useRef } from 'react'
import {
  ReactFlow,
  Background,
  Controls,
  BackgroundVariant,
  useNodesState,
  useEdgesState,
  type Edge,
  type Node,
  type NodeChange,
  type ReactFlowInstance,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import type { Workflow } from '../../types/workflow'
import { edgeId } from '../../types/workflow'
import WorkflowNode, { type WorkflowNodeData } from './WorkflowNode'
import WorkflowEdge from './WorkflowEdge'

const nodeTypes = { workflowNode: WorkflowNode }
const edgeTypes = { workflowEdge: WorkflowEdge }

const COLUMN_WIDTH = 260
const ROW_HEIGHT = 130
const ORIGIN = { x: 50, y: 80 }

/**
 * Column of each node = its depth in the workflow graph (longest path from
 * a start node), so a step a policy splices in mid-run is drawn where it
 * actually runs, and everything after it shifts right. Nodes at the same
 * depth (parallel branches) are stacked in rows.
 */
function computeDepths(workflow: Workflow): Map<string, number> {
  const ids = new Set(workflow.nodes.map((n) => n.id))
  const preds = new Map<string, string[]>()
  for (const id of ids) preds.set(id, [])
  for (const e of workflow.edges) {
    if (ids.has(e.source) && ids.has(e.target)) preds.get(e.target)!.push(e.source)
  }

  const depth = new Map<string, number>()
  const visiting = new Set<string>()
  const visit = (id: string): number => {
    const known = depth.get(id)
    if (known !== undefined) return known
    // A cycle should never reach the UI (the runtime rejects them), but
    // guard anyway rather than recursing forever.
    if (visiting.has(id)) return 0
    visiting.add(id)
    const parents = preds.get(id) ?? []
    const d = parents.length ? Math.max(...parents.map(visit)) + 1 : 0
    visiting.delete(id)
    depth.set(id, d)
    return d
  }
  for (const id of ids) visit(id)
  return depth
}

/**
 * Positions for the visible nodes. Nodes reveal progressively: the first
 * node always, others once they leave 'pending' (or become current).
 */
function computeProgressiveLayout(workflow: Workflow): { nodes: Node<WorkflowNodeData>[]; edges: Edge[] } {
  const allNodes = workflow.nodes
  if (allNodes.length === 0) {
    return { nodes: [], edges: [] }
  }

  const visibleNodes = allNodes.filter(
    (n, i) => i === 0 || n.status !== 'pending' || workflow.current_node === n.id
  )

  const depths = computeDepths(workflow)
  const rowsUsed = new Map<number, number>()

  const nodes: Node<WorkflowNodeData>[] = visibleNodes.map((n) => {
    const col = depths.get(n.id) ?? 0
    const row = rowsUsed.get(col) ?? 0
    rowsUsed.set(col, row + 1)

    return {
      id: n.id,
      type: 'workflowNode',
      position: { x: ORIGIN.x + col * COLUMN_WIDTH, y: ORIGIN.y + row * ROW_HEIGHT },
      data: {
        label: n.name,
        agentType: n.agent_type,
        status: n.status,
      },
    }
  })

  // Filter edges where both source and target are currently visible
  const visibleIds = new Set(visibleNodes.map((n) => n.id))
  const edges: Edge[] = workflow.edges
    .filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target))
    .map((e) => {
      const isTargetActive = workflow.current_node === e.target
      return {
        id: edgeId(e),
        source: e.source,
        target: e.target,
        type: 'workflowEdge',
        animated: isTargetActive,
        data: { active: isTargetActive },
      }
    })

  return { nodes, edges }
}

export default function WorkflowCanvas({ workflow, className }: { workflow: Workflow; className?: string }) {
  const { nodes: initialNodes, edges: initialEdges } = useMemo(
    () => computeProgressiveLayout(workflow),
    [workflow]
  )

  const [nodes, setNodes, onNodesChangeBase] = useNodesState(initialNodes)
  const draggedIds = useRef(new Set<string>())
  const onNodesChange = useCallback(
    (changes: NodeChange<Node<WorkflowNodeData>>[]) => {
      for (const change of changes) {
        if (change.type === 'position' && change.dragging) draggedIds.current.add(change.id)
      }
      onNodesChangeBase(changes)
    },
    [onNodesChangeBase],
  )
  const [edges, setEdges, onEdgesChange] = useEdgesState(initialEdges)
  const rfInstance = useRef<ReactFlowInstance<Node<WorkflowNodeData>, Edge> | null>(null)

  // Sync state whenever the execution workflow state updates
  useEffect(() => {
    const { nodes: updatedNodes, edges: updatedEdges } = computeProgressiveLayout(workflow)

    // Keep positions only for nodes the user dragged; everything else
    // follows the layout, so nodes shift right when a step is inserted.
    setNodes((existingNodes) => {
      const existingPosMap = new Map(existingNodes.map((n) => [n.id, n.position]))
      return updatedNodes.map((newN) => {
        const existingPos = existingPosMap.get(newN.id)
        if (existingPos && draggedIds.current.has(newN.id)) {
          return { ...newN, position: existingPos }
        }
        return newN
      })
    })

    setEdges(updatedEdges)
  }, [workflow, setNodes, setEdges])

  // Recenter on the newly active node (fires on every agent_started, including
  // nodes a policy inserts mid-run) — kept to a primitive dependency so it
  // doesn't refire on every unrelated event.
  useEffect(() => {
    const instance = rfInstance.current
    if (!instance || !workflow.current_node) return
    instance.fitView({ nodes: [{ id: workflow.current_node }], duration: 500, padding: 0.6, maxZoom: 0.9 })
  }, [workflow.current_node])

  // Once the whole workflow is done, zoom back out to show the full chain
  // instead of staying centered on the last active node.
  const isFinished = useMemo(
    () =>
      workflow.nodes.length > 0 &&
      workflow.nodes.every(
        (n) => n.status === 'completed' || n.status === 'failed' || n.status === 'skipped',
      ),
    [workflow.nodes],
  )

  useEffect(() => {
    const instance = rfInstance.current
    if (!instance || !isFinished) return
    instance.fitView({ duration: 600, padding: 0.5, maxZoom: 0.75 })
  }, [isFinished])

  return (
    <div className={className ?? 'h-full w-full'}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onInit={(instance) => {
          rfInstance.current = instance
        }}
        fitView
        fitViewOptions={{ maxZoom: 0.75, padding: 0.5 }}
        minZoom={0.2}
        maxZoom={1.2}
        proOptions={{ hideAttribution: true }}
        colorMode="dark"
      >
        <Background variant={BackgroundVariant.Dots} color="var(--color-border)" gap={24} size={1.5} />
        <Controls showInteractive={true} className="!bg-[var(--color-surface)] !border-[var(--color-border)] text-[var(--color-text)]" />
      </ReactFlow>
    </div>
  )
}
