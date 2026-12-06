"""Lamp model assets, neutral pose in degrees, and URDF joint limits."""

from dataclasses import dataclass
from math import atan2, degrees, hypot
from pathlib import Path
from xml.etree import ElementTree

LAMP_URDF = Path(__file__).resolve().parent / "models" / "lamp" / "dummy_lamp_5dof.urdf"
NEUTRAL_POSE_DEG = {"base.yaw": 0, "shoulder.pitch": 24, "elbow.pitch": -56,
                    "neck.yaw": 0, "head.pitch": -14}
VIEW_POSITION = (-0.99, 1.95, 1.02)
VIEW_TARGET = (-0.03, 0, 0.35)


@dataclass(frozen=True)
class ArmGeometry:
    lower: float
    upper: float
    upright_head_z: float
    emitter_offset: float


def _arm_geometry():
    """Link distances in meters in the model's pitch plane."""
    model = ElementTree.parse(LAMP_URDF)

    def offset(joint, axis=2):
        origin = model.find(f"joint[@name='{joint}']/origin")
        return float(origin.attrib["xyz"].split()[axis])

    # The neck yaw joint rotates around Z, so its axial extension adds to the upper arm.
    lower = offset("elbow_pitch_joint")
    upper = offset("neck_yaw_joint") + offset("head_pitch_joint")
    head_z = offset("base_yaw_joint") + offset("shoulder_pitch_joint") + lower + upper
    emitter = offset("lamp_head_fixed_joint", 0) + offset("light_emitter_fixed_joint", 0)
    return ArmGeometry(lower, upper, head_z, emitter)


ARM = _arm_geometry()


def face_viewer_pose():
    # Orthographic sight lines are parallel. Aim along the outward screen normal.
    x, y, z = (eye - target for eye, target in zip(VIEW_POSITION, VIEW_TARGET))
    # Opposite shoulder/elbow angles leave the neck upright. The head mount adds 180° yaw.
    base = -45
    return {"base.yaw": base, "shoulder.pitch": 24, "elbow.pitch": -24,
            "neck.yaw": degrees(atan2(y, x)) - 180 - base,
            "head.pitch": -degrees(atan2(z, hypot(x, y)))}


@dataclass(frozen=True)
class Joint:
    urdf_name: str
    minimum: float
    maximum: float
    speed: float


def load_joints():
    joints = {}
    for node in ElementTree.parse(LAMP_URDF).findall("joint[@type='revolute']"):
        name = node.attrib["name"]
        limit = node.find("limit").attrib
        public_name = name.removesuffix("_joint").replace("_", ".")
        joints[public_name] = Joint(
            name, *(degrees(float(limit[key])) for key in ("lower", "upper", "velocity"))
        )
    return joints


_JOINT_LIMITS = load_joints()


def offset_pose(start, offsets):
    """Apply relative dance targets within the model's mechanical stops."""
    return {joint: min(_JOINT_LIMITS[joint].maximum, max(_JOINT_LIMITS[joint].minimum, start[joint] + delta))
            for joint, delta in offsets.items()}
