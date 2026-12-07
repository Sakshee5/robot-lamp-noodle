"""Lamp sleep transitions run under the same lock as behavior admission."""

import logging

from contracts.resource_names import AUDIO_OUTPUT
from runtime import Runtime
from .sleep import bedtime_ends_at


class LampRuntime(Runtime):
    def __init__(self, profile, sleep):
        self.sleep = sleep
        self.sleep_run = None
        self.override_until = None
        self.last_interaction = profile.clock()
        self.foreground = set()
        self.shutdown_error = None
        self.save_error = None
        if sleep.reason and ("voice_session" not in profile.behaviors
                             or profile.start_policy("voice_session").launch is None):
            sleep.resume_voice = False
        night = bedtime_ends_at(sleep.wall_clock())
        super().__init__(profile, start_devices=not (night or sleep.reason))
        if sleep.reason or night:
            self._start_sleep(night)

    def _start_sleep(self, night):
        if self.sleep.reason is None:
            self.sleep.reason, self.sleep.until = "bedtime", night
        self._start("run_behavior", {"name": "sleep"}, trigger="schedule")

    def _child(self, name, arguments, parent):
        return super()._start("run_behavior", {"name": name, "arguments": arguments},
                              trigger="event", parent_run_id=parent, event="sleep_transition")

    def _save(self):
        try:
            self.sleep.save()
            self.save_error = None
        except OSError as exc:
            self.save_error = "Could not save lamp sleep state"
            logging.getLogger(__name__).error("%s: %s", self.save_error, exc)

    def _shut_devices(self):
        try:
            keep = (AUDIO_OUTPUT,) if self.sleep.voice is not None else ()
            self._close_devices(keep=keep)
            self.shutdown_error = None
        except RuntimeError as exc:
            self.shutdown_error = str(exc)
            logging.getLogger(__name__).error("%s", exc)

    def _enter(self, run_id, parent):
        self.sleep_run = run_id
        self.override_until = None
        if self.sleep.light is None:
            self.sleep.light = self.profile.state()["led"].copy()
        voice = self._active_behavior("voice_session")
        self.sleep.resume_voice = self.sleep.resume_voice or voice is not None
        farewell = voice and voice.run_id == parent and self.sleep.voice
        if farewell:
            farewell.prepare_farewell()
        for run in self._active_runs():
            if run.run_id != run_id and not (farewell and run is voice):
                self._cancel(run, "for sleep")
        self._observations.clear()
        self._shut_devices()
        self._save()
        self._child("droop", {}, run_id)
        self._child("dim", {}, run_id)

    def _wake(self, reason):
        if not self.sleep.reason:
            return
        parent = self.sleep_run
        self.sleep.reason = self.sleep.until = self.sleep_run = None
        for run in self._active_runs():
            if run.run_id == parent:
                run.complete()
                self._archive(run)
            else:
                self._cancel(run, "on waking")
        self._observations.clear()
        self.override_until = bedtime_ends_at(self.sleep.wall_clock())
        self.last_interaction = self.profile.clock()
        self._save()
        self._open_devices()
        self.shutdown_error = None
        self._child("neutral", {}, parent)
        self._child("set_light", self.sleep.light, parent)
        self.sleep.light = None
        starts = {name: args for name, args in self.profile.startup_behaviors
                  if self._launched and self.profile.behaviors[name].continuous}
        if self.sleep.resume_voice and "voice_session" in self.profile.behaviors:
            starts.setdefault("voice_session", {})
        self.sleep.resume_voice = False
        for name, args in starts.items():
            self._child(name, args, parent)
        if self.sleep.voice and reason in ("timer", "bedtime"):
            self.sleep.voice.notify_wake(reason)

    def wake(self):
        with self._lock:
            if self._closed:
                raise ValueError("Runtime is closed")
            self._wake("manual")
            return self._status()

    def _status(self):
        return {**self.sleep.status(), "sensor_error": self.shutdown_error, "storage_error": self.save_error}

    def _reconcile_sleep(self):
        now = self.sleep.wall_clock()
        night = bedtime_ends_at(now)
        if self.sleep.reason:
            if self.sleep.reason == "timer" and now >= self.sleep.until and night:
                self.sleep.reason, self.sleep.until = "bedtime", night
                self._save()
            if ((self.sleep.reason == "timer" and now >= self.sleep.until)
                    or (self.sleep.reason == "bedtime" and not night)):
                self._wake(self.sleep.reason)
            elif self.sleep.reason == "bedtime":
                self.sleep.until = night
            return
        if not night:
            self.override_until = None
            return
        if self.override_until == night:
            voice = self.sleep.voice
            if voice and voice.take_interaction():
                self.last_interaction = self.profile.clock()
            if self.foreground or self.profile.clock() - self.last_interaction < 600:
                return
        self._start_sleep(night)

    def _refresh(self, *, allow_starts=True):
        if self._closed:
            return
        self._reconcile_sleep()
        super()._refresh(allow_starts=allow_starts and not self.sleep.reason)
        if self.sleep.reason and self.sleep.voice is None and self._sessions:
            self._shut_devices()

    def state(self):
        with self._lock:
            self._refresh()
            return {**self.profile.state(), "sleep": self._status()}

    def _launch(self):
        if not self._closed and self.sleep.reason:
            self._launched = True
            return []
        return super()._launch()

    def _archive(self, run):
        if run.run_id in self.foreground:
            self.foreground.remove(run.run_id)
            self.last_interaction = self.profile.clock()
        return super()._archive(run)

    def _cancel_by_id(self, run_id):
        if self.sleep.reason and run_id == self.sleep_run:
            raise ValueError("Use Wake up to end sleep")
        return super()._cancel_by_id(run_id)

    def _start(self, action, arguments, *, trigger, parent_run_id=None, call_id=None, event=None):
        name = arguments.get("name", action)
        starting_sleep = name == "sleep" and self.sleep_run is None
        if self.sleep.reason and not starting_sleep:
            raise ValueError("Lamp is asleep. Use Wake up.")
        result = super()._start(action, arguments, trigger=trigger, parent_run_id=parent_run_id,
                                call_id=call_id, event=event)
        if starting_sleep and result["status"] == "RUNNING":
            self._enter(result["run_id"], parent_run_id)
            result["result"] = self._status()
        elif trigger == "explicit" and result["status"] in ("SUCCESS", "RUNNING"):
            self.last_interaction = self.profile.clock()
            if result["status"] == "RUNNING" and not self.profile.behaviors[name].continuous:
                self.foreground.add(result["run_id"])
        return result
