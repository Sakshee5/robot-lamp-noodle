import threading
import time

from contracts.action_schema import number, validate
from .aiming import aiming_pose
from .capabilities.catalog import build_catalog
from .capabilities.compositions import greeting
from .capabilities.definitions import Composition, Output
from .capabilities.idle import idle_gesture, idle_window
from .capabilities.primitives import DEFAULT_JOINT_DURATION_S, build_primitives
from .lamp_model import NEUTRAL_POSE_DEG, face_viewer_pose, load_joints, offset_pose
from .timeline import Timeline


class Lamp:
    """Owns motion and light independently of HTTP, the viewer, or a voice client."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.joints = load_joints()
        self.speeds = {name: joint.speed for name, joint in self.joints.items()}
        primitives = build_primitives(
            self.joints, move_joints=self._move_joints, set_light=self._set_light,
            aim_light_at=self._aim_light_at, stop=self._stop)
        self._idle_shift = idle_gesture()
        self.capabilities = build_catalog(primitives, self._idle_shift, self._play, self._greet_person)
        now = clock()
        self.motion = Timeline(NEUTRAL_POSE_DEG, now)
        self.light = Timeline({"brightness": 0.7, "color": "#ffdc9e"}, now)
        self.motion_name = self.light_name = None
        self.aim_target = None

    def state(self):
        with self.lock:
            now = self.clock()
            joints = self.motion.sample(now)
            motion = self.motion_name if now < self.motion.end else None
            return {"joints_deg": joints,
                    "is_neutral": motion is None and joints == NEUTRAL_POSE_DEG,
                    "led": self.light.sample(now),
                    "aim_target": self.aim_target.copy() if self.aim_target else None,
                    "motion": motion,
                    "light_effect": self.light_name if now < self.light.end else None}

    def _freeze(self, now, motion, light):
        if motion:
            self.aim_target = None
            self.motion = Timeline(self.motion.sample(now), now)
            self.motion_name = None
        if light:
            self.light = Timeline(self.light.sample(now), now)
            self.light_name = None

    def freeze(self, *, motion, light):
        """Hold selected outputs at their current values."""
        with self.lock:
            self._freeze(self.clock(), motion, light)

    def play_idle_window(self, seconds, *, start_at):
        validate(seconds, number(1, 30), "idle movement duration")
        score = self._idle_shift.tracks[Output.MOTION]
        with self.lock:
            self.motion = idle_window(self.motion.sample(start_at), start_at, seconds, self.speeds, score)
            self.aim_target = None
            self.motion_name = "idle_shift"
            return self.motion.end - start_at

    def _stop(self, arguments, now):
        self._freeze(now, motion=True, light=True)
        return now

    def _move_joints(self, arguments, now):
        beats = [(arguments.get("duration_s", DEFAULT_JOINT_DURATION_S), arguments["joints"])]
        self.motion = Timeline(self.motion.sample(now), now, beats, self.speeds)
        self.motion_name = "move_joints"
        return self.motion.end

    def _aim_light_at(self, target, now):
        current = self.motion.sample(now)
        if "right_deg" in target:
            # The mounted shade pans right with negative neck yaw and tilts down with positive pitch.
            offsets = {"neck.yaw": -target["right_deg"], "head.pitch": target["down_deg"]}
            pose = {**current, **offset_pose(current, offsets)}
            point = None
        else:
            pose, limited = aiming_pose(target, self.joints)
            point = {**target, "limited": limited}
        duration = 0 if pose == current else DEFAULT_JOINT_DURATION_S
        end = self._move_joints({"joints": pose, "duration_s": duration}, now)
        self.motion_name = "aim_light_at"
        self.aim_target = point
        return end

    def _greet_person(self, arguments, now):
        if "target" in arguments:
            pose, _ = aiming_pose(arguments["target"], self.joints)
        else:
            pose = face_viewer_pose()
        return self._play(greeting(pose), arguments, now)

    def _set_light(self, arguments, now):
        self.light = Timeline({**self.light.sample(now), **arguments}, now)
        self.light_name = None
        return now

    def _play(self, composition: Composition, arguments: dict, now: float) -> float:
        # Prepare every track before committing any of them to the live body.
        tracks = {}
        # Prepare motion first so light cues can use actual joint arrival times.
        for output in sorted(composition.tracks, key=lambda track: track == Output.LIGHT):
            score = composition.tracks[output]
            if output == Output.MOTION:
                start = self.motion.sample(now)
                beats = score(start)
                for duration, targets in beats:
                    validate({"joints": targets, "duration_s": duration},
                             self.capabilities["move_joints"].parameters)
                tracks[output] = Timeline(start, now, beats, self.speeds, phases=composition.motion_phases)
            elif output == Output.LIGHT:
                start = self.light.sample(now)
                beats = score(start)
                for duration, targets in beats:
                    validate(duration, number(0, 60), "light beat duration")
                    validate(targets, self.capabilities["set_light"].parameters)
                if composition.light_after_motion_beats:
                    arrival = tracks[Output.MOTION].segments[composition.light_after_motion_beats - 1].end
                    beats = [(arrival - now, {}), *beats]
                tracks[output] = Timeline(start, now, beats)
            else:
                raise ValueError(f"Unsupported output: {output}")

        if Output.MOTION in tracks:
            self.motion, self.motion_name = tracks[Output.MOTION], composition.name
        if Output.LIGHT in tracks:
            self.light, self.light_name = tracks[Output.LIGHT], composition.name
        return max(track.end for track in tracks.values())

    def execute(self, action, arguments, *, start_at=None):
        """Anchor playback to the monotonic clock or a runtime step's scheduled start."""
        try:
            capability = self.capabilities[action]
        except KeyError:
            raise ValueError(f"Unknown lamp capability: {action}") from None
        validate(arguments, capability.parameters)
        with self.lock:
            now = self.clock() if start_at is None else start_at
            end = capability.execute(arguments, now)
            if Output.MOTION in capability.outputs and action != "aim_light_at":
                self.aim_target = None
            result = {"action": action, "duration_s": end - now}
            if Output.MOTION in capability.outputs and self.motion.phases:
                result["phases"] = self.motion.phases
            return result
