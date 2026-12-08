"""A scheduler run polls independent rules and emits observations through ordinary event routing."""

from functools import partial
from random import randint

from contracts.action_schema import fields
from runtime.bindings import Binding
from runtime.triggers import Observation


class IdleMotionRule:
    def __init__(self, resource):
        self.resource = resource
        self.period = None
        self.due = None

    def poll(self, now, board):
        period = board.free_period(self.resource)
        if period is None:
            return
        if period is not self.period:
            self.period = period
            delay = randint(30, 60) if period.previous_behavior == "idle_motion" else 60
            self.due = period.since + delay
        if self.due is not None and now >= self.due:
            self.due = None  # One occurrence per uninterrupted free period.
            yield Observation(payload={"duration_s": randint(5, 10)},
                              is_current=lambda: board.free_period(self.resource) is period)


def scheduler_binding(rule_factories):
    rules = {}

    def start(arguments, start_at):
        rules.update({kind: factory() for kind, factory in rule_factories.items()})

    def drain(kind, now, board):
        rule = rules.get(kind)
        return rule.poll(now, board) if rule is not None else ()

    return Binding("Emit due events for the configured timing rules.", fields({}), {},
                   start, lambda state: True, rules.clear,
                   observations={kind: partial(drain, kind) for kind in rule_factories})
