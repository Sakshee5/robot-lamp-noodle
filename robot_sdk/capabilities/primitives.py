"""Primitive controls and their model-specific input schemas."""

from contracts.action_schema import fields, number
from .definitions import Capability, Output


def build_primitives(joints, *, move_joints, set_light, stop) -> dict[str, Capability]:
    targets = fields({name: number(joint.minimum, joint.maximum)
                      for name, joint in joints.items()}, minimum=1)
    definitions = (
        Capability("move_joints", "Move selected joints to absolute angles in degrees.",
                   fields({"joints": targets, "duration_s": number(0, 60)}, required=["joints"]),
                   (Output.MOTION,), move_joints),
        Capability("set_light", "Set bulb brightness from 0 to 1 or its RGB hex color.",
                   fields({"brightness": number(0, 1),
                           "color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$"}}, minimum=1),
                   (Output.LIGHT,), set_light),
        Capability("stop", "Freeze the current pose and brightness.", fields({}),
                   (Output.MOTION, Output.LIGHT), stop),
    )
    return {definition.name: definition for definition in definitions}
