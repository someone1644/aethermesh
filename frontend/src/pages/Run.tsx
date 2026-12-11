import { useMemo, useState } from 'react'
import { useRuntime } from '../hooks/useRuntime'
import { useRuntimeStore } from '../store/runtimeStore'
import StatusBadge from '../components/common/StatusBadge'
import FinalOutput from '../components/chat/FinalOutput'
import { ConfidenceMeter } from '../components/sidebar/MetricsPanel'
import EventLog from '../components/sidebar/EventLog'
import PolicyTriggerChip from '../components/sidebar/PolicyTriggerChip'
import AgentIdentityCard from '../components/sidebar/AgentIdentityCard'
import WorkflowCanvas from '../components/workflow/WorkflowCanvas'
import { API_BASE, USE_MOCKS } from '../api/runtime'

export default function Run() {
  const { executionState, policyDecisions } = useRuntime()
  const patchExecutionState = useRuntimeStore((s) => s.patchExecutionState)
  const [approving, setApproving] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const lastMutation = useMemo(
    () => [...policyDecisions].reverse().find((d) => d.action === 'replace'),
    [policyDecisions],
  )

  const mutationNote = lastMutation
    ? `↻ mutation: ${lastMutation.target_node} replaced by ${lastMutation.new_node} — ${lastMutation.reason}`
    : undefined

  // The backend is the source of truth: the run's status changes arrive as
  // events on the live stream (approval_resolved, node_skipped, ...), so
  // this only sends the decision and reports errors.
  const handleAction = async (action: 'approve' | 'reject' | 'abort') => {
    setApproving(true)
    setActionError(null)
    const workflowId = executionState.workflow.id
    if (USE_MOCKS || !workflowId) {
      patchExecutionState({ status: action === 'abort' ? 'failed' : 'running' })
      setApproving(false)
      return
    }
    try {
      const res = await fetch(`${API_BASE}/execute/${workflowId}/approve?action=${action}`, {
        method: 'POST',
      })
      if (!res.ok) {
        const body = await res.json().catch(() => ({}))
        setActionError(body.detail || `Request failed with status ${res.status}`)
      }
    } catch {
      setActionError('Could not reach the runtime.')
    } finally {
      setApproving(false)
    }
  }

  const isPaused = executionState.status === 'paused_for_approval'
  const isActive = isPaused || executionState.status === 'running'

  // The proposal the run is waiting on: the latest approval_requested event.
  const pendingApproval = useMemo(() => {
    if (!isPaused) return null
    const events = executionState.events
    for (let i = events.length - 1; i >= 0; i -= 1) {
      if (events[i].event_type === 'approval_requested') return events[i]
    }
    return null
  }, [isPaused, executionState.events])

  // Show the result panel once the run has finished. Keying it off the last
  // node in the list opened it early, because policies append recovery
  // nodes to the end of the list as soon as they are added.
  const showResultPanel = ['completed', 'failed'].includes(executionState.status)

  return (
    <div className="flex h-screen">
      {/* LEFT COLUMN — diagram, confidence, event log */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <div className="flex-1 overflow-y-auto">
          <div className="mx-auto max-w-7xl space-y-8 p-8">
            <div className="flex items-start justify-between gap-4">
              <div>
                <h1 className="text-lg font-semibold text-[var(--color-text)]">
                  {executionState.task || 'No task running'}
                </h1>
                <p className="mt-1 text-sm text-[var(--color-text-muted)]">Live execution view</p>
              </div>
              <div className="flex items-center gap-3">
                {isActive && !isPaused && (
                  <button
                    type="button"
                    onClick={() => handleAction('abort')}
                    disabled={approving}
                    className="rounded border border-[var(--color-status-failed)] px-3 py-1 font-mono text-xs font-semibold text-[var(--color-status-failed)] hover:bg-[#FDECEA] disabled:opacity-50"
                  >
                    Abort Run
                  </button>
                )}
                <StatusBadge status={executionState.status} />
              </div>
            </div>

            {actionError && (
              <p className="font-mono text-xs text-[var(--color-status-failed)]">{actionError}</p>
            )}

            {/* Human-in-the-loop: the backend is paused waiting for this answer. */}
            {isPaused && (
              <div className="rounded-lg border border-[var(--color-accent)] bg-[#FEF3E2] p-4 text-sm text-[#92400E]">
                <div className="flex items-center justify-between gap-4">
                  <div>
                    <span className="font-semibold uppercase tracking-wide">
                      Human Approval Required
                    </span>
                    <p className="mt-0.5 text-xs text-[#B45309]">
                      {pendingApproval
                        ? `${String(pendingApproval.details.policy ?? 'A policy')} proposes: ${String(pendingApproval.details.proposal ?? pendingApproval.reason)}`
                        : 'A policy proposed a high-priority change to the workflow.'}
                    </p>
                    {pendingApproval?.details.new_node_name != null && (
                      <p className="mt-0.5 text-xs text-[#B45309]">
                        Adds step: {String(pendingApproval.details.new_node_name)}
                      </p>
                    )}
                    {typeof pendingApproval?.details.timeout_seconds === 'number' && (
                      <p className="mt-0.5 text-xs text-[#B45309]">
                        With no answer in {Math.round(pendingApproval.details.timeout_seconds as number)}s the change is rejected and the run continues.
                      </p>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => handleAction('approve')}
                      disabled={approving}
                      className="rounded bg-[#D97706] px-3.5 py-1.5 font-mono text-xs font-semibold text-white hover:opacity-90 disabled:opacity-50"
                    >
                      Approve
                    </button>
                    <button
                      type="button"
                      onClick={() => handleAction('reject')}
                      disabled={approving}
                      className="rounded border border-[#D97706] px-3 py-1.5 font-mono text-xs font-semibold text-[#92400E] hover:bg-white/40 disabled:opacity-50"
                    >
                      Reject
                    </button>
                    <button
                      type="button"
                      onClick={() => handleAction('abort')}
                      disabled={approving}
                      className="rounded border border-[var(--color-status-failed)] px-3 py-1.5 font-mono text-xs font-semibold text-[var(--color-status-failed)] hover:bg-white/40 disabled:opacity-50"
                    >
                      Abort Run
                    </button>
                  </div>
                </div>
              </div>
            )}

            {/* Relative anchor so the expanded event log can overlay the diagram exactly. */}
            <div className="relative">
              <div className="h-[360px] w-full rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-2 shadow-sm">
                <WorkflowCanvas workflow={executionState.workflow} />
                {mutationNote && <p className="p-3 font-mono text-xs text-[#B45309]">{mutationNote}</p>}
              </div>

              <div className="mt-8 flex items-start gap-8">
                <div className="flex-1">
                  <ConfidenceMeter confidence={executionState.confidence} />
                </div>
                <div className="w-56 shrink-0">
                  <PolicyTriggerChip events={executionState.events} />
                </div>
              </div>

              <div className="mt-8">
                <EventLog events={executionState.events} />
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* RIGHT PANEL — agent identity + result, shown only once the final step is underway */}
      {showResultPanel && (
        <aside className="w-[320px] shrink-0 space-y-4 overflow-y-auto border-l border-[var(--color-border)] bg-[var(--color-bg)] px-4 pb-4 pt-8">
          <AgentIdentityCard />
          <FinalOutput output={executionState.final_output} />
        </aside>
      )}
    </div>
  )
}
