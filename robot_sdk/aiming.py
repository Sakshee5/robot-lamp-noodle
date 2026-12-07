"""Analytic pointing for Noodle's five-joint arm. Targets are meters in URDF base_link."""

from math import atan2, cos, degrees, hypot, radians, sin

from contracts.action_schema import fields
from .lamp_model import ARM


BASE_POINT = fields({axis: {"type": "number"} for axis in ("x", "y", "z")}, required=("x", "y", "z"))


def aiming_pose(target, joints):
    """Choose a coordinated arm posture, then aim the emitter through the world point."""
    x, y = target["x"], target["y"]
    z = target["z"] - ARM.upright_head_z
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
    dx = x * cos(pan) + y * sin(pan) - ARM.lower * sin(lower) - ARM.upper * sin(upper)
    dy = -x * sin(pan) + y * cos(pan)
    dz = z + ARM.lower * (1 - cos(lower)) + ARM.upper * (1 - cos(upper))

    # Undo the arm's pitch. The shade faces local -X at zero neck yaw/head pitch.
    local_x = cos(upper) * dx - sin(upper) * dz
    local_z = sin(upper) * dx + cos(upper) * dz
    neck = degrees(atan2(-dy, -local_x))
    head = -degrees(atan2(local_z, hypot(local_x, dy)))
    pose = {"base.yaw": base, "shoulder.pitch": shoulder, "elbow.pitch": elbow,
            "neck.yaw": bounded("neck.yaw", neck), "head.pitch": bounded("head.pitch", head)}
    # A target between the head pivot and the emitting surface lies behind the beam.
    limited = (pose["neck.yaw"] != neck or pose["head.pitch"] != head
               or hypot(dx, dy, dz) < ARM.emitter_offset)
    return pose, limited
