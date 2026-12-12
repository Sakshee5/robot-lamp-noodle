from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from math import radians, tan
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch
from xml.etree import ElementTree

import cv2
import numpy as np

from adapters.media import HardwareAdapter
from adapters.webcam_aim import FixedWebcam
from api.camera_preview import CameraPreview
from hardware_sdk import MediaDevices
from perception.face_detection import FaceClassifier, FaceDetector
from robot_profiles.lamp import WEBCAM, lamp_profile, lamp_viewer_model
from robot_sdk import Lamp
from robot_sdk.lamp_model import LAMP_URDF
from runtime import Runtime


def link_transform(link, pose):
    """Compose the URDF chain independently of the inverse aiming calculation."""
    model = ElementTree.parse(LAMP_URDF)
    parents = {joint.find("child").get("link"): joint for joint in model.findall("joint")}
    transform = np.eye(4)
    while link in parents:
        joint = parents[link]
        origin = joint.find("origin")
        translation = np.fromstring(origin.get("xyz"), sep=" ")
        roll, pitch, yaw = np.fromstring(origin.get("rpy"), sep=" ")
        rotation = np.eye(3)
        for axis, angle in zip(np.eye(3), (roll, pitch, yaw)):
            rotation = cv2.Rodrigues(axis * angle)[0] @ rotation
        if joint.get("type") == "revolute":
            name = joint.get("name").removesuffix("_joint").replace("_", ".")
            axis = np.fromstring(joint.find("axis").get("xyz"), sep=" ")
            rotation = rotation @ cv2.Rodrigues(axis * radians(pose[name]))[0]
        step = np.eye(4)
        step[:3, :3], step[:3, 3] = rotation, translation
        transform = step @ transform
        link = joint.find("parent").get("link")
    return transform


class AimTest(TestCase):
    def setUp(self):
        self.now = 0
        self.lamp = Lamp(lambda: self.now)
        self.runtime = Runtime(lamp_profile(self.lamp, hardware=None))
        self.addCleanup(self.runtime.close)

    def aim(self, **target):
        return self.runtime.run_behavior("aim_light_at", target)

    def test_beam_intersects_selected_pixels_at_different_frame_aspects(self):
        camera = np.array(WEBCAM.position)
        width = 2 * WEBCAM.distance * tan(radians(WEBCAM.horizontal_fov_deg / 2))
        for aspect in (.25, 1, 4/3, 16/9, 4):
            for x, y in ((0, 0), (0, 1), (1, 0), (1, 1), (.1, .8), (.5, .5)):
                with self.subTest(x=x, y=y, aspect=aspect):
                    self.assertEqual(self.aim(x=x, y=y, aspect=aspect)["status"], "RUNNING")
                    self.now += 10
                    state = self.runtime.state()
                    self.assertFalse(state["aim_target"]["limited"])
                    emitter = link_transform("light_emitter_link", state["joints_deg"])
                    origin, ray = emitter[:3, 3], emitter[:3, 0]
                    travel = (camera[0] - WEBCAM.distance - origin[0]) / ray[0]
                    self.assertGreater(travel, 0)
                    hit = origin + travel * ray - camera
                    self.assertAlmostEqual(.5 + hit[1] / width, x)
                    self.assertAlmostEqual(.5 - hit[2] * aspect / width, y)

    def test_metric_sdk_aims_at_different_depths_without_a_camera(self):
        for point in ({"x": -.45, "y": .15, "z": .45}, {"x": -1.2, "y": .3, "z": .9}):
            duration = self.lamp.execute("aim_light_at", point)["duration_s"]
            self.now += duration
            state = self.lamp.state()
            self.assertEqual(state["aim_target"], {**point, "limited": False})
            emitter = link_transform("light_emitter_link", state["joints_deg"])
            delta = np.array([point[k] for k in ("x", "y", "z")]) - emitter[:3, 3]
            np.testing.assert_allclose(delta / np.linalg.norm(delta), emitter[:3, 0], atol=1e-9)
        with self.assertRaises(ValueError):
            self.lamp.execute("aim_light_at", {"x": .5, "y": .5, "aspect": 1})
        with self.assertRaises(ValueError):
            self.aim(**point)

    def test_target_between_head_pivot_and_emitter_is_limited(self):
        point = {"x": -.15, "y": 0, "z": .725}
        self.now += self.lamp.execute("aim_light_at", point)["duration_s"]
        state = self.lamp.state()
        self.assertTrue(state["aim_target"]["limited"])
        emitter = link_transform("light_emitter_link", state["joints_deg"])
        delta = np.array([point[k] for k in ("x", "y", "z")]) - emitter[:3, 3]
        np.testing.assert_allclose(delta / np.linalg.norm(delta), -emitter[:3, 0], atol=1e-9)

    def test_custom_profile_geometry_is_shared_by_aim_greeting_and_viewer(self):
        camera = FixedWebcam(position=(.1, -.1, .8), distance=.8, horizontal_fov_deg=90)
        lamp = Lamp(lambda: self.now)
        selected = {"x": .75, "y": .25, "aspect": 2}
        with patch.object(FaceDetector, "latest_target", return_value=selected):
            runtime = Runtime(lamp_profile(lamp, hardware=HardwareAdapter((), latest_frame=Mock()), webcam=camera))
        self.addCleanup(runtime.close)
        self.assertEqual(lamp_viewer_model(camera).manifest()["webcam"], asdict(camera))
        point = {"x": -.7, "y": .3, "z": 1.0}
        run = runtime.run_behavior("aim_light_at", selected)
        self.assertEqual(run["status"], "RUNNING")
        for axis, expected in point.items():
            self.assertAlmostEqual(lamp.state()["aim_target"][axis], expected)
        self.assertEqual(runtime.state()["aim_target"], {**selected, "limited": False})
        self.now += run["duration_s"]
        pose = runtime.state()["joints_deg"]
        with self.assertRaises(ValueError):
            runtime.run_behavior("greet_person", {"target": selected})
        self.assertEqual(runtime.run_behavior("greet_person")["status"], "RUNNING")
        self.now = lamp.motion.segments[0].end + .5
        self.assertEqual(runtime.state()["joints_deg"], pose)
        self.assertEqual(runtime.state()["led"]["brightness"], 0)
        self.assertIsNone(runtime.state()["aim_target"])

    def test_invalid_fixed_camera_geometry_is_rejected(self):
        for options in ({"distance": 0}, {"horizontal_fov_deg": 180}, {"position": (0, 1, float("nan"))}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                replace(WEBCAM, **options)

    def test_posture_shares_pan_and_pitch_and_changes_continuously(self):
        def pose_at(x, y):
            self.aim(x=x, y=y, aspect=4/3)
            self.now += 10
            return self.runtime.state()["joints_deg"]

        left, right = pose_at(.1, .5), pose_at(.9, .5)
        for joint in ("base.yaw", "neck.yaw"):
            self.assertGreater(left[joint], 5)
            self.assertAlmostEqual(left[joint], -right[joint])
        high, low = pose_at(.5, .1), pose_at(.5, .9)
        for joint in ("shoulder.pitch", "elbow.pitch"):
            self.assertGreater(high[joint] - low[joint], 5)
        nearby = pose_at(.501, .901)
        for joint in low:
            self.assertLess(abs(nearby[joint] - low[joint]), .2)

    def test_aim_releases_on_arrival_and_idle_can_resume(self):
        self.runtime.launch()
        aim = self.aim(x=.8, y=.2, aspect=1.5)
        self.now = aim["duration_s"] - .001
        self.assertEqual(self.runtime.resources()["lamp.motion"], {aim["run_id"]: "write"})
        self.assertEqual(self.runtime.run_behavior("set_light", {"brightness": 0})["status"], "SUCCESS")
        self.now = aim["duration_s"]
        self.assertEqual(self.runtime.get(aim["run_id"])["status"], "SUCCESS")
        self.assertEqual(self.runtime.resources()["lamp.motion"], {})
        pose = self.runtime.state()["joints_deg"]
        repeat = self.aim(x=.8, y=.2, aspect=1.5)
        self.assertEqual((repeat["status"], repeat["duration_s"]), ("SUCCESS", 0))
        self.assertEqual(self.runtime.state()["joints_deg"], pose)
        self.now += 60.001
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        self.assertIsNone(self.runtime.state()["aim_target"])

    def test_click_replaces_dance_and_holds_new_target(self):
        dance = self.runtime.run_behavior("dance_gangnam")
        self.now = dance["duration_s"] / 2
        click = self.aim(x=.8, y=.2, aspect=1.5)
        self.assertEqual(click["status"], "RUNNING")
        self.assertEqual(self.runtime.get(dance["run_id"])["status"], "CANCELED")
        self.now += click["duration_s"]
        self.assertEqual(self.runtime.get(click["run_id"])["status"], "SUCCESS")
        self.assertEqual(self.runtime.state()["aim_target"]["x"], .8)
        self.assertFalse(any(self.runtime.resources().values()))

    def test_pose_nudges_after_droop_use_current_joints_and_release_motion(self):
        for direction, yaw, pitch in (("left", 5, 0), ("right", -5, 0), ("up", 0, -5), ("down", 0, 5),
                                      ("up-left", 5, -5), ("up-right", -5, -5),
                                      ("down-left", 5, 5), ("down-right", -5, 5)):
            with self.subTest(direction=direction):
                self.now += self.aim(x=.8, y=.2, aspect=1.5)["duration_s"]
                droop = self.runtime.run_behavior("droop")
                self.now += droop["duration_s"]
                before = self.runtime.state()["joints_deg"]
                run = self.aim(direction=direction)
                self.assertEqual(run["status"], "RUNNING")
                self.now += run["duration_s"]
                state = self.runtime.state()
                self.assertEqual(state["joints_deg"], {**before, "neck.yaw": before["neck.yaw"] + yaw,
                                                       "head.pitch": before["head.pitch"] + pitch})
                self.assertIsNone(state["aim_target"])
                self.assertEqual(self.runtime.get(run["run_id"])["status"], "SUCCESS")
                self.assertEqual(self.runtime.resources()["lamp.motion"], {})

    def test_nudges_without_a_selection_accumulate_until_joint_stop(self):
        before = self.runtime.state()["joints_deg"]
        for step in (1, 2):
            self.now += self.aim(direction="right")["duration_s"]
            self.assertEqual(self.runtime.state()["joints_deg"]["neck.yaw"], before["neck.yaw"] - 5 * step)
        maximum = self.lamp.joints["head.pitch"].maximum
        self.now += self.runtime.run_behavior("move_joints", {"joints": {"head.pitch": maximum - 2}})["duration_s"]
        self.now += self.aim(direction="down-right")["duration_s"]
        self.assertEqual(self.runtime.state()["joints_deg"]["head.pitch"], maximum)
        blocked = self.aim(direction="down")
        self.assertEqual((blocked["status"], blocked["duration_s"]), ("SUCCESS", 0))

    def test_diagonal_from_selected_target_clamps_each_image_axis(self):
        self.now += self.aim(x=.98, y=.45, aspect=1.5)["duration_s"]
        self.now += self.aim(direction="up-right")["duration_s"]
        self.assertEqual(self.runtime.state()["aim_target"], {"x": 1, "y": .4, "aspect": 1.5, "limited": False})

    def test_concurrent_nudges_accumulate_and_only_latest_run_owns_motion(self):
        original = self.aim(x=0, y=1, aspect=.25)
        self.now = original["duration_s"]
        with ThreadPoolExecutor() as pool:
            pending = [pool.submit(self.aim, direction="right") for _ in range(4)]
            runs = [future.result() for future in pending]
        self.assertTrue(all(run["status"] == "RUNNING" for run in runs))
        statuses = [self.runtime.get(run["run_id"])["status"] for run in runs]
        self.assertCountEqual(statuses, ["CANCELED"] * 3 + ["RUNNING"])
        winner = runs[statuses.index("RUNNING")]
        self.assertEqual(self.runtime.resources()["lamp.motion"], {winner["run_id"]: "write"})
        self.assertAlmostEqual(self.runtime.state()["aim_target"]["x"], .2)
        self.runtime.cancel(winner["run_id"])
        self.assertIsNone(self.runtime.state()["aim_target"])
        self.assertFalse(any(self.runtime.resources().values()))


class WebcamTargetTest(TestCase):
    def setUp(self):
        self.devices = MediaDevices(microphone=None, speaker=None)
        self.frame = np.zeros((48, 64, 3), np.uint8)
        with patch.object(self.devices._camera, "open"):
            self.runtime = Runtime(lamp_profile(hardware=self.devices))
        self.addCleanup(self.runtime.close)

    def test_face_coordinates_ambiguity_and_stale_frame(self):
        def locate(boxes):
            self.devices._camera.latest = (monotonic(), self.frame)
            with patch.object(FaceClassifier, "_boxes", return_value=boxes):
                return self.runtime.run_behavior("locate_face")
        run = locate([(32, 12, 16, 12)])
        self.assertEqual(run["result"], {"x": .625, "y": .375, "aspect": 4/3})
        for boxes in ([], [(0, 0, 4, 4)] * 2):
            with self.assertNoLogs("runtime.controller", level="ERROR"):
                run = locate(boxes)
            self.assertEqual(run["status"], "FAILED")
            self.assertEqual(run["error"], {"code": "BEHAVIOR_FAILED",
                                            "message": f"Expected one frontal face, detected {len(boxes)}"})
            self.assertNotIn("result", run)
            self.assertFalse(self.runtime.resources()["camera.rgb"])
        self.devices._camera.latest = (monotonic() - 1, self.frame)
        self.assertEqual(self.runtime.run_behavior("locate_face")["error"]["code"], "PRECONDITION_FAILED")

    def test_face_alert_turns_to_off_center_face_then_blinks_and_releases(self):
        self.runtime.close()
        now = 0
        lamp = Lamp(lambda: now)
        # Keep the detector and encounter logic real; supply a known face box and RGB frames.
        def read():
            return monotonic(), self.frame

        with patch.object(self.devices._camera, "open"), patch.object(self.devices, "latest_camera_frame", read), \
                patch.object(FaceClassifier, "_boxes", return_value=[(40, 4, 16, 16)]), \
                patch.object(FaceDetector, "sample_interval_s", .01):
            self.runtime = Runtime(lamp_profile(lamp, hardware=self.devices))
            self.addCleanup(self.runtime.close)
            self.runtime.run_behavior("detect_person")
            deadline = monotonic() + 3
            while self.runtime.state()["motion"] != "greet_person" and monotonic() < deadline:
                sleep(.01)
            self.assertEqual(self.runtime.state()["motion"], "greet_person")
            greeting_id, = self.runtime.resources()["lamp.motion"]
            run = self.runtime.get(greeting_id)
            self.assertEqual(run["claims"], {"lamp.motion": "write", "lamp.led": "write"})
            now = lamp.motion.segments[0].end + .5
            facing = self.runtime.state()
            reference = Lamp(lambda: now)
            reference.execute("aim_light_at", WEBCAM.point_on_plane({"x": .75, "y": .25, "aspect": 4/3}))
            self.assertEqual(facing["joints_deg"], reference.motion.final)
            self.assertEqual(facing["led"]["brightness"], 0)
            now = run["duration_s"]
            self.assertEqual(self.runtime.get(greeting_id)["status"], "SUCCESS")
            self.assertTrue(self.runtime.state()["is_neutral"])
            self.assertEqual(self.runtime.resources()["lamp.motion"], {})
            self.runtime.close()

    def test_preview_shares_one_read_claim_and_releases_after_last_viewer(self):
        def read():
            return monotonic(), self.frame
        self.devices._camera.latest = read()
        preview = CameraPreview(self.runtime, read)
        with preview.subscribe() as owner:
            with preview.subscribe() as other:
                self.assertEqual(other, owner)
                frame = cv2.imdecode(np.frombuffer(preview.jpeg(owner), np.uint8), cv2.IMREAD_COLOR)
                self.assertEqual(frame.shape, self.frame.shape)
            self.assertEqual(self.runtime.resources()["camera.rgb"], {owner: "read"})
        self.assertFalse(self.runtime.resources()["camera.rgb"])
