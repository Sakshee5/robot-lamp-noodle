"""Start methods a profile enables and the arguments for each automatic invocation."""

from copy import deepcopy
from dataclasses import asdict, dataclass, field
from math import isfinite


START_MODES = ("explicit", "launch", "event", "schedule")


@dataclass(frozen=True)
class Schedule:
    every_s: float
    arguments: dict = field(default_factory=dict)

    def __post_init__(self):
        if type(self.every_s) not in (int, float) or not isfinite(self.every_s) or self.every_s <= 0:
            raise ValueError("Schedule interval must be a finite positive number of seconds")


@dataclass(frozen=True)
class StartPolicy:
    explicit: bool = True
    launch: dict | None = None
    events: dict[str, dict] = field(default_factory=dict)
    schedule: Schedule | None = None

    def __post_init__(self):
        if type(self.explicit) is not bool:
            raise ValueError("Explicit start must be enabled or disabled")
        if any(not isinstance(event, str) or not event.strip() for event in self.events):
            raise ValueError("An event start requires a nonempty event name")

    def describe(self):
        enabled = {}
        if self.explicit:
            enabled["explicit"] = True
        if self.launch is not None:
            enabled["launch"] = deepcopy(self.launch)
        if self.events:
            enabled["event"] = deepcopy(self.events)
        if self.schedule is not None:
            enabled["schedule"] = asdict(self.schedule)
        return enabled

    def automatic_arguments(self):
        if self.launch is not None:
            yield self.launch
        yield from self.events.values()
        if self.schedule is not None:
            yield self.schedule.arguments


def policy_for(name, behavior, policies):
    """A profile override replaces the default explicit-only policy."""
    if name in policies:
        return policies[name]
    return StartPolicy(explicit="explicit" in behavior.start_modes)
