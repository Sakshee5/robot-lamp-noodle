"""Coordinate a robot profile's runs, resource claims, and device state."""

import logging
from collections import OrderedDict
from contextlib import ExitStack
from copy import deepcopy
from functools import partial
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
                for listener in self._active.values():
                    handler = listener.binding.on_observation.get(kind)
                    if handler:
                        handler(observed_at)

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

    def _refresh(self):
        state = self.profile.state()
        for run in list(self._active.values()):
            try:
                self._record_observations(run)
                state = run.refresh(self.profile, state)
            except Exception as exc:
                self._fail(run, exc)
                state = self.profile.state()
            if run.is_terminated:
                self._archive(run)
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
            self._refresh()
            return self._execute(action, arguments)

    def _execute(self, action, arguments, *, parent_run_id=None, call_id=None):
        validate(arguments, self.actions[action]["parameters"])
        name = arguments["name"] if action == "run_behavior" else action
        if action == "run_behavior":
            chart, binding, cycles, sdk_arguments = self.profile.resolve(name, arguments.get("arguments", {}))
        else:
            chart, binding, cycles, sdk_arguments = Run, self.profile.bindings[action], 1, arguments
        run = chart(action, arguments, binding, cycles, sdk_arguments, self._board)
        self._activity.begin(run, name, parent_run_id, call_id)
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
            if action == "stop":
                self._cancel_all()
            run.play(self.profile.clock())
            if run.duration_s == 0:
                run.refresh(self.profile, self.profile.state())
        except Exception as exc:
            self._fail(run, exc)
        if run.is_terminated:
            return self._archive(run)
        self._active[run.run_id] = run
        return run.snapshot()
