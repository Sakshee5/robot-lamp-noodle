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

from .activity import RunActivity
from .run import Run
from .profile import RobotProfile
from .resources import ResourceBoard


class Runtime:
    history_limit = 256

    def __init__(self, profile: RobotProfile):
        self.profile = profile
        self.actions = profile.action_catalog()
        self._activity = RunActivity()
        self._board = ResourceBoard(profile.resources, self._activity.handoff,
                                    clock=profile.clock, on_idle=self._activity.record)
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
                self._cancel_all()
            finally:
                self._sessions.close()

    def _record_observations(self, run):
        for kind, drain in run.binding.observations.items():
            for observed_at in drain():
                # Preserve the capture time even when the host refreshes late.
                self._activity.record(run.run_id, kind, timestamp=time() - (monotonic() - observed_at))
                self._observations.append((kind, observed_at, run.run_id))

    def _active_behavior(self, name):
        return next((run for run in self._active.values() if run.arguments.get("name") == name), None)

    def _record_phases(self, run):
        if run.pending_phases:
            now = self.profile.clock()
            while run.pending_phases and run.pending_phases[0][0] <= now:
                started, name = run.pending_phases.popleft()
                self._activity.record(run.run_id, "phase_started", phase=name, timestamp=time() - (now - started))

    def _deliver(self, run, kind, observed_at):
        handler = run.binding.on_observation.get(kind)
        if handler:
            try:
                handler(observed_at)
            except Exception as exc:
                self._fail(run, exc)
                self._archive(run)

    def _dispatch_observations(self):
        # Process a snapshot so an event emitted by a new run waits for the next tick.
        observations, self._observations = self._observations, []
        for kind, observed_at, source in observations:
            active_names = {run.arguments.get("name") for run in self._active.values()}
            for run in list(self._active.values()):
                if observed_at >= run.observations_since:
                    self._deliver(run, kind, observed_at)
            for name, arguments in self._event_starts.get(kind, ()):
                if name in active_names:
                    continue
                result = self._start("run_behavior", {"name": name, "arguments": arguments},
                                     trigger="event", parent_run_id=source, event=kind)
                run = self._active.get(result["run_id"])
                if run:
                    # The triggering observation predates this new run by construction.
                    run.observations_since = min(run.observations_since, observed_at)
                    self._deliver(run, kind, observed_at)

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
        if self._active.pop(run.run_id, None) is not None:
            # A worker may have emitted its last observation while cancel() joined it.
            self._record_observations(run)
        result = run.snapshot()
        self._activity.finish(result)
        self._history[run.run_id] = result
        if len(self._history) > self.history_limit:
            self._history.popitem(last=False)
        return deepcopy(result)

    def _refresh(self, *, allow_starts=True):
        if self._closed:
            return self.profile.state()
        state = self.profile.state()
        for run in list(self._active.values()):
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
            return state
        if self._observations or self._schedules:
            self._dispatch_observations()
            self._run_schedules()
            state = self.profile.state()
        # Service device-originated requests after reconciling terminal outcomes.
        for run in list(self._active.values()):
            if run.binding.service is not None:
                try:
                    execute = partial(self._execute, parent_run_id=run.run_id)
                    run.binding.service(execute, self._lookup)
                except Exception as exc:
                    self._fail(run, exc)
                    self._archive(run)
                state = self.profile.state()
        return state

    def _fail(self, run, exc):
        logging.getLogger(__name__).exception("Robot run %s failed", run.run_id)
        try:
            run.cancel_work()
        except Exception:
            logging.getLogger(__name__).exception("Failed to cancel SDK work for run %s", run.run_id)
        run.error = {"code": "EXECUTION_FAILED", "message": str(exc)}
        run.fail()

    def state(self):
        with self._lock:
            return self._refresh()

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

    def _cancel(self, run):
        try:
            self._record_phases(run)
            run.cancel_work()
        except Exception as exc:
            run.error = {"code": "EXECUTION_FAILED", "message": str(exc)}
            run.fail()
        else:
            run.cancel()
        return self._archive(run)

    def _cancel_all(self):
        for run in list(self._active.values()):
            self._cancel(run)
        self._observations.clear()

    def cancel(self, run_id):
        with self._lock:
            self._refresh()
            if run_id in self._active:
                return self._cancel(self._active[run_id])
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

    def _execute(self, action, arguments, *, parent_run_id=None, call_id=None):
        validate(arguments, self.actions[action]["parameters"])
        return self._start(action, arguments, trigger="explicit", parent_run_id=parent_run_id, call_id=call_id)

    def _start(self, action, arguments, *, trigger, parent_run_id=None, call_id=None, event=None):
        name = arguments["name"] if action == "run_behavior" else action
        if action == "run_behavior":
            chart, binding, cycles, sdk_arguments = self.profile.resolve(name, arguments.get("arguments", {}))
        else:
            chart, binding, cycles, sdk_arguments = Run, self.profile.bindings[action], 1, arguments
        run = chart(action, arguments, binding, cycles, sdk_arguments, self._board)
        self._activity.begin(run, name, parent_run_id, call_id, trigger, event)
        try:
            run.admit(self._active.values())
        except Exception as exc:
            # A current owner failed to yield. The requesting run has no SDK work to cancel.
            logging.getLogger(__name__).exception("Could not admit run %s", run.run_id)
            run.error = {"code": "EXECUTION_FAILED", "message": str(exc)}
            run.fail()
        if run.is_terminated:
            return self._archive(run)
        self._activity.record(run.run_id, "admitted")

        try:
            if action == "run_behavior":
                run.check_preconditions(self.profile.behaviors[name].preconditions,
                                        partial(self._activity.record, run.run_id))
                if run.is_terminated:
                    return self._archive(run)
            if action == "stop":
                self._cancel_all()
            run.play(self.profile.clock())
            self._record_phases(run)
            if run.duration_s == 0:
                run.refresh(self.profile, self.profile.state())
                self._record_observations(run)
        except Exception as exc:
            self._fail(run, exc)
        if run.is_terminated:
            return self._archive(run)
        self._active[run.run_id] = run
        return run.snapshot()
