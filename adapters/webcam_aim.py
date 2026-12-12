"""Translate normalized webcam selections to the lamp's metric SDK interface."""

from dataclasses import dataclass, replace
from math import isfinite, radians, tan

from contracts.action_schema import fields, number
from contracts.preconditions import CheckResult


IMAGE_POINT = fields({
    "x": {**number(0, 1), "examples": [0.5], "title": "Horizontal position (X)",
          "description": "0 is the left edge, 0.5 is the center, and 1 is the right edge."},
    "y": {**number(0, 1), "examples": [0.5], "title": "Vertical position (Y)",
          "description": "0 is the top edge, 0.5 is the center, and 1 is the bottom edge."},
    "aspect": {**number(0.25, 4), "examples": [1.333], "title": "Frame aspect ratio",
               "description": "Width divided by height. Use 1.333 for a 4∶3 frame or 1.778 for 16∶9."},
}, required=("x", "y", "aspect"))
NUDGES = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1),
          "up-left": (-1, -1), "up-right": (1, -1), "down-left": (-1, 1), "down-right": (1, 1)}
IMAGE_STEP = 0.05
POSE_STEP_DEG = 5
AIM_PARAMETERS = {"type": "object", "anyOf": [
    {**IMAGE_POINT, "title": "Point in the webcam image",
     "description": "Use coordinates from an observation or coordinates the person supplied."},
    {**fields({"direction": {"type": "string", "enum": list(NUDGES), "examples": ["right"]}},
              required=("direction",)), "title": "Nudge in a direction"},
]}


@dataclass(frozen=True)
class FixedWebcam:
    """Pinhole camera in base_link. Forward is -X, image right is +Y and up is +Z."""
    position: tuple[float, float, float]
    distance: float
    horizontal_fov_deg: float

    def __post_init__(self):
        if len(self.position) != 3 or not all(isfinite(v) for v in self.position):
            raise ValueError("Webcam position must contain three finite coordinates in meters")
        if not isfinite(self.distance) or self.distance <= 0:
            raise ValueError("Working plane distance must be positive and finite")
        if not 0 < self.horizontal_fov_deg < 180:
            raise ValueError("Horizontal field of view must be between 0 and 180 degrees")

    def point_on_plane(self, image):
        x, y, z = self.position
        half_width = self.distance * tan(radians(self.horizontal_fov_deg / 2))
        return {"x": x - self.distance, "y": y + (2 * image["x"] - 1) * half_width,
                "z": z + (1 - 2 * image["y"]) * half_width / image["aspect"]}


class WebcamAiming:
    def __init__(self, lamp, camera):
        self.lamp = lamp
        self.camera = camera
        self.selection = None

    def state(self):
        state = self.lamp.state()
        if "aim_target" not in state:
            return state
        metric = state["aim_target"]
        # A cancel, idle gesture or direct SDK movement can invalidate the selection.
        image = None
        if metric is not None and self.selection is not None:
            selected, point = self.selection
            if all(metric[axis] == value for axis, value in point.items()):
                image = {**selected, "limited": metric["limited"]}
        return {**state, "aim_target": image}

    def bind_aim(self, binding):
        def prepare(arguments):
            image = arguments.copy()
            if "direction" in arguments:
                dx, dy = NUDGES[arguments["direction"]]
                previous = self.state()["aim_target"]
                if previous is None:
                    return image
                image = {"x": min(1, max(0, previous["x"] + dx * IMAGE_STEP)),
                         "y": min(1, max(0, previous["y"] + dy * IMAGE_STEP)), "aspect": previous["aspect"]}
            return image

        def start(image, start_at):
            if "direction" in image:
                dx, dy = NUDGES[image["direction"]]
                return binding.start({"right_deg": dx * POSE_STEP_DEG, "down_deg": dy * POSE_STEP_DEG}, start_at)
            point = self.camera.point_on_plane(image)
            duration = binding.start(point, start_at)
            self.selection = (image, point)
            return duration

        return replace(binding, start=start, prepare=prepare, parameters=AIM_PARAMETERS,
                       description="Aim at a point in the webcam image, or nudge the shade in a direction.")

    def bind_greeting(self, binding, latest_face):
        def check_face(max_age_s):
            if latest_face is None:
                return CheckResult(False, {}, reason="Greeting requires a configured face detector.")
            face = latest_face(max_age_s)
            if face is None:
                return CheckResult(False, {}, reason="Greeting requires one freshly detected frontal face.")
            return CheckResult(True, {}, arguments={"target": self.camera.point_on_plane(face)})

        return replace(binding, parameters=fields({}), checks={"max_face_age_s": check_face},
                       check_before_admission=True,
                       description="Turn toward the single freshly detected face, blink, then return to rest.")
