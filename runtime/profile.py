"""Resolve behavior definitions against a robot's configured SDK bindings."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import ContextManager

from contracts.action_schema import check_schema, fields, name_selector, validate
from .behaviors import Behavior
from .bindings import Binding


def behavior_parameters(behaviors, bindings):
    """Group behaviors with identical input schemas into one tool signature."""
    schema = name_selector(behaviors)
    groups = []
    descriptions = []
    for name, behavior in behaviors.items():
        binding = bindings[behavior.capability]
        description = binding.description
        if behavior.adjustable_cycles:
            description += f" Omit cycles for {behavior.cycles} repetitions."
        elif behavior.cycles > 1:
            description += f" Performs this movement {behavior.cycles} times per call."
        descriptions.append(f"{name} — {description}")
        parameters = behavior.parameters(binding)
        for existing, names in groups:
            if parameters == existing:
                names.append(name)
                break
        else:
            groups.append((parameters, [name]))

    if groups:
        schema["properties"]["name"]["description"] = "\n".join(descriptions)
        schema["properties"]["arguments"] = {"type": "object", "anyOf": [
            {**deepcopy(parameters), "description": "Arguments for " + ", ".join(names) + "."}
            for parameters, names in groups
        ]}
    return schema


@dataclass(frozen=True)
class RobotProfile:
    clock: Callable[[], float]
    state: Callable[[], dict]
    resources: tuple[str, ...]
    bindings: dict[str, Binding]
    behaviors: dict[str, Behavior]
    device_sessions: tuple[tuple[str, Callable[[], ContextManager]], ...] = ()
    startup_behaviors: tuple[tuple[str, dict], ...] = ()

    def resolve(self, name, arguments):
        if name not in self.behaviors:
            raise ValueError(f"Unknown behavior: {name}")
        behavior = self.behaviors[name]
        return behavior.resolve(self.bindings[behavior.capability], arguments)

    def action_catalog(self):
        for name, binding in self.bindings.items():
            check_schema(binding.parameters, name)
            unknown = binding.claims.keys() - self.resources
            if unknown:
                raise ValueError(f"{name} claims unknown resources: {sorted(unknown)}")
        startup = {name for name, _ in self.startup_behaviors}
        entries = {}
        for name, behavior in self.behaviors.items():
            if name in ("stop", "cancel_run", "run_behavior") or behavior.capability == "stop":
                raise ValueError(f"Reserved behavior: {name}")
            if behavior.capability not in self.bindings:
                raise ValueError(f"{name} requires missing capability {behavior.capability}")
            binding = self.bindings[behavior.capability]
            if not behavior.supported_by(binding, set(self.resources)):
                raise ValueError(f"{name}: binding does not satisfy behavior requirements")
            if behavior.arguments is not None:
                validate(behavior.arguments, binding.parameters, f"run_behavior.{name}")
            entries[name] = {
                "capability": behavior.capability, "description": binding.description,
                "parameters": deepcopy(behavior.parameters(binding)), "cycles": behavior.cycles,
                "claims": dict(binding.claims), "lend": sorted(binding.lend), "borrow": sorted(binding.borrow),
                "statechart": behavior.statechart.__name__, "continuous": behavior.continuous,
                "requires": dict(behavior.requires), "optional_borrow": list(behavior.optional_borrow),
                "emits": sorted(binding.observations), "handles": sorted(binding.on_observation),
                "on_startup": name in startup,
            }
        for name, arguments in self.startup_behaviors:
            self.resolve(name, arguments)

        catalog = {
            "run_behavior": {"name": "run_behavior", "description": "Start a configured robot behavior.",
                             "parameters": behavior_parameters(self.behaviors, self.bindings), "behaviors": entries},
            "cancel_run": {"name": "cancel_run", "description": "Cancel one run by its run ID.",
                           "parameters": fields({"run_id": {"type": "string"}}, required=["run_id"])},
        }
        if "stop" in self.bindings:
            stop = self.bindings["stop"]
            if stop.claims:
                raise ValueError("stop must be able to cancel active owners without claims")
            catalog["stop"] = {"name": "stop", "description": stop.description, "parameters": stop.parameters}
        return catalog
