"""Expose the background object detector and its selected track to the runtime."""

from math import hypot
from time import monotonic

from contracts.action_schema import fields
from contracts.errors import BehaviorFailure
from contracts.resource_names import CAMERA_RGB, LAMP_MOTION
from hardware_sdk import DeviceCapability
from hardware_sdk.camera import Snapshot
from perception.object_detection import TRACKABLE
from perception.object_tracks import FRESH_S, LOST_S
from runtime.bindings import Binding
from runtime.resources import Access
from .media import bind_device_capability


SELECT = fields({"object": {"type": "string", "enum": sorted(TRACKABLE), "examples": ["mug"],
                            "description": "Object category. Mugs and cups share the mug category."},
                 "side": {"type": "string", "enum": ["left", "right"],
                          "description": "Select the leftmost or rightmost matching object."}}, required=("object",))
FOLLOW = {"type": "object", "anyOf": [
    {**SELECT, "title": "By object name"},
    {**fields({"object": SELECT["properties"]["object"],
               "track_id": {"type": "integer", "minimum": 1, "title": "Track ID",
                            "description": "Use this selector only if the object's track ID is already known."}},
              required=("object", "track_id")), "title": "By known track ID"},
]}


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

    def prepare(self, arguments):
        scene = self.tracks.scene
        track = scene.select(arguments)
        if isinstance(track, BehaviorFailure):
            return track
        return {"track_id": track.id, "point": scene.target(track)}

    def start(self, arguments, start_at):
        self.track_id = arguments["track_id"]
        self.enabled = True
        self.steer(arguments["point"], start_at)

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
        if isinstance(track, BehaviorFailure):
            return Snapshot(track)
        return Snapshot({"track_id": track.id, **scene.target(track)})

    camera = {CAMERA_RGB: Access.READ}
    locate_capability = DeviceCapability("locate_object", CAMERA_RGB,
                                         "Return a visible object's current image coordinates and track_id "
                                         "once, without moving the lamp.",
                                         SELECT, locate, shared_read=True)
    bindings = {
        "detect_objects": Binding("Track visible tabletop objects in the background.", fields({}), camera,
                                  lambda arguments, start_at: detector.start(), lambda state: detector.active(),
                                  detector.close),
        "locate_object": bind_device_capability(locate_capability),
    }
    if aim is not None:
        follower = ObjectFollower(detector.tracks, aim, clock)
        bindings["follow_object"] = Binding("Locate the named object in view, aim the light at it, and keep "
                                            "the light on that same object as it moves until it is lost "
                                            "from view or following is stopped.", FOLLOW,
                                            {**camera, LAMP_MOTION: Access.WRITE}, follower.start, follower.active,
                                            follower.cancel, lend={LAMP_MOTION: follower.switch},
                                            prepare=follower.prepare,
                                            matches_active=lambda args: args["track_id"] == follower.track_id,
                                            result=lambda: {"reason": "target_lost"})
    return bindings
