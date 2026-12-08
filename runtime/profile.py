"""Resolve behavior definitions against a robot's configured SDK bindings."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import ContextManager

from contracts.action_schema import check_schema, fields, name_selector, validate
from .behaviors.definition import Behavior
from .bindings import Binding
from .triggers import StartPolicy, policy_for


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
    starts: dict[str, StartPolicy] = field(default_factory=dict)

    def start_policy(self, name):
        return policy_for(name, self.behaviors[name], self.starts)

    @property
    def startup_behaviors(self):
        return tuple((name, policy.launch) for name, policy in self.starts.items() if policy.launch is not None)

    def resolve(self, name, arguments):
        if name not in self.behaviors:
            raise ValueError(f"Unknown behavior: {name}")
        behavior = self.behaviors[name]
        return behavior.resolve(self.bindings[behavior.capability], arguments)

    def _available_peers(self, name, claims, rules, *, loan=False):
        result = {}
        for resource, peers in rules.items():
            if resource not in claims:
                continue
            available = []
            for peer in peers:
                if peer == name or peer not in self.behaviors:
                    continue
                binding = self.bindings.get(self.behaviors[peer].capability)
                if binding and resource in (binding.lend if loan else binding.claims):
                    available.append(peer)
            if available:
                result[resource] = sorted(available)
        return result

    def action_catalog(self):
        for name, binding in self.bindings.items():
            check_schema(binding.parameters, name)
            unknown = binding.claims.keys() - self.resources
            if unknown:
                raise ValueError(f"{name} claims unknown resources: {sorted(unknown)}")
        unknown = self.starts.keys() - self.behaviors.keys()
        if unknown:
            raise ValueError(f"Unknown behavior in start policy: {sorted(unknown)}")
        explicit = {}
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
            policy = self.start_policy(name)
            enabled = policy.describe()
            if enabled.keys() - behavior.start_modes:
                raise ValueError(f"{name} does not support the configured start modes: {list(enabled)}")
            for arguments in policy.automatic_arguments():
                self.resolve(name, arguments)
            if policy.explicit:
                explicit[name] = behavior
            entries[name] = {
                "capability": behavior.capability, "description": binding.description,
                "parameters": deepcopy(behavior.parameters(binding)), "cycles": behavior.cycles,
                "claims": dict(binding.claims), "lend": sorted(binding.lend), "yields": sorted(behavior.yields),
                "borrow": self._available_peers(name, binding.claims, behavior.borrow, loan=True),
                "replace": self._available_peers(name, binding.claims, behavior.replace),
                "cancel_existing": behavior.cancel_existing, "interrupt_on": list(behavior.interrupt_on),
                "statechart": behavior.statechart.__name__, "continuous": behavior.continuous,
                "requires": dict(behavior.requires),
                "preconditions": deepcopy(behavior.preconditions),
                "emits": sorted(binding.observations), "handles": sorted(binding.on_observation),
                "on_startup": policy.launch is not None, "start_modes": list(behavior.start_modes),
                "enabled_starts": enabled,
            }

        catalog = {
            "run_behavior": {"name": "run_behavior", "description": "Start a configured robot behavior.",
                             "parameters": behavior_parameters(explicit, self.bindings), "behaviors": entries},
            "cancel_run": {"name": "cancel_run", "description": "Cancel one run by its run ID.",
                           "parameters": fields({"run_id": {"type": "string"}}, required=["run_id"])},
        }
        if "stop" in self.bindings:
            stop = self.bindings["stop"]
            if stop.claims:
                raise ValueError("stop must be able to cancel active owners without claims")
            catalog["stop"] = {"name": "stop", "description": stop.description, "parameters": stop.parameters}
        return catalog
