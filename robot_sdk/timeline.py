"""Sample a finite sequence using a monotonic clock, including after reconnects."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    source: dict
    target: dict


class Timeline:
    def __init__(self, initial, now, beats=(), speeds=None, *, phases=()):
        self.segments = []
        self.end = now
        self.final = dict(initial)
        for duration, updates in beats:
            target = {**self.final, **updates}
            if speeds:
                # Smoothstep peaks at 1.5 times the average speed.
                for joint, value in updates.items():
                    duration = max(duration, 1.5 * abs(value - self.final[joint]) / speeds[joint])
            end = self.end + duration
            self.segments.append(Segment(self.end, end, self.final, target))
            self.end, self.final = end, target
        self.phases = tuple((self.segments[beat].start, name) for beat, name in phases)

    def sample(self, now):
        for segment in self.segments:
            if now < segment.end:
                t = max(0, (now - segment.start) / (segment.end - segment.start))
                blend = t * t * (3 - 2 * t)
                # Numeric channels ease toward the target. A color switches at the cue.
                return {key: value if isinstance(value, str) else value + (segment.target[key] - value) * blend
                        for key, value in segment.source.items()}
        return dict(self.final)
