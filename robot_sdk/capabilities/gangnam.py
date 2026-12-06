"""Horse-riding bounce scored against the local hook excerpt."""

from ..lamp_model import offset_pose

# The vocal pickup ends at the first kick in the excerpt.
FIRST_KICK_S = 1.55
BEAT_S = 60 / 132
# Single, single, double to one side, then mirror the footwork.
SIDES = (-1, 1, -1, -1, 1, -1, 1, 1)


def _horse_steps(rise, land, start):
    half = BEAT_S / 2
    steps = [(FIRST_KICK_S - half, rise)]
    for index, side in enumerate(SIDES):
        landing = land(side)
        # Hold the last landing for the offbeat before releasing the pose.
        rebound = rise if index < len(SIDES) - 1 else landing
        steps.extend([(half, landing), (half, rebound)])
    steps.append((half, start))
    return steps


def gangnam_bounce(start):
    # Small relative excursions fit a half-beat even near a mechanical stop.
    def pose(yaw, shoulder, elbow, head):
        offsets = {"base.yaw": yaw, "neck.yaw": -yaw, "shoulder.pitch": shoulder,
                   "elbow.pitch": elbow, "head.pitch": head}
        return offset_pose(start, offsets)

    return _horse_steps(pose(0, -4, 4.75, -5), lambda side: pose(12 * side, 4, -4.75, 5), start)


def gangnam_lights(start):
    return _horse_steps({"brightness": 0.3}, lambda side: {"brightness": 1.0}, start)
