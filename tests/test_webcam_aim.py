from concurrent.futures import ThreadPoolExecutor
from math import cos, radians, sin, tan
from time import monotonic
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from api.camera_preview import CameraPreview
from hardware_sdk import MediaDevices
from perception.face_detection import FaceClassifier
from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from robot_sdk.aiming import WEBCAM
from runtime import Runtime


class AimTest(TestCase):
    def setUp(self):
        self.now = 0
        self.lamp = Lamp(lambda: self.now)
        self.runtime = Runtime(lamp_profile(self.lamp, hardware=None))
        self.addCleanup(self.runtime.close)

    def aim(self, **target):
        return self.runtime.run_behavior("aim_light_at", target)

    def test_beam_intersects_selected_pixels_at_different_frame_aspects(self):
        for x, y, aspect in ((0, 0, 4/3), (1, 1, 16/9), (0.1, 0.8, 1), (0.5, 0.5, 4/3)):
            with self.subTest(x=x, y=y, aspect=aspect):
                run = self.aim(x=x, y=y, aspect=aspect)
                self.assertEqual(run["status"], "RUNNING")
                self.now += 10
                state = self.runtime.state()
                self.assertIsNone(state["motion"])
                pose = state["joints_deg"]
                yaw, pitch = radians(pose["neck.yaw"]), radians(pose["head.pitch"])
                ray = (-cos(yaw)*cos(pitch), -sin(yaw)*cos(pitch), -sin(pitch))
                cx, cy, cz = WEBCAM.offset
                travel = (cx - WEBCAM.distance) / ray[0]
                width = 2 * WEBCAM.distance * tan(radians(WEBCAM.horizontal_fov_deg/2))
                self.assertAlmostEqual((travel*ray[1] - cy)/width + .5, x)
                self.assertAlmostEqual(.5 - (travel*ray[2] - cz)*aspect/width, y)

    def test_hold_retarget_cancel_and_idle_resume(self):
        self.runtime.launch()
        original = self.aim(x=.8, y=.2, aspect=1.5)
        self.now = .1
        midway = self.runtime.state()["joints_deg"]
        corrected = self.aim(direction="left")
        self.assertEqual(original["run_id"], corrected["run_id"])
        self.assertEqual(self.runtime.state()["joints_deg"], midway)
        with self.assertRaises(ValueError):
            self.aim(x=-1, y=0, aspect=1.5)
        self.now = 60
        self.assertAlmostEqual(self.runtime.state()["aim_target"]["x"], .75)
        self.assertEqual(self.runtime.run_behavior("greet_person")["error"]["code"], "RESOURCE_BUSY")
        self.assertEqual(self.runtime.run_behavior("set_light", {"brightness": 0})["status"], "SUCCESS")
        self.runtime.cancel(original["run_id"])
        self.assertIsNone(self.runtime.state()["aim_target"])
        self.now += 6
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")

    def test_limits_and_concurrent_relative_corrections(self):
        run = self.aim(x=0, y=1, aspect=.25)
        self.assertTrue(self.runtime.state()["aim_target"]["limited"])
        with ThreadPoolExecutor() as pool:
            updates = [pool.submit(self.aim, direction="right") for _ in range(4)]
        self.assertTrue(all(update.result()["run_id"] == run["run_id"] for update in updates))
        self.assertAlmostEqual(self.runtime.state()["aim_target"]["x"], .2)
        self.runtime.execute("stop", {})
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
            with self.assertLogs("runtime.controller", level="ERROR"):
                self.assertEqual(locate(boxes)["status"], "FAILED")
        self.devices._camera.latest = (monotonic() - 1, self.frame)
        self.assertEqual(self.runtime.run_behavior("locate_face")["error"]["code"], "PRECONDITION_FAILED")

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
