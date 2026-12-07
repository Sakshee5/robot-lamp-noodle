"""Local bedtime and persisted explicit nap intent for the lamp."""

import json
import os
from datetime import datetime, time as day_time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

from contracts.action_schema import fields, number
from runtime.bindings import Binding


def bedtime_ends_at(timestamp):
    now = datetime.fromtimestamp(timestamp)
    day = now.date()
    if now.hour >= 23:
        day += timedelta(days=1)
    elif now.hour >= 7:
        return None
    return datetime.combine(day, day_time(7)).timestamp()


class LampSleep:
    def __init__(self, *, wall_clock=time, path=None):
        self.wall_clock = wall_clock
        self.path = path
        self.reason = None
        self.until = None
        self.voice = None
        self.resume_voice = False
        self.light = None
        if path is not None and path.exists():
            record = json.loads(path.read_text())
            self.reason, self.until = record["reason"], record["until"]
            self.resume_voice = record["resume_voice"]
            self.light = record["light"]
            if self.reason not in ("privacy", "timer"):
                raise ValueError("Invalid saved lamp sleep state")

    @classmethod
    def local(cls):
        directory = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        return cls(path=directory / "lamp-HRI" / "nap.json")

    def save(self):
        if self.path is None:
            return
        if self.reason not in ("privacy", "timer"):
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as file:
            try:
                json.dump({key: getattr(self, key) for key in ("reason", "until", "resume_voice", "light")}, file)
                file.flush()
                os.fsync(file.fileno())
                os.replace(file.name, self.path)
            finally:
                Path(file.name).unlink(missing_ok=True)

    def status(self):
        deferred = bedtime_ends_at(self.until) if self.reason == "timer" else None
        return {"asleep": bool(self.reason), "reason": self.reason, "wake_at": deferred or self.until,
                "deferred_to_morning": deferred is not None}

    def binding(self):
        return Binding("Sleep until Wake up, or for the requested number of minutes.",
                       fields({"minutes": number(1 / 60, 525600)}), {},
                       start=self._start, active=lambda state: bool(self.reason), cancel=lambda: None)

    def _start(self, arguments, now):
        minutes = arguments.get("minutes")
        if self.reason is None:
            self.reason = "timer" if minutes is not None else "privacy"
            self.until = self.wall_clock() + minutes * 60 if minutes is not None else None
