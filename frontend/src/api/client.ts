import { API_BASE, USE_MOCKS } from './runtime'
import { runningExecutionState } from '../mocks/executionState'
import type { ExecutionState } from '../types/runtime'
import type { Workflow } from '../types/workflow'

/** Current (or final) state of a run started via /execute/start. */
export async function getExecution(workflowId: string): Promise<ExecutionState> {
  const res = await fetch(`${API_BASE}/execute/${workflowId}`)
  if (!res.ok) throw new Error(`Could not load run ${workflowId} (status ${res.status})`)
  return res.json()
}

export async function submitTask(task: string): Promise<ExecutionState> {
  if (USE_MOCKS) return { ...runningExecutionState, task }
  const res = await fetch(`${API_BASE}/execute`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task }),
  })
  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}))
    throw new Error(errorData.detail || `Execution request failed with status ${res.status}`)
  }
  return res.json()
}

/** Kicks off a background execution; returns immediately so the caller can subscribe to its live stream. */
export async function startTask(task: string): Promise<{ workflow_id: string; workflow: Workflow }> {
  const res = await fetch(`${API_BASE}/execute/start`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task }),
  })
  if (!res.ok) {
    const errorData = await res.json().catch(() => ({}))
    throw new Error(errorData.detail || `Execution request failed with status ${res.status}`)
  }
  return res.json()
}
