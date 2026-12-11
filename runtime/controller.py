"""Coordinate a robot profile's runs, resource claims, and device state."""

import logging
from collections import OrderedDict
from contextlib import ExitStack
from copy import deepcopy
from functools import partial
from math import inf, nextafter
from threading import Lock
from time import monotonic, time

from contracts.action_schema import validate
from contracts.errors import BehaviorFailure, exception_reason

from .activity import RunActivity
from .run import Run
from .profile import RobotProfile
from .resources import HandoffRollbackError, ResourceBoard


class Runtime:
    history_limit = 256

    def __init__(self, profile: RobotProfile):
        self.profile = profile
        self.actions = profile.action_catalog()
        self._activity = RunActivity()
        self._board = ResourceBoard(profile.resources, self._activity.handoff, clock=profile.clock)
        self._lock = Lock()
        self._active = {}
        self._history = OrderedDict()
        self._closed = False
        self._launched = False
        self._observations = []
        self._event_starts = {}
        self._schedules = {}
        now = profile.clock()
        for name, policy in profile.starts.items():
            for event, arguments in policy.events.items():
                self._event_starts.setdefault(event, []).append((name, arguments))
            if policy.schedule:
                self._schedules[name] = (now + policy.schedule.every_s, policy.schedule)
        with ExitStack() as sessions:
            for resource, open_session in profile.device_sessions:
                try:
                    sessions.enter_context(open_session())
                except (OSError, RuntimeError) as exc:
                    logging.getLogger(__name__).warning("%s unavailable at startup: %s", resource, exc)
            self._sessions = sessions.pop_all()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._cancel_all("during runtime shutdown")
            finally:
                self._sessions.close()

    def _record_observations(self, run):
        for kind, drain in run.binding.observations.items():
            for observation in drain(self.profile.clock(), self._board):
                # Preserve the capture time even when the host refreshes late.
                details = {"payload": deepcopy(observation.payload)} if observation.payload else {}
                self._activity.record(run.run_id, kind, timestamp=time() - (monotonic() - observation.observed_at),
                                      **details)
                self._observations.append((kind, observation, run.run_id))

    def on_exit_running(self, machine):
        # A worker can emit a final observation while its cancel callback joins it.
        try:
            self._record_observations(machine)
        except Exception as exc:
            machine.record_failure(f"Could not collect final observations: {exception_reason(exc)}")

    def _active_behavior(self, name):
        return next((run for run in self._active.values() if run.arguments.get("name") == name), None)

    def _active_runs(self):
        # A failed resource return can retire another run during this pass.
        for run_id in tuple(self._active):
            if run_id in self._active:
                yield self._active[run_id]

    def _record_phases(self, run):
        if run.pending_phases:
            now = self.profile.clock()
            while run.pending_phases and run.pending_phases[0][0] <= now:
                started, name = run.pending_phases.popleft()
                self._activity.record(run.run_id, "phase_started", phase=name, timestamp=time() - (now - started))

    def _deliver(self, run, kind, observation):
        handler = run.binding.on_observation.get(kind)
        if handler:
            try:
                handler(observation)
            except Exception as exc:
                self._fail(run, exc)
                self._archive(run)

    def _dispatch_observations(self):
        # Process a snapshot so an event emitted by a new run waits for the next tick.
        observations, self._observations = self._observations, []
        for kind, observation, source in observations:
            if observation.is_current and (source not in self._active or not observation.is_current()):
                continue
            observed_at = observation.observed_at
            active_names = {run.arguments.get("name") for run in self._active.values()}
            for run in self._active_runs():
                if observed_at >= run.observations_since:
                    self._deliver(run, kind, observation)
            for name, arguments in self._event_starts.get(kind, ()):
                if name in active_names:
                    continue
                if observation.is_current and (source not in self._active or not observation.is_current()):
                    break
                values = observation.payload if arguments is None else arguments
                result = self._start("run_behavior", {"name": name, "arguments": values},
                                     trigger="event", parent_run_id=source, event=kind)
                run = self._active.get(result["run_id"])
                if run:
                    # The triggering observation predates this new run by construction.
                    run.observations_since = min(run.observations_since, observed_at)
                    self._deliver(run, kind, observation)

    def _run_schedules(self):
        now = self.profile.clock()
        for name, (due, schedule) in self._schedules.items():
            if now >= due:
                # Coalesce missed ticks and keep the interval anchored to the original cadence.
                remaining = schedule.every_s - (now - due) % schedule.every_s
                next_due = max(now + remaining, nextafter(now, inf))
                self._schedules[name] = (next_due, schedule)
                if self._active_behavior(name) is None:
                    self._start("run_behavior", {"name": name, "arguments": schedule.arguments}, trigger="schedule")

    def launch(self):
        """Submit the profile's launch rules once, after the host is ready."""
        with self._lock:
            if self._closed:
                raise ValueError("Runtime is closed")
            if self._launched:
                return []
            self._launched = True
            return [self._start("run_behavior", {"name": name, "arguments": arguments}, trigger="launch")
                    for name, arguments in self.profile.startup_behaviors if self._active_behavior(name) is None]

    def _archive(self, run):
        self._active.pop(run.run_id, None)
        result = run.snapshot()
        self._activity.finish(result)
        self._history[run.run_id] = result
        if len(self._history) > self.history_limit:
            self._history.popitem(last=False)
        for lender_id, reasons in run.failed_returns.items():
            lender = self._active.get(lender_id)
            if lender is not None:
                self._fail(lender, RuntimeError(". ".join(reasons)), code="RESOURCE_RETURN_FAILED")
                self._archive(lender)
        return deepcopy(result)

    def _refresh(self, *, allow_starts=True):
        if self._closed:
            return
        state = self.profile.state()
        for run in self._active_runs():
            try:
                self._record_observations(run)
                state = run.refresh(self.profile, state)
                self._record_phases(run)
            except Exception as exc:
                self._fail(run, exc)
                state = self.profile.state()
            if run.is_terminated:
                self._archive(run)
        if not allow_starts:
            return
        if self._observations or self._schedules:
            self._dispatch_observations()
            self._run_schedules()
        # Service device-originated requests after reconciling terminal outcomes.
        for run in self._active_runs():
            if run.binding.service is not None:
                try:
                    execute = partial(self._execute, parent_run_id=run.run_id)
                    run.binding.service(execute, self._lookup)
                except Exception as exc:
                    if not run.is_terminated:
                        self._fail(run, exc)
                        self._archive(run)

    def _fail(self, run, exc, *, code="EXECUTION_FAILED"):
        reason = exception_reason(exc)
        logging.getLogger(__name__).error("Robot run %s failed: %s", run.run_id, reason,
                                          exc_info=exc)
        run.record_failure(reason, code=code)
        try:
            run.cancel_work()
        except Exception as cleanup_error:
            logging.getLogger(__name__).exception("Failed to cancel SDK work for run %s", run.run_id)
            run.record_failure(f"Could not cancel SDK work: {exception_reason(cleanup_error)}")
        run.fail()

    def state(self):
        with self._lock:
            self._refresh()
            return self.profile.state()

    def resources(self):
        with self._lock:
            self._refresh()
            return self._board.snapshot()

    def activity(self, after=None):
        """Observe committed events and owners without advancing any runs."""
        with self._lock:
            return self._activity.snapshot(self._board, after)

    def _lookup(self, run_id):
        if run_id in self._active:
            return self._active[run_id].snapshot()
        return deepcopy(self._history[run_id])

    def get(self, run_id):
        with self._lock:
            self._refresh()
            return self._lookup(run_id)

    def _cancel(self, run, reason, *, yielding=False, handoff=None):
        try:
            self._record_phases(run)
            run.cancel_work()
        except Exception as exc:
            if yielding:
                # Keep the owner alive if its driver fails to freeze.
                raise
            run.record_failure(f"Could not cancel SDK work: {exception_reason(exc)}")
            run.fail(handoff=handoff)
        else:
            run.cancel(reason=reason, handoff=handoff)
        return self._archive(run)

    def _retire(self, run_id, *, successor, yielding=False, handoff=None):
        reason = f"after yielding to {successor}" if yielding else f"by {successor}"
        result = self._cancel(self._active[run_id], reason, yielding=yielding, handoff=handoff)
        if result["error"]:
            raise RuntimeError(result["message"])

    def _cancel_all(self, reason):
        for run in self._active_runs():
            self._cancel(run, reason)
        self._observations.clear()

    def cancel(self, run_id):
        with self._lock:
            self._refresh(allow_starts=False)
            return self._cancel_by_id(run_id)

    def _cancel_by_id(self, run_id):
        if run_id in self._active:
            return self._cancel(self._active[run_id], "by request")
        return self._lookup(run_id)

    def run_behavior(self, name, arguments=None):
        request = {"name": name}
        if arguments is not None:
            request["arguments"] = arguments
        return self.execute("run_behavior", request)

    def execute(self, action, arguments):
        if action == "cancel_run":
            validate(arguments, self.actions[action]["parameters"])
            return self.cancel(arguments["run_id"])

        with self._lock:
            if self._closed:
                raise ValueError("Runtime is closed")
            self._refresh(allow_starts=action != "stop")
            return self._execute(action, arguments)

    def _execute(self, action, arguments, *, parent_run_id=None, call_id=None, user_requested=True):
        if parent_run_id is not None and parent_run_id not in self._active:
            raise ValueError("Requesting run has ended")
        validate(arguments, self.actions[action]["parameters"])
        if action == "cancel_run":
            return self._cancel_by_id(arguments["run_id"])
        trigger = "explicit" if user_requested else "volunteered"
        return self._start(action, arguments, trigger=trigger, parent_run_id=parent_run_id, call_id=call_id)

    def _continue_matching(self, name, binding, arguments, interaction, call_id):
        if not interaction or not interaction.cancel_existing or not binding.matches_active:
            return None
        existing = self._active_behavior(name)
        if existing is None or not binding.matches_active(arguments):
            return None
        borrowers = self._board.borrowers_of(existing.run_id)
        for resource, owner in borrowers.items():
            if self._active[owner].arguments.get("name") not in interaction.replace.get(resource, ()):
                return None  # Ordinary admission reports the blocking borrower.
        for owner in dict.fromkeys(borrowers.values()):
            self._retire(owner, successor=name)
        self._activity.record(existing.run_id, "reused", request_call_id=call_id)
        return {**existing.snapshot(), "reused": True, "message": f"Continuing the existing {name} run."}

    def _start(self, action, arguments, *, trigger, parent_run_id=None, call_id=None, event=None):
        name = arguments["name"] if action == "run_behavior" else action
        if action == "run_behavior":
            try:
                chart, binding, cycles, sdk_arguments = self.profile.resolve(name, arguments.get("arguments", {}))
            except ValueError as exc:
                if trigger != "event":
                    raise
                binding = self.profile.bindings[self.profile.behaviors[name].capability]
                run = Run(action, arguments, binding, 1, {}, self._board)
                self._activity.begin(run, name, parent_run_id, call_id, trigger, event)
                run.record_failure(exception_reason(exc), code="INVALID_EVENT_ARGUMENTS")
                run.fail()
                return self._archive(run)
        else:
            chart, binding, cycles, sdk_arguments = Run, self.profile.bindings[action], 1, arguments
        run = chart(action, arguments, binding, cycles, sdk_arguments, self._board)
        behavior = self.profile.behaviors.get(name) if action == "run_behavior" else None
        interaction = behavior if behavior and trigger in behavior.interrupt_on else None
        try:
            if binding.prepare:
                prepared = binding.prepare(run.sdk_arguments)
                if isinstance(prepared, BehaviorFailure):
                    self._activity.begin(run, name, parent_run_id, call_id, trigger, event)
                    run.record_failure(prepared.message, code="BEHAVIOR_FAILED")
                    run.fail()
                    return self._archive(run)
                run.sdk_arguments = prepared
            reused = self._continue_matching(name, binding, run.sdk_arguments, interaction, call_id)
            if reused:
                return reused
        except Exception as exc:
            self._activity.begin(run, name, parent_run_id, call_id, trigger, event)
            logging.getLogger(__name__).exception("Could not prepare %s", name)
            run.record_failure(exception_reason(exc))
            run.fail()
            return self._archive(run)

        self._activity.begin(run, name, parent_run_id, call_id, trigger, event)
        preconditions = behavior.preconditions if behavior else {}
        record = partial(self._activity.record, run.run_id)
        try:
            if binding.check_before_admission or (interaction and (interaction.replace or interaction.cancel_existing)):
                run.check_preconditions(preconditions, record)
                if run.is_terminated:
                    return self._archive(run)
                preconditions = {}
            run.admit(self._active.values(), interaction, partial(self._retire, successor=name),
                      yields=behavior.yields if behavior else ())
        except Exception as exc:
            # A current owner failed to yield. The requesting run has no SDK work to cancel.
            logging.getLogger(__name__).exception("Could not admit run %s", run.run_id)
            if isinstance(exc, HandoffRollbackError):
                run.failed_returns = exc.failed_returns
            run.record_failure(f"Could not acquire resources: {exception_reason(exc)}")
            run.fail()
        if run.is_terminated:
            return self._archive(run)
        self._activity.record(run.run_id, "admitted")

        try:
            if preconditions:
                run.check_preconditions(preconditions, record)
                if run.is_terminated:
                    return self._archive(run)
            if action == "stop":
                self._cancel_all("by the stop command")
            if binding.observations:
                run.add_listener(self)
            run.play(self.profile.clock())
            self._record_phases(run)
            if run.duration_s == 0:
                run.refresh(self.profile, self.profile.state())
                if not run.is_terminated:
                    self._record_observations(run)
        except Exception as exc:
            self._fail(run, exc)
        if run.is_terminated:
            return self._archive(run)
        self._active[run.run_id] = run
        return run.snapshot()
