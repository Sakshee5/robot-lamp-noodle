"""Translate normalized webcam selections to the lamp's metric SDK interface."""

from dataclasses import dataclass, replace
from math import isfinite, radians, tan

from contracts.action_schema import fields, number


IMAGE_POINT = fields({"x": number(0, 1), "y": number(0, 1), "aspect": number(0.25, 4)},
                     required=("x", "y", "aspect"))
NUDGES = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1),
          "up-left": (-1, -1), "up-right": (1, -1), "down-left": (-1, 1), "down-right": (1, 1)}
IMAGE_STEP = 0.05
POSE_STEP_DEG = 5
AIM_PARAMETERS = {"type": "object", "anyOf": [
    IMAGE_POINT, fields({"direction": {"type": "string", "enum": list(NUDGES)}}, required=("direction",)),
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
                       description="Aim at webcam coordinates x (left to right), y (top to bottom) "
                                   "and aspect (frame width / height), or nudge the selected target. "
                                   "Without a selection, nudge the shade from its current pose.")

    def bind_greeting(self, binding, latest_face):
        def start(arguments, start_at):
            image = arguments.get("target")
            if image is None and latest_face is not None:
                image = latest_face()
            target = {"target": self.camera.point_on_plane(image)} if image is not None else {}
            return binding.start(target, start_at)

        return replace(binding, start=start, parameters=fields({"target": IMAGE_POINT}),
                       description="Turn, blink, then return to rest. An optional webcam target sets the direction. "
                                   "By default, turn toward the latest detected face if available or face forward.")
