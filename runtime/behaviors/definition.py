"""Portable behavior definitions. A profile binds each capability to its SDK."""

from dataclasses import dataclass, field, replace

from contracts.action_schema import fields, validate
from ..resources import Access
from ..run import Run
from ..triggers import START_MODES


@dataclass(frozen=True)
class Behavior:
    capability: str
    requires: dict[str, Access]
    cycles: int = 1
    arguments: dict | None = None  # A preset supplies the SDK arguments itself.
    adjustable_cycles: bool = False
    statechart: type[Run] = Run
    lends: tuple[str, ...] = ()
    optional_borrow: tuple[str, ...] = ()
    start_modes: tuple[str, ...] = START_MODES
    continuous: bool = False
    emits: tuple[str, ...] = ()
    handles: tuple[str, ...] = ()
    preconditions: dict = field(default_factory=dict)

    def __post_init__(self):
        if set(self.start_modes) - set(START_MODES):
            raise ValueError(f"Unknown behavior start mode in {self.start_modes}")
        if type(self.cycles) is not int or self.cycles < 1:
            raise ValueError("A behavior needs a positive integer cycle count")
        if any(mode not in (Access.READ, Access.WRITE) for mode in self.requires.values()):
            raise ValueError("A behavior resource must require read or write access")
        if any(self.requires.get(resource) != Access.WRITE for resource in self.lends):
            raise ValueError("A behavior can only lend a required write resource")

    def supported_by(self, binding, resources):
        if binding is None or not binding.claims.keys() <= resources:
            return False
        for resource, mode in self.requires.items():
            # An exclusive camera driver can serve a read, but a reader cannot drive an output.
            if resource not in binding.claims or (mode == Access.WRITE and binding.claims[resource] != mode):
                return False
        borrowed = binding.claims.keys() & self.optional_borrow
        return (self.preconditions.keys() <= binding.checks.keys()
                and borrowed == binding.borrow and set(self.lends) == binding.lend.keys()
                and set(self.emits) == binding.observations.keys()
                and set(self.handles) == binding.on_observation.keys())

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


def supported_behaviors(repertoire, bindings, resources, *, resource_map=None):
    """Select requested behaviors whose operation, resources and events the adapter supplies."""
    available = set(resources)
    mapping = resource_map or {}
    supported = {}
    for name, behavior in repertoire.items():
        # Two logical outputs may share one actuator. Keep the stronger claim.
        required = {}
        for role, mode in behavior.requires.items():
            resource = mapping.get(role, role)
            if required.get(resource) != Access.WRITE:
                required[resource] = mode
        resolved = replace(behavior, requires=required,
                           lends=tuple(mapping.get(role, role) for role in behavior.lends),
                           optional_borrow=tuple(mapping.get(role, role) for role in behavior.optional_borrow))
        if resolved.supported_by(bindings.get(behavior.capability), available):
            supported[name] = resolved
    return supported
