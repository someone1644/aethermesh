from __future__ import annotations

import threading
from enum import Enum
from typing import Dict, Optional


class ApprovalAction(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    ABORT = "abort"


class ApprovalGate:
    """Lets a running workflow (on a worker thread) wait for a human
    decision that arrives through the API (on the event loop thread).

    - The engine calls ``wait()`` when a high-priority mutation needs a
      human; it blocks until ``resolve()`` is called or the timeout passes.
    - ``abort()`` can be called at any time; the engine checks
      ``abort_requested()`` between steps and stops the run.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: Dict[str, threading.Event] = {}
        self._answers: Dict[str, ApprovalAction] = {}
        self._aborted: set[str] = set()

    def is_waiting(self, workflow_id: str) -> bool:
        with self._lock:
            return workflow_id in self._events

    def wait(self, workflow_id: str, timeout: Optional[float]) -> Optional[ApprovalAction]:
        """Block until a decision for *workflow_id* arrives.

        Returns the action, or None if *timeout* seconds passed first.
        """
        with self._lock:
            if workflow_id in self._aborted:
                return ApprovalAction.ABORT
            event = threading.Event()
            self._events[workflow_id] = event
            self._answers.pop(workflow_id, None)
        try:
            event.wait(timeout)
            with self._lock:
                return self._answers.pop(workflow_id, None)
        finally:
            with self._lock:
                self._events.pop(workflow_id, None)

    def resolve(self, workflow_id: str, action: ApprovalAction) -> bool:
        """Deliver a decision. Returns False if the run is not waiting
        (an abort is still recorded so the run stops at its next step)."""
        with self._lock:
            if action == ApprovalAction.ABORT:
                self._aborted.add(workflow_id)
            event = self._events.get(workflow_id)
            if event is None:
                return False
            self._answers[workflow_id] = action
            event.set()
            return True

    def abort(self, workflow_id: str) -> None:
        self.resolve(workflow_id, ApprovalAction.ABORT)

    def abort_requested(self, workflow_id: str) -> bool:
        with self._lock:
            return workflow_id in self._aborted

    def forget(self, workflow_id: str) -> None:
        with self._lock:
            self._aborted.discard(workflow_id)
            self._answers.pop(workflow_id, None)
