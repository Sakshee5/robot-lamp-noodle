"""Primitive controls and their model-specific input schemas."""

from contracts.action_schema import fields, number
from ..aiming import BASE_POINT
from .definitions import Capability, Output


DEFAULT_JOINT_DURATION_S = 0.5


def build_primitives(joints, *, move_joints, aim_light_at, set_light, stop) -> dict[str, Capability]:
    targets = fields({name: {**number(joint.minimum, joint.maximum),
                             "title": name.replace(".", " ").capitalize() + " (degrees)"}
                      for name, joint in joints.items()}, minimum=1)
    if joints:
        example_joint = "base.yaw" if "base.yaw" in joints else next(iter(joints))
        joint = joints[example_joint]
        targets["properties"][example_joint]["examples"] = [max(joint.minimum, min(10, joint.maximum))]
    pan_tilt = fields({axis: {"type": "number"} for axis in ("right_deg", "down_deg")},
                      required=("right_deg", "down_deg"))
    definitions = (
        Capability("move_joints", "Move selected joints to absolute angles in degrees.",
                   fields({"joints": targets, "duration_s": {
                       **number(0, 60), "title": "Duration (seconds)",
                       "description": f"Defaults to {DEFAULT_JOINT_DURATION_S} seconds. Joint speed limits can extend the movement.",
                   }}, required=["joints"]),
                   (Output.MOTION,), move_joints),
        Capability("aim_light_at", "Aim at a base-frame point in meters or pan and tilt from the current pose.",
                   {"type": "object", "anyOf": [BASE_POINT, pan_tilt]}, (Output.MOTION,), aim_light_at),
        Capability("set_light", "Set bulb brightness from 0 to 1, its RGB hex color, or both. Omitted settings keep their current values.",
                   fields({"brightness": {**number(0, 1), "examples": [0.5],
                                         "description": "0 is off and 1 is full brightness."},
                           "color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$",
                                     "description": "Enter a hex color such as #ffdc9e for warm white."}}, minimum=1),
                   (Output.LIGHT,), set_light),
        Capability("stop", "Freeze the current pose and brightness.", fields({}),
                   (Output.MOTION, Output.LIGHT), stop),
    )
    return {definition.name: definition for definition in definitions}
