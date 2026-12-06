"""Bind lamp SDK motion and light timelines to runtime claims and callbacks."""

from functools import partial

from contracts.resource_names import LAMP_LED, LAMP_MOTION
from robot_sdk import Lamp
from robot_sdk.capabilities.definitions import Capability, Output
from . import Binding
from ..resources import Access


LAMP_RESOURCE_BY_OUTPUT = {Output.MOTION: LAMP_MOTION, Output.LIGHT: LAMP_LED}


def bind_lamp_capability(lamp: Lamp, capability: Capability) -> Binding:
    def start(arguments, start_at):
        return lamp.execute(capability.name, arguments, start_at=start_at)["duration_s"]

    # Stop must be admitted even when an active run owns the lamp outputs.
    claims = {} if capability.name == "stop" else {
        LAMP_RESOURCE_BY_OUTPUT[output]: Access.WRITE for output in capability.outputs}
    return Binding(description=capability.description, parameters=capability.parameters,
                   claims=claims, start=start, active=capability.active,
                   cancel=partial(capability.freeze, lamp))
