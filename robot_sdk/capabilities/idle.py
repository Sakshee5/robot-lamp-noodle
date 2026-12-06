"""Resting movements scored relative to the pose the foreground action left."""

from random import choice, uniform

from ..lamp_model import offset_pose
from ..timeline import Timeline
from .definitions import Composition, Output


# Each beat gives travel time in seconds and joint offsets in degrees.
# Unspecified joints hold their preceding target. An empty beat lets the gaze linger.
PATTERNS = {
    "look_around": (
        (0.45, {"neck.yaw": 28, "head.pitch": -7}),
        (0.72, {"base.yaw": 31, "neck.yaw": 9, "shoulder.pitch": -6}),
        (0.60, {}),
        (0.80, {"neck.yaw": -24, "head.pitch": 6}),
        (0.90, {"base.yaw": -16, "neck.yaw": -10, "shoulder.pitch": 3}),
        (0.32, {}),
    ),
    "sway": (
        (0.95, {"base.yaw": 18, "shoulder.pitch": 11, "elbow.pitch": -9, "neck.yaw": -6}),
        (1.55, {"base.yaw": -22, "shoulder.pitch": -9, "elbow.pitch": 12, "neck.yaw": 7}),
        (1.15, {"base.yaw": 9, "shoulder.pitch": 5, "elbow.pitch": -5, "neck.yaw": -3}),
    ),
    "fidget": (
        (0.52, {"base.yaw": 9, "shoulder.pitch": 8, "head.pitch": 10}),
        (0.24, {"neck.yaw": 10, "head.pitch": 4}),
        (0.31, {"neck.yaw": -8, "head.pitch": 12}),
        (0.23, {"neck.yaw": 5, "head.pitch": 6}),
        (0.18, {"neck.yaw": -3, "head.pitch": 9}),
        (0.32, {}),
    ),
    "stretch": (
        (0.65, {"shoulder.pitch": 8, "elbow.pitch": -13, "head.pitch": 8}),
        (1.20, {"shoulder.pitch": -17, "elbow.pitch": 23, "head.pitch": -16}),
        (0.58, {"base.yaw": -12, "neck.yaw": -14}),
        (0.48, {}),
    ),
}


def idle_gesture():
    # Each lamp plays every pattern once per round, including an occasional fidget.
    remaining = []
    previous = None

    def score(start):
        nonlocal previous
        if not remaining:
            remaining.extend(PATTERNS)
        pattern = choice([name for name in remaining if name != previous])
        remaining.remove(pattern)
        previous = pattern

        direction = choice((-1, 1))
        amplitude = uniform(0.85, 1.15)
        tempo = uniform(0.85, 1.15)
        beats = []
        target = start
        for seconds, offsets in PATTERNS[pattern]:
            if offsets:
                delta = {joint: angle * amplitude * (direction if joint.endswith(".yaw") else 1)
                         for joint, angle in offsets.items()}
                target = offset_pose(start, delta)
            beats.append((seconds * tempo, target))
        beats.extend([(uniform(0.65, 1.0), start), (uniform(0.15, 0.65), start)])
        return beats

    return Composition("idle_shift", {Output.MOTION: score},
                       description="Make a small spontaneous glance, sway, fidget or stretch and settle back.")


def idle_window(start, now, seconds, speeds, score):
    """Fit whole shifts and a final settling movement inside one activity window."""
    remaining = seconds
    beats = []
    while remaining >= 0.5:
        shift = Timeline(start, 0, score(start), speeds)
        if shift.end > remaining:
            # A shorter last glance can still ease to a stop at the starting pose.
            first = shift.segments[0]
            half = remaining / 2
            scale = min(1, half / first.end)
            glance = {joint: angle + (first.target[joint] - angle) * scale for joint, angle in start.items()}
            beats.extend([(half, glance), (half, start)])
            remaining = 0
            break
        beats.extend((s.end - s.start, s.target) for s in shift.segments)
        remaining -= shift.end
    if remaining > 0:
        beats.append((remaining, start))
    return Timeline(start, now, beats, speeds)
