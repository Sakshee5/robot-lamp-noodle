from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from api.camera_preview import CameraPreview
from hardware_sdk import MediaDevices
from robot_profiles.lamp import lamp_profile
from robot_profiles.lamp_runtime import LampRuntime
from robot_profiles.sleep import LampSleep
from robot_sdk import Lamp
from runtime.triggers import Schedule, StartPolicy


class SleepTest(TestCase):
    def setUp(self):
        self.now = 0
        self.wall = datetime(2026, 12, 7, 12).timestamp()

    def advance(self, seconds):
        self.now += seconds
        self.wall += seconds

    def start(self, *, hardware=None, path=None, starts=None):
        policy = LampSleep(wall_clock=lambda: self.wall, path=path)
        profile = lamp_profile(Lamp(lambda: self.now), hardware=hardware, sleep=policy, starts=starts)
        runtime = LampRuntime(profile, policy)
        self.addCleanup(runtime.close)
        return runtime

    def test_crossing_bedtime_sleeps_and_morning_restores_light_and_background(self):
        self.wall = datetime(2026, 12, 7, 22, 59, 59).timestamp()
        r = self.start()
        r.launch()
        light = {"brightness": .45, "color": "#336699"}
        r.run_behavior("set_light", light)
        self.advance(1)
        state = r.state()
        self.assertEqual((state["sleep"]["reason"], state["motion"], state["light_effect"]),
                         ("bedtime", "droop", "dim"))
        children = [e for e in r.activity()["events"] if e.get("parent_run_id") == r.sleep_run
                    and e["kind"] == "requested"]
        self.assertEqual([e["name"] for e in children], ["droop", "dim"])
        self.advance(2)
        self.assertEqual(r.state()["led"]["brightness"], 0)
        self.advance(8 * 3600 - 2)
        self.assertFalse(r.state()["sleep"]["asleep"])
        self.assertEqual(r.state()["led"], light)
        self.assertTrue(r._active_behavior("idle_motion"))

    def test_night_wake_sleeps_at_ten_minutes_even_while_polled(self):
        self.wall = datetime(2026, 12, 7, 2).timestamp()
        r = self.start(starts={"blink": StartPolicy(schedule=Schedule(30))})
        self.assertEqual(r.launch(), [])
        self.assertTrue(r.state()["sleep"]["asleep"])
        self.assertFalse(r.wake()["asleep"])
        for _ in range(599):
            self.advance(1)
            self.assertFalse(r.state()["sleep"]["asleep"])
            r.resources()
            r.activity()
        self.advance(1)
        self.assertEqual(r.state()["sleep"]["reason"], "bedtime")
        self.assertFalse(r._active_behavior("blink"))

    def test_deliberate_activity_and_its_completion_restart_idle_period(self):
        self.wall = datetime(2026, 12, 7, 1).timestamp()
        r = self.start()
        r.wake()
        self.advance(590)
        run = r.run_behavior("pulse", {"cycles": 10})
        self.advance(11)
        self.assertEqual(r.get(run["run_id"])["status"], "RUNNING")
        self.advance(10)
        self.assertEqual(r.get(run["run_id"])["status"], "SUCCESS")
        self.advance(599)
        self.assertFalse(r.state()["sleep"]["asleep"])
        self.advance(1)
        self.assertTrue(r.state()["sleep"]["asleep"])

    def test_morning_ends_night_override(self):
        self.wall = datetime(2026, 12, 7, 6, 55).timestamp()
        r = self.start()
        r.wake()
        self.advance(601)
        self.assertFalse(r.state()["sleep"]["asleep"])

    def test_timer_expiry_at_night_hands_off_to_bedtime(self):
        self.wall = datetime(2026, 12, 7, 22, 55).timestamp()
        r = self.start()
        run = r.run_behavior("sleep", {"minutes": 15})
        morning = datetime(2026, 12, 8, 7).timestamp()
        self.assertEqual(run["result"]["wake_at"], morning)
        self.assertTrue(run["result"]["deferred_to_morning"])
        self.advance(900)
        self.assertEqual(r.state()["sleep"]["reason"], "bedtime")
        self.advance(morning - self.wall)
        self.assertFalse(r.state()["sleep"]["asleep"])
        self.assertEqual(r.get(run["run_id"])["status"], "SUCCESS")

    def test_restart_during_explicit_privacy_never_opens_inputs_even_at_morning(self):
        with TemporaryDirectory() as directory, patch("sounddevice.RawInputStream") as mic:
            path = Path(directory) / "nap.json"
            devices = MediaDevices(camera=None, speaker=None)
            r = self.start(path=path, hardware=devices)
            r.run_behavior("sleep")
            mic.return_value.close.assert_called_once()
            r.close()
            self.wall = datetime(2026, 12, 8, 7).timestamp()
            restored = self.start(path=path, hardware=devices)
            self.assertEqual(restored.state()["sleep"]["reason"], "privacy")
            self.assertEqual(mic.call_count, 1)
            restored.wake()
            self.assertEqual(mic.call_count, 2)
            self.assertFalse(path.exists())

    def test_night_startup_opens_no_input_devices_until_manual_wake(self):
        self.wall = datetime(2026, 12, 7, 23).timestamp()
        with patch("sounddevice.RawInputStream") as mic:
            r = self.start(hardware=MediaDevices(camera=None, speaker=None))
            r.launch()
            mic.assert_not_called()
            r.wake()
            mic.return_value.start.assert_called_once()
            self.advance(600)
            self.assertTrue(r.state()["sleep"]["asleep"])
            mic.return_value.close.assert_called_once()

    def test_driver_close_failure_stays_visible_on_subsequent_polls(self):
        with patch("sounddevice.RawInputStream") as mic:
            r = self.start(hardware=MediaDevices(camera=None, speaker=None))
            mic.return_value.close.side_effect = OSError("driver refused close")
            with self.assertLogs("robot_profiles.lamp_runtime", level="ERROR"):
                r.run_behavior("sleep")
            for _ in range(2):
                self.assertIn("driver refused close", r.state()["sleep"]["sensor_error"])
            # Shutdown reports the driver fault as well.
            with self.assertRaisesRegex(RuntimeError, "driver refused close"):
                r.close()

    def test_sleep_closes_driver_handles_clears_frame_and_ends_existing_preview(self):
        devices = MediaDevices()
        camera = Mock()
        def frame():
            sleep(.002)
            return True, np.zeros((8, 8, 3), np.uint8)
        camera.retrieve.side_effect = frame
        with patch("hardware_sdk.camera.cv2.VideoCapture", return_value=camera) as open_camera, \
                patch("sounddevice.RawInputStream") as mic, patch("sounddevice.OutputStream") as speaker:
            open_camera.waitAny.return_value = (True, [0])
            r = self.start(hardware=devices)
            preview = CameraPreview(r, devices.latest_camera_frame)
            with preview.subscribe() as viewer:
                self.assertTrue(preview.jpeg(viewer))
                recording = r.run_behavior("record_audio", {"duration_s": 5})
                run = r.run_behavior("sleep", {"minutes": 15})
                mic.return_value.close.assert_called_once()
                speaker.return_value.close.assert_called_once()
                camera.release.assert_called_once()
                self.assertIsNone(devices._camera.latest)
                self.assertEqual(r.get(recording["run_id"])["status"], "CANCELED")
                with self.assertRaisesRegex(RuntimeError, "preview ended"):
                    preview.jpeg(viewer)
                for name in ("voice_session", "capture_frame", "preview_camera", "nod"):
                    with self.assertRaisesRegex(ValueError, "asleep"):
                        r.run_behavior(name)
                with self.assertRaisesRegex(ValueError, "Wake up"):
                    r.cancel(run["run_id"])
                self.advance(899)
                self.assertTrue(r.state()["sleep"]["asleep"])
                self.advance(1)
                self.assertFalse(r.state()["sleep"]["asleep"])
                self.assertEqual(open_camera.call_count, 2)
                self.assertEqual(mic.call_count, 2)
            r.close()
