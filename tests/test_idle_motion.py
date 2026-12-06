import unittest
from unittest.mock import patch

from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from runtime import Runtime


class IdleMotionTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.lamp = Lamp(lambda: self.now)
        self.runtime = Runtime(lamp_profile(self.lamp, hardware=None))
        self.addCleanup(self.runtime.close)
        self.idle = self.runtime.run_behavior("idle_motion")["run_id"]

    def test_wait_repeat_yield_and_restart_after_five_free_seconds(self):
        self.now = 4.99
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        self.assertIsNone(self.runtime.state()["motion"])
        self.now = 5
        with patch("runtime.behaviors.idle_motion.randint", return_value=30), \
                patch.object(self.lamp, "play_idle_window", wraps=self.lamp.play_idle_window) as play:
            self.assertEqual(self.runtime.state()["motion"], "idle_shift")
            self.now = 12
            self.assertEqual(self.runtime.state()["motion"], "idle_shift")
            play.assert_called_once_with(30, start_at=5)
        self.assertEqual(self.runtime.resources()["lamp.motion"], {self.idle: "write"})
        duplicate = self.runtime.run_behavior("idle_motion")
        self.assertEqual(duplicate["error"]["owners"], {"lamp.motion": [self.idle]})
        self.now += 0.4
        pose = self.runtime.state()["joints_deg"]
        nod = self.runtime.run_behavior("nod")
        self.assertEqual(nod["status"], "RUNNING")
        self.assertEqual(self.runtime.state()["joints_deg"], pose)
        self.assertEqual(self.runtime.resources()["lamp.motion"], {nod["run_id"]: "write"})
        self.now += nod["duration_s"]
        self.assertEqual(self.runtime.get(nod["run_id"])["status"], "SUCCESS")
        self.now += 4.99
        self.assertIsNone(self.runtime.state()["motion"])
        self.now += 0.02
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        events = [e["kind"] for e in self.runtime.activity()["events"] if e["run_id"] == self.idle]
        self.assertEqual(events, ["requested", "admitted", "idle_acquired", "idle_yielded", "idle_acquired"])

    def test_short_rests_release_motion_and_each_phase_gets_a_fresh_draw(self):
        with patch("runtime.behaviors.idle_motion.randint", side_effect=[1, 1, 30, 13, 2]) as draw:
            for now, moving in [(5, True), (5.5, True), (6, False), (6.9, False), (7, True),
                                (36.9, True), (37.000001, False), (49.9, False), (50.000001, True)]:
                self.now = now
                state = self.runtime.state()
                self.assertEqual(state["motion"] == "idle_shift", moving)
                self.assertEqual(bool(self.runtime.resources()["lamp.motion"]), moving)
                if not moving:
                    self.assertTrue(state["is_neutral"])
            self.assertEqual([item.args for item in draw.call_args_list], [(1, 30)] * 5)
            self.assertEqual(self.runtime.get(self.idle)["status"], "RUNNING")

    def test_foreground_during_rest_restarts_five_second_eligibility_delay(self):
        with patch("runtime.behaviors.idle_motion.randint", side_effect=[1, 3, 15]):
            self.now = 5
            self.runtime.state()
            self.now = 6
            self.assertFalse(self.runtime.resources()["lamp.motion"])
            run = self.runtime.run_behavior("greet_person")
            self.now += run["duration_s"]
            self.assertEqual(self.runtime.get(run["run_id"])["status"], "SUCCESS")
            self.now += 4.99
            self.assertFalse(self.runtime.resources()["lamp.motion"])
            self.now += 0.02
            self.assertEqual(self.runtime.resources()["lamp.motion"], {self.idle: "write"})

    def test_only_admissible_motion_interrupts_idle_and_cancel_leaves_new_owner_moving(self):
        self.now = 5
        light = self.runtime.run_behavior("pulse", {"cycles": 1})
        denied = self.runtime.run_behavior("greet_person")
        self.assertEqual(denied["error"]["owners"], {"lamp.led": [light["run_id"]]})
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        self.runtime.cancel(light["run_id"])
        greeting = self.runtime.run_behavior("greet_person")
        self.assertEqual(set(greeting["claims"]), {"lamp.motion", "lamp.led"})
        self.runtime.cancel(self.idle)
        self.assertEqual(self.runtime.state()["motion"], "greet_person")
        self.now += greeting["duration_s"]
        self.assertTrue(self.runtime.state()["is_neutral"])
        self.now += 10
        self.assertFalse(any(self.runtime.resources().values()))

    def test_stop_ends_background_run_and_leaves_lamp_still(self):
        self.now = 5.3
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        self.now += 0.25
        self.runtime.execute("stop", {})
        frozen = self.runtime.state()
        self.now += 60
        self.assertEqual(self.runtime.state(), frozen)
        self.assertIsNone(frozen["motion"])
        self.assertEqual(self.runtime.get(self.idle)["status"], "CANCELED")

    def test_failed_motion_handoff_preserves_idle_ownership_and_allows_retry(self):
        self.now = 5
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        with patch.object(self.lamp, "freeze", side_effect=RuntimeError("device busy")), \
                self.assertLogs("runtime.controller", level="ERROR"):
            failed = self.runtime.run_behavior("greet_person")
        self.assertEqual(failed["error"]["code"], "EXECUTION_FAILED")
        self.assertEqual(self.runtime.resources(), {"lamp.motion": {self.idle: "write"}, "lamp.led": {}})
        self.assertEqual(self.runtime.run_behavior("greet_person")["status"],
                         "RUNNING")
