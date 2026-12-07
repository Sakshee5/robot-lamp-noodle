"""Expose the background object detector and its selected track to the runtime."""

from math import hypot
from time import monotonic

from contracts.action_schema import fields
from contracts.resource_names import CAMERA_RGB, LAMP_MOTION
from hardware_sdk import DeviceCapability
from hardware_sdk.camera import Snapshot
from perception.object_tracks import FRESH_S, LOST_S
from runtime.bindings import Binding
from runtime.resources import Access
from .media import bind_device_capability


SELECT = fields({"object": {"type": "string", "enum": ["book", "mug"]},
                 "side": {"type": "string", "enum": ["left", "right"]}}, required=("object",))
FOLLOW = {"type": "object", "anyOf": [SELECT, fields({
    "object": SELECT["properties"]["object"], "track_id": {"type": "integer", "minimum": 1}
}, required=("object", "track_id"))]}


class ObjectFollower:
    def __init__(self, tracks, aim, clock):
        self.tracks = tracks
        self.aim = aim
        self.clock = clock
        self.track_id = None
        self.enabled = False
        self.last_point = None

    def steer(self, point, now):
        if self.last_point is None or hypot(point["x"] - self.last_point["x"],
                                            point["y"] - self.last_point["y"]) >= .015:
            self.aim.start(point, now)
            self.last_point = point

    def start(self, arguments, start_at):
        scene = self.tracks.scene
        track = scene.select(arguments)
        self.track_id = track.id
        self.enabled = True
        self.steer(scene.target(track), start_at)

    def hold(self):
        if self.enabled and self.last_point is not None:
            self.aim.cancel()
            self.last_point = None

    def switch(self, enabled):
        if not enabled:
            self.hold()
        self.enabled = enabled

    def cancel(self):
        self.hold()
        self.enabled = False
        self.track_id = None

    def active(self, state):
        scene = self.tracks.scene
        track = next((track for track in scene.tracks if track.id == self.track_id), None)
        if track is None or monotonic() - track.seen > LOST_S:
            self.cancel()
            return False
        if self.enabled:
            if track.seen == scene.timestamp and monotonic() - track.seen <= FRESH_S:
                self.steer(scene.target(track), self.clock())
            else:
                self.hold()
        return True


def object_bindings(detector, aim, clock):
    def locate(**arguments):
        scene = detector.tracks.scene
        track = scene.select(arguments)
        return Snapshot({"track_id": track.id, **scene.target(track)})

    camera = {CAMERA_RGB: Access.READ}
    locate_capability = DeviceCapability("locate_object", CAMERA_RGB,
                                         "Locate a visible book or mug. Optionally choose left or right.",
                                         SELECT, locate, shared_read=True)
    bindings = {
        "detect_objects": Binding("Watch the desk for books and mugs.", fields({}), camera,
                                  lambda arguments, start_at: detector.start(), lambda state: detector.active(),
                                  detector.close),
        "locate_object": bind_device_capability(locate_capability),
    }
    if aim is not None:
        follower = ObjectFollower(detector.tracks, aim, clock)
        bindings["follow_object"] = Binding("Aim at a book or mug and keep following the selected instance. "
                                            "Optionally select a side or a track_id from locate_object.", FOLLOW,
                                            {**camera, LAMP_MOTION: Access.WRITE}, follower.start, follower.active,
                                            follower.cancel, lend={LAMP_MOTION: follower.switch},
                                            result=lambda: {"reason": "target_lost"})
    return bindings
