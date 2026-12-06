"""Bounded run events and resource ownership, updated under the runtime lock."""

from collections import deque
from copy import deepcopy
from time import time


class RunActivity:
    def __init__(self, limit=256):
        self._events = deque(maxlen=limit)
        self._runs = {}
        self._sequence = 0

    def begin(self, run, name, parent_run_id, call_id, trigger, event):
        context = {"run_id": run.run_id, "action": run.action, "name": name, "trigger": trigger}
        if parent_run_id is not None:
            context["parent_run_id"] = parent_run_id
        if event is not None:
            context["trigger_event"] = event
        if call_id is not None:
            context["call_id"] = call_id
        self._runs[run.run_id] = context
        self.record(run.run_id, "requested")

    def record(self, run_id, kind, *, timestamp=None, **details):
        self._sequence += 1
        self._events.append({**self._runs[run_id], "sequence": self._sequence,
                             "timestamp": time() if timestamp is None else timestamp, "kind": kind, **details})

    def handoff(self, kind, resource, borrower, lender):
        self.record(borrower, kind, resource=resource, lender_run_id=lender,
                    lender_name=self._runs[lender]["name"])

    def finish(self, result):
        run_id = result["run_id"]
        details = {}
        if result["error"]:
            details["error_code"] = result["error"]["code"]
            details["blockers"] = result["error"].get("owners", {})
        if result["status"] in ("CANCELED", "FAILED"):
            details["message"] = result["message"]
        self.record(run_id, result["status"].lower(), **details)
        del self._runs[run_id]

    def snapshot(self, board, after):
        if after == self._sequence:
            return None
        first = self._events[0]["sequence"] if self._events else 0
        reset = after is None or after < first - 1 or after > self._sequence
        events = [event for event in self._events if reset or event["sequence"] > after]
        resources = {
            resource: [{**self._runs[owner], "access": access} for owner, access in owners.items()]
            for resource, owners in board.snapshot().items()
        }
        return {"sequence": self._sequence, "first_sequence": first, "reset": reset,
                "resources": resources, "events": deepcopy(events)}
