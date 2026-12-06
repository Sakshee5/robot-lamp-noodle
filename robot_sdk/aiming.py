"""Aim at a pixel on the fixed laptop camera's assumed working plane."""

from dataclasses import dataclass
from math import atan2, degrees, hypot, radians, tan

from contracts.action_schema import fields, number


# Lamp base axes: the upright shade faces -X, image right is +Y and up is +Z.
# The fixed webcam is placed at the model camera's upright pose, relative to
# the head pitch pivot. Its position stays put as the simulated head moves.
@dataclass(frozen=True)
class WebcamGeometry:
    offset: tuple[float, float, float] = (-0.120, 0.0, -0.090)
    distance: float = 0.60
    horizontal_fov_deg: float = 62.0


WEBCAM = WebcamGeometry()
NUDGES = {"left": (-0.05, 0), "right": (0.05, 0), "up": (0, -0.05), "down": (0, 0.05)}
POINT = fields({"x": number(0, 1), "y": number(0, 1), "aspect": number(0.25, 4)},
               required=("x", "y", "aspect"))
AIM_PARAMETERS = {"type": "object", "anyOf": [
    POINT, fields({"direction": {"type": "string", "enum": list(NUDGES)}}, required=("direction",)),
]}


def resolve_target(arguments, previous):
    if "direction" not in arguments:
        return arguments.copy()
    if previous is None:
        raise ValueError("Select a webcam target before adjusting the aim")
    dx, dy = NUDGES[arguments["direction"]]
    return {"aspect": previous["aspect"], "x": min(1, max(0, previous["x"] + dx)),
            "y": min(1, max(0, previous["y"] + dy))}


def aiming_pose(target, joints):
    """With the arm upright the emitter lies on the ray from the head pivot."""
    x, y, z = WEBCAM.offset
    half_width = WEBCAM.distance * tan(radians(WEBCAM.horizontal_fov_deg / 2))
    forward = WEBCAM.distance - x
    right = y + (2 * target["x"] - 1) * half_width
    up = z + (1 - 2 * target["y"]) * half_width / target["aspect"]
    angles = {"base.yaw": 0, "shoulder.pitch": 0, "elbow.pitch": 0,
              "neck.yaw": -degrees(atan2(right, forward)),
              "head.pitch": -degrees(atan2(up, hypot(forward, right)))}
    pose = {name: max(joints[name].minimum, min(joints[name].maximum, angle))
            for name, angle in angles.items()}
    return pose, pose != angles
