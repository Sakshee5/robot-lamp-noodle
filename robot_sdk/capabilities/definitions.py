"""Physical outputs, executable capability signatures, and timed compositions."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum


class Output(str, Enum):
    MOTION = "motion"
    LIGHT = "light_effect"


Beat = tuple[float, dict[str, float | str]]
Score = Callable[[dict[str, float | str]], list[Beat]]


@dataclass(frozen=True)
class Composition:
    name: str
    tracks: Mapping[Output, Score]
    # A light cue can wait for a speed-limited motion beat to finish.
    light_after_motion_beats: int = 0
    description: str = ""
    # (first motion beat, phase name) in playback order.
    motion_phases: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class Capability:
    name: str
    description: str
    parameters: dict
    outputs: tuple[Output, ...]
    # Execute under the lamp lock and return the absolute finish time.
    execute: Callable[[dict, float], float]

    def active(self, state):
        return any(state[output.value] is not None for output in self.outputs)

    def freeze(self, lamp):
        lamp.freeze(motion=Output.MOTION in self.outputs, light=Output.LIGHT in self.outputs)
