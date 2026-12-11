"""Shared admission and ownership lifecycle for behavior runs."""

from collections import deque
from copy import deepcopy
from time import monotonic
from uuid import uuid4

from statemachine import State, StateChart

from contracts.errors import BehaviorFailure

from .bindings import PhasedPlayback
from .resources import Access


class Run(StateChart):
    allow_event_without_transition = False
    catch_errors_as_events = False
    acquiring = State(initial=True)
    running = State()
    finalizing = State()
    success = State(final=True)
    canceled = State(final=True)
    failed = State(final=True)

    start = acquiring.to(running)
    next_cycle = running.to.itself(internal=True)
    complete = running.to(finalizing)
    cancel = running.to(finalizing)
    fail = acquiring.to(failed) | running.to(failed)
    # Release happens on exit from running. Choose the outcome after cleanup.
    finalizing.to(failed, cond="error")
    finalizing.to(canceled, cond="cancel_reason")
    finalizing.to(success)

    def __init__(self, action, arguments, binding, cycles, sdk_arguments, board):
        self.observations_since = monotonic()
        self.run_id = uuid4().hex
        self.action = action
        self.arguments = deepcopy(arguments)
        self.binding = binding
        self.claims = binding.claims
        self.sdk_arguments = deepcopy(sdk_arguments)
        self.remaining = cycles
        self.board = board
        self.duration_s = 0.0
        self.result = None
        self.error = None
        self.cancel_reason = None
        self.failed_returns = {}
        self.pending_phases = deque()
        super().__init__()

    def acquire(self, active_runs, behavior, retire, yields):
        names = {run.run_id: run.arguments.get("name") for run in active_runs}
        name = self.arguments.get("name")
        peers = [run.run_id for run in active_runs if run.binding is self.binding]
        replacing = set()
        borrow = {}
        if behavior is not None:
            replacing = self.board.replacement_ids(self.claims, behavior.replace, names)
            replacing = {owner for owner in replacing if names[owner] != name}
            if behavior.cancel_existing:
                replacing.update(owner for owner in peers if names[owner] == name)
            borrow = {resource: {owner for owner, peer in names.items() if peer in allowed}
                      for resource, allowed in behavior.borrow.items()}
        # SDK readers share between bindings. Each individual reader has one operation slot.
        remaining = [peer for peer in peers if peer not in replacing]
        if remaining:
            conflicts = {resource: remaining for resource, mode in self.claims.items() if mode == Access.READ}
            if conflicts:
                return conflicts
        # Lenders precede their borrowers in admission order.
        victims = [owner for owner in names if owner in replacing]
        return self.board.acquire(self.run_id, self.claims, self.binding.lend, borrow, victims, retire, yields=yields)

    def admit(self, active_runs, behavior=None, retire=None, *, yields=()):
        if not self.claims and any(run.binding is self.binding for run in active_runs):
            self.record_failure("This operation is already running.", code="ALREADY_RUNNING")
            self.fail()
            return
        conflicts = self.acquire(active_runs, behavior, retire, yields)
        if conflicts:
            self.error = {"code": "RESOURCE_BUSY", "owners": conflicts}
            self.fail()
        else:
            self.start()

    def check_preconditions(self, conditions, record):
        for name, limit in conditions.items():
            check = self.binding.checks[name](limit)
            record("precondition", condition=name, limit=limit, passed=check.passed,
                   reason=check.reason, **check.evidence)
            if not check.passed:
                self.error = {"code": "PRECONDITION_FAILED",
                              "message": check.reason or f"Precondition {name} failed (limit {limit})."}
                self.fail()
                return
            self.sdk_arguments.update(check.arguments)

    def play(self, now):
        self.next_start = now
        cycles = self.remaining
        self.next_cycle()
        self.duration_s = self.cycle_duration
        if cycles > 1 and self.duration_s is not None:
            self.duration_s = round(self.duration_s * cycles, 9)

    def on_next_cycle(self):
        playback = self.binding.start(self.sdk_arguments, self.next_start)
        if isinstance(playback, PhasedPlayback):
            self.pending_phases.extend(playback.phases)
            self.cycle_duration = playback.duration_s
        else:
            self.cycle_duration = playback
        if self.cycle_duration is not None:
            self.next_start += self.cycle_duration
        self.remaining -= 1

    def refresh(self, profile, state):
        # Anchor a late refresh to the preceding cycle's end on the device timeline.
        while not self.binding.active(state):
            if not self.remaining:
                if self.binding.result is not None:
                    result = self.binding.result()
                    if isinstance(result, BehaviorFailure):
                        self.record_failure(result.message, code="BEHAVIOR_FAILED")
                    else:
                        self.result = result
                self.complete()
                break
            if self.cycle_duration is None:
                self.next_start = profile.clock()
            self.next_cycle()
            state = profile.state()
        return state

    def on_exit_running(self, handoff=None):
        self.failed_returns = self.board.release(self.run_id, handoff=handoff, behavior=self.arguments.get("name"))
        for reasons in self.failed_returns.values():
            for reason in reasons:
                self.record_failure(reason, code="RESOURCE_RETURN_FAILED")

    def record_failure(self, message, *, code="EXECUTION_FAILED"):
        if self.error is None:
            self.error = {"code": code, "message": message}
        else:
            self.error["message"] += f". {message}"

    def on_cancel(self, reason="by request"):
        self.cancel_reason = reason or "by request"

    def cancel_work(self):
        self.binding.cancel()

    def snapshot(self):
        status = next(iter(self.configuration_values)).upper()
        name = self.arguments.get("name", self.action)
        if status == "FAILED":
            if self.error["code"] == "RESOURCE_BUSY":
                message = f"Could not start {name}. Busy resources: {', '.join(self.error['owners'])}."
            else:
                message = f"{name} failed: {self.error['message']}"
        else:
            message = {"ACQUIRING": f"Requesting resources for {name}.",
                       "RUNNING": f"Started {name}.", "SUCCESS": f"Finished {name}.",
                       "CANCELED": f"Canceled {name} {self.cancel_reason}."}[status]
        return {"run_id": self.run_id, "action": self.action,
                "arguments": deepcopy(self.arguments), "status": status, "message": message,
                "claims": dict(self.claims), "duration_s": self.duration_s,
                "error": deepcopy(self.error),
                **({"result": deepcopy(self.result)} if self.result is not None else {})}
