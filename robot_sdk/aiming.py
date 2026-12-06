"""Aim at a pixel on the fixed laptop camera's assumed working plane."""

from dataclasses import dataclass
from math import atan2, cos, degrees, hypot, radians, sin, tan

from contracts.action_schema import fields, number
from .lamp_model import arm_lengths_to_head_pivot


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


LOWER_ARM, UPPER_ARM = arm_lengths_to_head_pivot()


def _plane_point(target):
    """World axes, with the origin at the *upright* head pivot."""
    x, y, z = WEBCAM.offset
    half_width = WEBCAM.distance * tan(radians(WEBCAM.horizontal_fov_deg / 2))
    return (x - WEBCAM.distance,
            y + (2 * target["x"] - 1) * half_width,
            z + (1 - 2 * target["y"]) * half_width / target["aspect"])


def aiming_pose(target, joints):
    """Choose a coordinated arm posture, then aim the emitter through the world point."""
    x, y, z = _plane_point(target)
    azimuth = degrees(atan2(-y, -x))
    elevation = degrees(atan2(z, hypot(x, y)))

    def bounded(name, angle):
        return max(joints[name].minimum, min(joints[name].maximum, angle))

    # Many postures can illuminate a point. Use one continuous family: the base
    # carries most of the pan; the bent elbow opens as the target rises.
    base = bounded("base.yaw", 0.65 * azimuth)
    shoulder = bounded("shoulder.pitch", 20 + 0.28 * elevation)
    elbow = bounded("elbow.pitch", -34 + 0.55 * elevation)

    # Undo base yaw, then subtract the moving pitch pivot in that frame.
    pan, lower, upper = map(radians, (base, shoulder, shoulder + elbow))
    dx = x * cos(pan) + y * sin(pan) - LOWER_ARM * sin(lower) - UPPER_ARM * sin(upper)
    dy = -x * sin(pan) + y * cos(pan)
    dz = z + LOWER_ARM * (1 - cos(lower)) + UPPER_ARM * (1 - cos(upper))

    # Undo the arm's pitch. The shade faces local -X at zero neck yaw/head pitch.
    local_x = cos(upper) * dx - sin(upper) * dz
    local_z = sin(upper) * dx + cos(upper) * dz
    neck = degrees(atan2(-dy, -local_x))
    head = -degrees(atan2(local_z, hypot(local_x, dy)))
    pose = {"base.yaw": base, "shoulder.pitch": shoulder, "elbow.pitch": elbow,
            "neck.yaw": bounded("neck.yaw", neck), "head.pitch": bounded("head.pitch", head)}
    return pose, pose["neck.yaw"] != neck or pose["head.pitch"] != head
