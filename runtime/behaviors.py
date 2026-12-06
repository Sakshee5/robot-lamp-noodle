"""Portable behavior definitions. A profile binds each capability to its SDK."""

from dataclasses import dataclass

from contracts.action_schema import fields, validate
from .run import Run


@dataclass(frozen=True)
class Behavior:
    capability: str
    cycles: int = 1
    arguments: dict | None = None  # A preset supplies the SDK arguments itself.
    adjustable_cycles: bool = False
    statechart: type[Run] = Run

    def __post_init__(self):
        if type(self.cycles) is not int or self.cycles < 1:
            raise ValueError("A behavior needs a positive integer cycle count")

    def parameters(self, binding):
        parameters = binding.parameters if self.arguments is None else fields({})
        if not self.adjustable_cycles:
            return parameters
        properties = parameters.get("properties", {})
        if "cycles" in properties:
            raise ValueError(f"{self.capability} already declares a cycles argument")
        # Bound the number of SDK starts a late refresh can replay in one request.
        cycles = {"type": "integer", "minimum": 1, "maximum": 1000}
        return {**parameters, "properties": {**properties, "cycles": cycles}}

    def resolve(self, binding, arguments):
        validate(arguments, self.parameters(binding))
        values = arguments.copy()
        cycles = values.pop("cycles", self.cycles) if self.adjustable_cycles else self.cycles
        sdk_arguments = values if self.arguments is None else self.arguments
        validate(sdk_arguments, binding.parameters)
        return self.statechart, binding, cycles, sdk_arguments


SHARED_BEHAVIORS = {
    "acknowledge": Behavior("nod", 3),
    "pulse": Behavior("pulse", 3, adjustable_cycles=True),
    "blink": Behavior("blink", 3, adjustable_cycles=True),
    "spin": Behavior("spin"),
}


def supported_behaviors(bindings, exposed=()):
    """Expose selected SDK capabilities and any shared behaviors the robot supports."""
    behaviors = {name: Behavior(name) for name in exposed}
    for name, behavior in SHARED_BEHAVIORS.items():
        if behavior.capability in bindings:
            if name in behaviors and behaviors[name].capability != behavior.capability:
                raise ValueError(f"Conflicting behavior definitions for {name}")
            behaviors[name] = behavior
    return behaviors
