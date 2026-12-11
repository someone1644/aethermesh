from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncGenerator

from fastapi import APIRouter, HTTPException
from sse_starlette.sse import EventSourceResponse

from api.schemas import HealthResponse, TaskRequest
from config import settings
from models.event import EventType, RuntimeEvent
from models.execution import ExecutionState, ExecutionStatus
from runtime.engine import RuntimeEngine
from runtime.policy_engine import PolicyEngine
from runtime.replay import ReplayReader
from runtime.workflow_graph import to_node_link_data
from database import save_run, get_all_runs, get_run_by_id
from runtime.approval_gate import ApprovalAction
from services.bootstrap import (
    approval_gate,
    event_logger,
    gemini_client,
    registry,
    workflow_generator,
)
from policies import (
    LowConfidencePolicy,
    MissingRepoPolicy,
    ContradictionPolicy,
    LowSourcesPolicy,
    ExecutionTimeoutPolicy,
)

logger = logging.getLogger(__name__)

router = APIRouter()

# In-memory registry of executions started via /execute/start, keyed by
# workflow_id, so /execute/{id}/stream and /execute/{id} can find them.
# Same lifetime tradeoff as EventLogger's in-memory store: fine for a
# single-process dev/demo deployment, not meant to survive a restart.
_running_states: dict[str, ExecutionState] = {}

# Strong references to background runs: asyncio keeps only weak references
# to tasks, so an unreferenced task can be garbage-collected mid-run.
_background_tasks: set[asyncio.Task] = set()

_FINISHED = (ExecutionStatus.COMPLETED, ExecutionStatus.FAILED)

# workflow_id -> {event_id: state snapshot taken when that event was
# logged}. A client that connects to the stream after events were logged
# gets each one with the state as it was then; attaching the current state
# made a fast run's replayed events all say "completed" (and carry the
# final confidence) while the UI was still stepping through them.
_event_snapshots: dict[str, dict[str, dict]] = {}
_snapshot_listeners: dict[str, object] = {}


def _track_snapshots(state: ExecutionState) -> None:
    workflow_id = state.workflow.id
    snapshots: dict[str, dict] = {}
    _event_snapshots[workflow_id] = snapshots

    def record(event: RuntimeEvent) -> None:
        # Runs synchronously on the engine thread at log time.
        snapshots[event.id] = _state_snapshot(state)

    _snapshot_listeners[workflow_id] = record
    event_logger.add_listener(workflow_id, record)


def _untrack_snapshots(workflow_id: str) -> None:
    _event_snapshots.pop(workflow_id, None)
    listener = _snapshot_listeners.pop(workflow_id, None)
    if listener is not None:
        event_logger.remove_listener(workflow_id, listener)


def _evict_finished_runs() -> None:
    """Keep at most MAX_IN_MEMORY_RUNS finished runs in memory. Evicted
    runs are already saved to SQLite and are served from there."""
    finished = [wid for wid, st in _running_states.items() if st.status in _FINISHED]
    excess = len(finished) - max(0, settings.MAX_IN_MEMORY_RUNS)
    for workflow_id in finished[:max(0, excess)]:
        _running_states.pop(workflow_id, None)
        _untrack_snapshots(workflow_id)
        event_logger.forget(workflow_id)
        approval_gate.forget(workflow_id)


def _persist(state: ExecutionState) -> None:
    try:
        save_run(state.workflow.id, state.model_dump(mode="json"))
    except Exception:
        logger.exception("Failed to save run %r to SQLite.", state.workflow.id)


def _build_policy_engine() -> PolicyEngine:
    # --- TEMPORARY DEBUG HOOK — REMOVE BEFORE DEMO ---
    # Forces ExecutionTimeoutPolicy to trip on (almost) every run by
    # dropping its threshold near zero, instead of making a step sleep
    # past the real 120s default — same visible outcome, far less waiting.
    timeout_seconds = (
        0.001 if settings.DEBUG_FORCE_SCENARIO == "timeout" else None
    )
    return PolicyEngine(
        policies=[
            LowConfidencePolicy(),
            MissingRepoPolicy(),
            ContradictionPolicy(),
            LowSourcesPolicy(),
            ExecutionTimeoutPolicy(timeout_seconds=timeout_seconds),
        ]
    )


def _state_snapshot(state: ExecutionState) -> dict:
    return {
        "status": state.status.value,
        "confidence": state.confidence,
        "final_output": state.final_output,
        "repository_found": state.repository_found,
        "contradiction_score": state.contradiction_score,
        "sources": state.sources,
        "metrics": state.metrics.model_dump(mode="json"),
    }



def _load_saved_state(workflow_id: str) -> ExecutionState | None:
    saved = get_run_by_id(workflow_id)
    return ExecutionState.model_validate(saved) if saved else None


# -----------------------------------------------------------------------
# Health / info
# -----------------------------------------------------------------------


@router.get("/", response_model=HealthResponse)
async def root():
    return HealthResponse(
        status="running",
        version=settings.VERSION,
    )


@router.get("/health")
async def health():
    return {
        "status": "healthy",
        "app": settings.APP_NAME,
        "version": settings.VERSION,
    }


# -----------------------------------------------------------------------
# Execution
# -----------------------------------------------------------------------


@router.post("/execute")
async def execute_task(body: TaskRequest):
    """
    Accept a task, generate a workflow, run the runtime engine,
    and return the final ExecutionState as JSON.
    """
    task = body.task.strip()
    if not task:
        raise HTTPException(status_code=400, detail="Task must not be empty.")

    try:
        # 1. Generate workflow (a blocking Gemini call: keep it off the
        # event loop so other requests are not frozen meanwhile)
        workflow = await asyncio.to_thread(workflow_generator.generate, task)

        # 2. Build execution state
        state = ExecutionState(task=task, workflow=workflow)

        # 3. Assemble policy engine with all registered policies
        policy_engine = _build_policy_engine()

        # 4. Build runtime engine with shared event logger
        engine = RuntimeEngine(
            policy_engine=policy_engine,
            registry=registry,
            event_logger=event_logger,
        )

        # 5. Execute (synchronous — runs in the event loop thread)
        result = await asyncio.to_thread(engine.execute, state)

        # Save run to SQLite database
        await asyncio.to_thread(_persist, result)

        # 6. Return serialized ExecutionState
        return result.model_dump(mode="json")

    except Exception as exc:
        logger.exception("Execution failed for task=%r", task)
        raise HTTPException(
            status_code=500,
            detail=f"Execution failed: {exc}",
        ) from exc


@router.get("/history")
async def get_history():
    """
    Fetch all historical execution runs saved in SQLite database.
    """
    try:
        return get_all_runs()
    except Exception as exc:
        logger.exception("Failed to fetch history from SQLite.")
        return []


@router.post("/execute/{workflow_id}/approve")
async def approve_mutation(workflow_id: str, action: str = "approve"):
    """
    Human-in-the-loop decision for a live run started via /execute/start.

    - approve / reject: answer a run that is paused_for_approval.
    - abort: stop the run, whether paused or running; the remaining steps
      are skipped and the run ends as failed.
    """
    try:
        decision = ApprovalAction(action.lower())
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="action must be one of: approve, reject, abort.",
        ) from None

    state = _running_states.get(workflow_id)
    if state is None:
        if get_run_by_id(workflow_id) is not None:
            raise HTTPException(status_code=409, detail="Run has already finished.")
        raise HTTPException(status_code=404, detail="Workflow not found.")

    if state.status not in (ExecutionStatus.RUNNING, ExecutionStatus.PAUSED_FOR_APPROVAL):
        raise HTTPException(
            status_code=409,
            detail=f"Run is {state.status.value}; nothing to approve.",
        )

    if decision == ApprovalAction.ABORT:
        approval_gate.abort(workflow_id)
        return {"status": "aborting", "workflow_id": workflow_id}

    if not approval_gate.resolve(workflow_id, decision):
        raise HTTPException(status_code=409, detail="Run is not waiting for approval.")
    return {"status": {"approve": "approved", "reject": "rejected"}[decision.value], "workflow_id": workflow_id}


# -----------------------------------------------------------------------
# Replay
# -----------------------------------------------------------------------


@router.get("/replay/{workflow_id}")
async def get_replay(workflow_id: str):
    """
    Reconstruct and return execution replay steps for workflow_id.
    """
    try:
        # First check SQLite DB
        db_state = get_run_by_id(workflow_id)
        if db_state and "events" in db_state:
            return {
                "workflow_id": workflow_id,
                "steps": [
                    {
                        "timestamp": evt.get("timestamp", ""),
                        "node_id": evt.get("details", {}).get("node_id", ""),
                        "agent_name": evt.get("details", {}).get("agent_name", ""),
                        "event_type": evt.get("event_type", ""),
                        "payload": evt.get("details", {}),
                    }
                    for evt in db_state["events"]
                ],
            }

        reader = ReplayReader(event_logger)
        replay = reader.reconstruct(workflow_id)
        return {
            "workflow_id": replay.workflow_id,
            "steps": [
                {
                    "timestamp": step.timestamp.isoformat()
                    if step.timestamp and hasattr(step.timestamp, "isoformat")
                    else str(step.timestamp),
                    "node_id": step.node_id,
                    "agent_name": step.agent_name,
                    "event_type": step.event_type,
                    "payload": step.payload,
                }
                for step in replay.steps
            ],
        }
    except Exception as exc:
        logger.exception("Replay failed for workflow_id=%r", workflow_id)
        raise HTTPException(
            status_code=500,
            detail=f"Replay reconstruction failed: {exc}",
        ) from exc


# -----------------------------------------------------------------------
# Workflow graph
# -----------------------------------------------------------------------


@router.get("/workflow/{workflow_id}/graph")
async def get_workflow_graph(workflow_id: str):
    """
    Node-link representation (networkx.node_link_data) of a workflow's
    graph, built from the same Workflow.nodes/edges the runtime itself
    executes against — so this stays consistent with actual execution
    order by construction rather than being a separately-maintained view.
    """
    state = _running_states.get(workflow_id) or _load_saved_state(workflow_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Unknown workflow_id.")
    return to_node_link_data(state.workflow)


# -----------------------------------------------------------------------
# Live execution (start + SSE stream)
# -----------------------------------------------------------------------


@router.post("/execute/start")
async def start_execute(body: TaskRequest):
    """
    Generate a workflow and kick off execution in the background,
    returning immediately with the workflow_id and initial (all-pending)
    workflow so the caller can seed a live view before subscribing to
    /execute/{workflow_id}/stream.
    """
    task = body.task.strip()
    if not task:
        raise HTTPException(status_code=400, detail="Task must not be empty.")

    workflow = await asyncio.to_thread(workflow_generator.generate, task)
    state = ExecutionState(task=task, workflow=workflow)
    _running_states[workflow.id] = state
    _track_snapshots(state)

    engine = RuntimeEngine(
        policy_engine=_build_policy_engine(),
        registry=registry,
        event_logger=event_logger,
        # Live runs have a UI watching them, so high-priority mutations
        # wait for a human. The synchronous /execute endpoint has no one
        # to ask and never pauses.
        approval_gate=approval_gate,
        approval_min_priority=settings.APPROVAL_MIN_PRIORITY,
        approval_timeout=settings.APPROVAL_TIMEOUT_SECONDS,
    )

    async def _run() -> None:
        try:
            await asyncio.to_thread(engine.execute, state)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Background execution failed for workflow_id=%r", workflow.id
            )
            state.status = ExecutionStatus.FAILED
            state.final_output = state.final_output or f"Execution failed: {exc}"
            event_logger.log(
                state,
                EventType.WORKFLOW_COMPLETED,
                "Workflow execution failed.",
            )
        # Live runs used to be kept only in memory, so /history never
        # showed them and they vanished on restart.
        await asyncio.to_thread(_persist, state)
        _evict_finished_runs()

    task_handle = asyncio.create_task(_run())
    _background_tasks.add(task_handle)
    task_handle.add_done_callback(_background_tasks.discard)

    return {
        "workflow_id": workflow.id,
        "workflow": workflow.model_dump(mode="json"),
    }


@router.get("/execute/{workflow_id}/stream")
async def stream_execute(workflow_id: str):
    """
    Server-Sent Events endpoint for an execution started via /execute/start.
    Replays any events already logged, then streams new ones live until
    workflow_completed, at which point the stream closes.
    """
    state = _running_states.get(workflow_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Unknown workflow_id.")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    snapshots = _event_snapshots.get(workflow_id, {})

    def payload_for(event: RuntimeEvent) -> dict:
        snapshot = snapshots.get(event.id) or _state_snapshot(state)
        return {"event": event.model_dump(mode="json"), "state": snapshot}

    def on_event(event: RuntimeEvent) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, payload_for(event))

    # Register the listener BEFORE snapshotting state.events. Doing it the
    # other way round leaves a gap where an event logged between the
    # snapshot and registration is neither in the snapshot nor delivered
    # live — silently dropped (this is what was swallowing the first
    # agent_started event, making nodes appear to jump straight from
    # pending to completed). Registering first can instead double-deliver
    # an event logged in that same narrow window, so de-dupe by id below.
    event_logger.add_listener(workflow_id, on_event)
    caught_up = list(state.events)
    seen_ids = {event.id for event in caught_up}

    async def _generate() -> AsyncGenerator[dict, None]:
        try:
            for event in caught_up:
                yield {"data": json.dumps(payload_for(event))}
                if event.event_type == EventType.WORKFLOW_COMPLETED:
                    return

            while True:
                payload = await queue.get()
                if payload["event"]["id"] in seen_ids:
                    continue
                yield {"data": json.dumps(payload)}
                if payload["event"]["event_type"] == EventType.WORKFLOW_COMPLETED.value:
                    break
        finally:
            event_logger.remove_listener(workflow_id, on_event)

    return EventSourceResponse(_generate())


@router.get("/execute/{workflow_id}")
async def get_execute_state(workflow_id: str):
    """Poll the current (or final) ExecutionState for a background run."""
    state = _running_states.get(workflow_id)
    if state is not None:
        return state.model_dump(mode="json")
    saved = get_run_by_id(workflow_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="Unknown workflow_id.")
    return saved
