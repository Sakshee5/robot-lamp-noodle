"""Associate nearby detections conservatively. Publish immutable scenes to readers."""

from dataclasses import dataclass
from itertools import count
from math import hypot, inf
from time import monotonic

from contracts.errors import BehaviorFailure

FRESH_S = .5
LOST_S = 1.0


@dataclass(frozen=True)
class Box:
    label: str
    x: float
    y: float
    width: float
    height: float

    def overlap(self, other):
        if self.label != other.label or hypot(self.x - other.x, self.y - other.y) > .15:
            return 0.
        dx = min(self.x + self.width / 2, other.x + other.width / 2) - max(
            self.x - self.width / 2, other.x - other.width / 2)
        dy = min(self.y + self.height / 2, other.y + other.height / 2) - max(
            self.y - self.height / 2, other.y - other.height / 2)
        intersection = max(0., dx) * max(0., dy)
        if intersection == 0:
            return 0.
        return intersection / (self.width * self.height + other.width * other.height - intersection)


def clear_match(scores):
    """Accept the strongest overlap only when it clearly exceeds the runner-up."""
    ranked = sorted(scores, reverse=True)
    if ranked and (len(ranked) == 1 or ranked[0][0] > 1.5 * ranked[1][0]):
        return ranked[0][1]
    return None


@dataclass(frozen=True)
class Track:
    id: int
    box: Box
    seen: float


@dataclass(frozen=True)
class Scene:
    timestamp: float = -inf
    aspect: float = 1
    tracks: tuple[Track, ...] = ()

    def target(self, track):
        return {"x": track.box.x, "y": track.box.y, "aspect": self.aspect}

    def select(self, arguments) -> Track | BehaviorFailure:
        label = arguments["object"]
        side = arguments.get("side")
        track_id = arguments.get("track_id")
        if monotonic() - self.timestamp > FRESH_S:
            return BehaviorFailure("No fresh object detections. Check that detect_objects is running.")
        matches = [track for track in self.tracks if track.seen == self.timestamp and track.box.label == label
                   and (track_id is None or track.id == track_id)]
        if not matches:
            return BehaviorFailure(f"No matching {label} in view.")
        if len(matches) == 1:
            return matches[0]
        if side:
            ordered = sorted(matches, key=lambda track: track.box.x, reverse=side == "right")
            if abs(ordered[0].box.x - ordered[1].box.x) > .02:
                return ordered[0]
        return BehaviorFailure(f"Several objects match '{label}'. Specify the left or right one.")


class ObjectTracks:
    def __init__(self):
        self.ids = count(1)
        self.clear()

    def clear(self):
        self.scene = Scene()

    def update(self, timestamp, aspect, boxes):
        previous = [track for track in self.scene.tracks
                    if timestamp - track.seen <= LOST_S and aspect == self.scene.aspect]
        by_track = {track.id: [] for track in previous}
        by_box = [[] for _ in boxes]
        for index, box in enumerate(boxes):
            for track in previous:
                score = box.overlap(track.box)
                if score >= .12:
                    by_track[track.id].append((score, index))
                    by_box[index].append((score, track.id))

        # Keep unmatched tracks through a brief occlusion. Competing matches
        # must agree in both directions or the old identity is retired.
        tracks = [track for track in previous if not by_track[track.id]]
        for index, box in enumerate(boxes):
            identity = clear_match(by_box[index])
            if identity is None or clear_match(by_track[identity]) != index:
                identity = next(self.ids)
            tracks.append(Track(identity, box, timestamp))
        self.scene = Scene(timestamp, aspect, tuple(tracks))
