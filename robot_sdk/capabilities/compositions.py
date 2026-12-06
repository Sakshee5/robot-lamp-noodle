"""Composed lamp capabilities built from timed motion and brightness targets."""

from ..lamp_model import NEUTRAL_POSE_DEG, face_viewer_pose
from .dance_scores import STAYIN_ALIVE, UPTOWN_FUNK
from .gangnam import gangnam_bounce, gangnam_lights
from .definitions import Composition, Output


def nod(start):
    pitch = start["head.pitch"]
    # At the lower-facing stop, start the nod in the opposite direction.
    excursion = pitch + 22 if pitch < 15 else pitch - 22
    return [(0.45, {"head.pitch": excursion}), (0.5, {"head.pitch": pitch})]


def stand(start):
    return [(1.2, {joint: 0 for joint in start})]


def neutral(start):
    # The joint speed limits determine the return time, including zero at rest.
    return [(0, NEUTRAL_POSE_DEG)]


def look_at_screen(start):
    screen = face_viewer_pose()
    return [(0.85, screen), (0.35, screen), (0.75, screen), (0.85, NEUTRAL_POSE_DEG)]


def greeting_blink(start):
    return [(0.07, {"brightness": 0}), (0.16, {"brightness": 0}), (0.10, start)]


def droop(start):
    return [(1.4, {"shoulder.pitch": 40, "elbow.pitch": -91, "head.pitch": 31})]


def spin(start):
    return [(1.2, {"base.yaw": -100}), (2.5, {"base.yaw": 100}),
            (1.2, {"base.yaw": start["base.yaw"]})]


def excited(start):
    tuck = {"shoulder.pitch": 32, "elbow.pitch": -69, "head.pitch": 4}
    perk = {"shoulder.pitch": 17, "elbow.pitch": -45, "head.pitch": -23}
    return [
        (0.42, tuck),
        (0.55, {**perk, "neck.yaw": -15}),
        (0.55, tuck),
        (0.55, {**perk, "neck.yaw": 15}),
        (0.28, {"head.pitch": -31}),
        (0.7, start),
    ]


def curious(start):
    # The eyes find something first. The body follows for a closer inspection.
    return [
        (0.48, {"neck.yaw": 27}),
        (0.32, {"neck.yaw": 27}),
        (0.85, {"base.yaw": 22, "neck.yaw": 5, "shoulder.pitch": 4,
                "elbow.pitch": -69, "head.pitch": -27}),
        (0.52, {"head.pitch": -8}),
        (0.48, {"head.pitch": -8}),
        (0.95, start),
    ]


def shy(start):
    return [
        (0.85, {"base.yaw": -30, "neck.yaw": -18, "shoulder.pitch": 39,
                "elbow.pitch": -81, "head.pitch": 20}),
        (0.55, {"head.pitch": 20}),
        (0.9, {"neck.yaw": 34, "head.pitch": -9}),  # Peek over the tucked arm.
        (0.35, {"neck.yaw": 34}),
        (0.95, start),
    ]


def shy_glow(start):
    dim = {"brightness": 0.35 * start["brightness"]}
    return [(0.85, dim), (0.55, dim), (2.2, start)]


def pulse(start):
    return [(0.55, {"brightness": 0}), (0.8, {"brightness": 1}), (0.55, start)]


def blink(start):
    low, high = {"brightness": 0}, {"brightness": 1}
    return [(0, low), (0.18, low), (0, high), (0.18, high), (0, start)]


GESTURES = {item.name: item for item in (
    Composition("nod", {Output.MOTION: nod}),
    Composition("stand", {Output.MOTION: stand}),
    Composition("neutral", {Output.MOTION: neutral}),
    Composition("greet_person", {Output.MOTION: look_at_screen, Output.LIGHT: greeting_blink},
                light_after_motion_beats=2),
    Composition("droop", {Output.MOTION: droop}),
    Composition("spin", {Output.MOTION: spin}),
    Composition("dance_gangnam", {Output.MOTION: gangnam_bounce, Output.LIGHT: gangnam_lights}),
    UPTOWN_FUNK,
    STAYIN_ALIVE,
    Composition("excited", {Output.MOTION: excited}),
    Composition("curious", {Output.MOTION: curious}),
    Composition("shy", {Output.MOTION: shy, Output.LIGHT: shy_glow}),
)}

LIGHT_EFFECTS = {item.name: item for item in (
    Composition("blink", {Output.LIGHT: blink}),
    Composition("pulse", {Output.LIGHT: pulse}),
)}
