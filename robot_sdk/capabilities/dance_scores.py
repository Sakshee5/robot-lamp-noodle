"""Beat-locked poses and LED accents for the local dance excerpts."""

from dataclasses import dataclass

from ..lamp_model import offset_pose
from .definitions import Composition, Output


@dataclass(frozen=True)
class Cue:
    at: float  # Arrival time in the recording.
    base: float = 0
    shoulder: float = 0
    elbow: float = 0
    neck: float = 0
    head: float = 0
    hold: float = 0  # Seconds to lock this pose before moving again.

    def pose(self, start):
        return offset_pose(start, {"base.yaw": self.base, "shoulder.pitch": self.shoulder,
                                   "elbow.pitch": self.elbow, "neck.yaw": self.neck,
                                   "head.pitch": self.head})


def _dance(name, description, cues, accents, dim):
    def motion(start):
        steps = []
        previous = 0
        for cue in cues:
            pose = cue.pose(start)
            steps.append((cue.at - previous, pose))
            if cue.hold:
                steps.append((cue.hold, pose))
            previous = cue.at + cue.hold
        return steps

    def light(start):
        steps = []
        previous = 0
        for hit, color in accents:
            # Cut to the new gel just before the hit, peak on the drum, then decay.
            steps.extend([(hit - 0.03 - previous, {"brightness": dim}),
                          (0, {"color": color}), (0.03, {"brightness": 1}),
                          (0.08, {"brightness": 1}), (0.15, {"brightness": dim})])
            previous = hit + 0.23
        steps.append((cues[-1].at - previous, start))
        return steps

    return Composition(name, {Output.MOTION: motion, Output.LIGHT: light}, description=description)


PINK = "#ff2381"
GOLD = "#ffae12"
ICE = "#a9faff"
VIOLET = "#a65bff"
MINT = "#1effb4"

UPTOWN_FUNK = _dance("dance_uptown_funk", "Dance to Uptown Funk with sharp turns and pink, gold and blue light.", (
    #    sec   base shoulder elbow neck head
    # Cock left and hang there through the vocal.
    Cue(0.34,  -16,   8, -10, -14,  10, hold=0.13),
    Cue(1.00,  -42,  -8,   8, -38, -12, hold=0.43),
    Cue(1.73,  -42,   1,  -4, -52,   2, hold=0.15),
    # Ratchet around in the same direction. The arm pistons on every horn stab.
    Cue(2.12,  -32,   9, -14, -42,  14, hold=0.12),
    Cue(2.64,  -11,  -3,   2, -20,  -7, hold=0.08),
    Cue(3.16,   12,   8, -13,   4,  12, hold=0.09),
    Cue(3.69,   35,  -5,   4,  29,  -9, hold=0.09),
    Cue(4.21,   58,   7, -12,  52,  10, hold=0.11),
    Cue(4.73,   76,  -5,   4,  67, -10, hold=0.07),
    # Rewind in three punches.
    Cue(5.25,   52,   8, -13,  42,  11, hold=0.06),
    Cue(5.78,   27,  -6,   4,  15, -12, hold=0.04),
    Cue(6.30),
), ((0.04, GOLD), (0.34, PINK), (1.73, PINK), (2.12, ICE), (2.64, GOLD),
    (3.16, PINK), (3.69, GOLD), (4.21, PINK), (4.73, ICE), (5.25, GOLD),
    (5.78, PINK)), dim=0.16)


STAYIN_ALIVE = _dance("dance_stayin_alive", "Dance to Stayin' Alive with disco turns, pointing poses and colored light.", (
    # Coil both yaw axes, then drive them together while the shade climbs.
    Cue(0.22,   -8,   5,  -6,  -9,   7),
    Cue(0.80,  -34,  -9,  10, -37, -17),
    Cue(1.38,  -60,   8, -12, -64,  12, hold=0.12),
    Cue(1.95,  -36,  -5,   5, -40, -10),
    Cue(2.53,   -5,  12, -15,  -8,  15),
    Cue(3.69,   58, -17,  18,  55, -24),
    Cue(4.28,   86,   3,  20,  72, -26, hold=0.10),
    # Cut down across the floor, lock, then throw one last high point.
    Cue(4.86,   61, -10,   2,  48,  -2),
    Cue(5.44,   31,   5, -20,  17,  24, hold=0.11),
    Cue(6.02,    7,  -9,   0,  -7,   0),
    Cue(6.59,  -20,   8,  18, -24, -25, hold=0.10),
    Cue(7.17),
), ((0.22, MINT), (0.80, VIOLET), (1.38, ICE), (1.95, MINT), (2.53, VIOLET),
    (3.12, MINT), (3.69, VIOLET), (4.28, ICE), (4.86, MINT), (5.44, VIOLET),
    (6.02, MINT), (6.59, ICE)), dim=0.32)
