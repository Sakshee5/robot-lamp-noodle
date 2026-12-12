"""Bind lamp SDK motion and light timelines to runtime claims and callbacks."""

from dataclasses import replace
from functools import partial

from contracts.action_schema import fields
from contracts.resource_names import BODY_LIGHT, BODY_MOTION, LAMP_LED, LAMP_MOTION
from robot_sdk import Lamp
from robot_sdk.capabilities.definitions import Capability, Output
from runtime.bindings import Binding, PhasedPlayback
from runtime.resources import Access


LAMP_RESOURCE_BY_OUTPUT = {Output.MOTION: LAMP_MOTION, Output.LIGHT: LAMP_LED}


def _bind_capability(lamp: Lamp, capability: Capability) -> Binding:
    def start(arguments, start_at):
        result = lamp.execute(capability.name, arguments, start_at=start_at)
        if "phases" in result:
            return PhasedPlayback(result["duration_s"], result["phases"])
        return result["duration_s"]

    # Stop must be admitted even when an active run owns the lamp outputs.
    claims = {} if capability.name == "stop" else {
        LAMP_RESOURCE_BY_OUTPUT[output]: Access.WRITE for output in capability.outputs}
    return Binding(description=capability.description, parameters=capability.parameters,
                   claims=claims, start=start, active=capability.active,
                   cancel=partial(capability.freeze, lamp))


def lamp_bindings(lamp):
    bindings = {name: _bind_capability(lamp, capability)
                for name, capability in lamp.capabilities.items()}
    if "idle_shift" in bindings:
        bindings["idle_motion"] = replace(
            bindings["idle_shift"],
            description="Play one yieldable idle movement for 5 to 10 seconds (default 5).",
            parameters=fields({"duration_s": {"type": "integer", "minimum": 5, "maximum": 10,
                                              "title": "Duration (seconds)", "examples": [5]}}),
            start=lambda arguments, start_at: lamp.play_idle_window(arguments.get("duration_s", 5), start_at=start_at))
    return bindings


def body_resource_map():
    return {BODY_MOTION: LAMP_RESOURCE_BY_OUTPUT[Output.MOTION], BODY_LIGHT: LAMP_RESOURCE_BY_OUTPUT[Output.LIGHT]}
