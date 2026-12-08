import unittest
from math import inf, nextafter
from unittest.mock import patch

from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from runtime import Runtime
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS


class IdleMotionTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.lamp = Lamp(lambda: self.now)
        self.runtime = Runtime(lamp_profile(self.lamp, hardware=None))
        self.addCleanup(self.runtime.close)
        scheduler, = self.runtime.launch()
        self.scheduler = scheduler["run_id"]

    def test_only_idle_motion_is_exposed_as_a_behavior(self):
        catalog = self.runtime.actions["run_behavior"]
        self.assertEqual(catalog["behaviors"]["idle_motion"]["yields"], ["lamp.motion"])
        self.assertEqual([name for name in catalog["behaviors"] if name.startswith("idle_")], ["idle_motion"])
        self.assertNotIn("idle_shift", catalog["parameters"]["properties"]["name"]["enum"])
        for behavior in BUILTIN_BEHAVIORS.values():
            for peers in behavior.replace.values():
                self.assertNotIn("idle_shift", peers)
        with self.assertRaises(ValueError):
            self.runtime.run_behavior("idle_shift")
        self.assertIn("idle_shift", self.lamp.capabilities)

    def test_idle_yields_to_aim_and_waits_one_free_minute_after_arrival(self):
        self.now = 59.99
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        self.assertIsNone(self.runtime.state()["motion"])
        self.now = 60
        with patch("runtime.behaviors.scheduler.randint", return_value=10), \
                patch.object(self.lamp, "play_idle_window", wraps=self.lamp.play_idle_window) as play:
            self.assertEqual(self.runtime.state()["motion"], "idle_shift")
            self.now = 67
            self.assertEqual(self.runtime.state()["motion"], "idle_shift")
            play.assert_called_once_with(10, start_at=60)
        idle, = self.runtime.resources()["lamp.motion"]
        self.assertNotEqual(idle, self.scheduler)
        duplicate = self.runtime.run_behavior("idle_motion")
        self.assertEqual(duplicate["error"]["owners"], {"lamp.motion": [idle]})
        self.now += 0.4
        pose = self.runtime.state()["joints_deg"]
        aim = self.runtime.run_behavior("aim_light_at", {"x": .85, "y": .2, "aspect": 1.5})
        self.assertEqual(aim["status"], "RUNNING")
        self.assertEqual(self.runtime.state()["joints_deg"], pose)
        self.assertEqual(self.runtime.resources()["lamp.motion"], {aim["run_id"]: "write"})
        self.now += aim["duration_s"]
        self.assertEqual(self.runtime.get(aim["run_id"])["status"], "SUCCESS")
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        aimed_pose = self.runtime.state()["joints_deg"]
        deadline = self.now + 60
        self.now = nextafter(deadline, -inf)
        self.assertIsNone(self.runtime.state()["motion"])
        self.assertEqual(self.runtime.state()["joints_deg"], aimed_pose)
        self.assertEqual(self.runtime.get(idle)["status"], "CANCELED")
        self.now = nextafter(deadline, inf)
        following_idle, = self.runtime.resources()["lamp.motion"]
        self.assertNotIn(following_idle, (idle, self.scheduler))
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        events = self.runtime.activity()["events"]
        due = [e for e in events if e["kind"] == "idle_motion_due"]
        self.assertEqual([e["run_id"] for e in due], [self.scheduler, self.scheduler])
        starts = [e for e in events if e["name"] == "idle_motion" and e["trigger"] == "event"
                  and e["kind"] == "requested"]
        self.assertEqual([e["run_id"] for e in starts], [idle, following_idle])
        for start, event in zip(starts, due):
            self.assertEqual((start["parent_run_id"], start["trigger_event"]), (self.scheduler, "idle_motion_due"))
            self.assertEqual(self.runtime.get(start["run_id"])["arguments"]["arguments"], event["payload"])
        self.assertEqual(self.runtime.get(self.scheduler)["status"], "RUNNING")

    def test_rests_release_motion_and_each_phase_gets_a_fresh_draw(self):
        with patch("runtime.behaviors.scheduler.randint", side_effect=[5, 30, 10, 60, 7]) as draw:
            for now, moving in [(60, True), (64.99, True), (65.001, False), (94.99, False), (95.002, True),
                                (104.99, True), (105.003, False), (164.99, False), (165.004, True)]:
                self.now = now
                state = self.runtime.state()
                self.assertEqual(state["motion"] == "idle_shift", moving)
                self.assertEqual(bool(self.runtime.resources()["lamp.motion"]), moving)
                if not moving:
                    self.assertTrue(state["is_neutral"])
            self.assertEqual([item.args for item in draw.call_args_list], [(5, 10), (30, 60)] * 2 + [(5, 10)])
            self.assertEqual(self.runtime.get(self.scheduler)["status"], "RUNNING")

    def test_foreground_during_rest_restarts_one_minute_eligibility_delay(self):
        with patch("runtime.behaviors.scheduler.randint", side_effect=[5, 30, 10]):
            self.now = 60
            self.runtime.state()
            self.now = 65.001
            self.assertFalse(self.runtime.resources()["lamp.motion"])
            run = self.runtime.run_behavior("shy")
            self.now += run["duration_s"]
            self.assertEqual(self.runtime.get(run["run_id"])["status"], "SUCCESS")
            self.now += 59.99
            self.assertFalse(self.runtime.resources()["lamp.motion"])
            self.now += 0.02
            self.assertEqual(self.runtime.state()["motion"], "idle_shift")

    def test_greeting_without_detector_leaves_idle_motion_and_light_untouched(self):
        self.now = 60
        before = self.runtime.state()
        owners = self.runtime.resources()
        self.assertEqual(before["motion"], "idle_shift")
        failed = self.runtime.run_behavior("greet_person")
        self.assertEqual(failed["error"]["code"], "PRECONDITION_FAILED")
        self.assertEqual(self.runtime.state(), before)
        self.assertEqual(self.runtime.resources(), owners)

    def test_only_admissible_motion_interrupts_idle_and_cancel_leaves_new_owner_moving(self):
        self.now = 60
        light = self.runtime.run_behavior("pulse", {"cycles": 1})
        denied = self.runtime.run_behavior("shy")
        self.assertEqual(denied["error"]["owners"], {"lamp.led": [light["run_id"]]})
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        self.runtime.cancel(light["run_id"])
        idle, = self.runtime.resources()["lamp.motion"]
        gesture = self.runtime.run_behavior("shy")
        self.assertEqual(set(gesture["claims"]), {"lamp.motion", "lamp.led"})
        self.assertEqual(self.runtime.cancel(idle)["status"], "CANCELED")
        self.assertEqual(self.runtime.state()["motion"], "shy")
        self.now += gesture["duration_s"]
        self.assertTrue(self.runtime.state()["is_neutral"])
        self.now += 10
        self.assertFalse(any(self.runtime.resources().values()))

    def test_canceling_a_fidget_preserves_scheduler_and_canceling_scheduler_disarms_future_starts(self):
        self.assertEqual(self.runtime.run_behavior("scheduler")["error"]["code"], "ALREADY_RUNNING")
        self.now = 60
        idle, = self.runtime.resources()["lamp.motion"]
        self.assertEqual(self.runtime.cancel(idle)["status"], "CANCELED")
        self.now += 61
        next_idle, = self.runtime.resources()["lamp.motion"]
        self.assertNotEqual(next_idle, idle)
        self.runtime.cancel(self.scheduler)
        self.now += 200
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        self.assertEqual(self.runtime.get(next_idle)["status"], "SUCCESS")
        self.assertEqual(self.runtime.launch(), [])

    def test_cancel_scheduler_at_deadline_discards_its_pending_movement(self):
        self.now = 60
        self.runtime.cancel(self.scheduler)
        self.assertIsNone(self.runtime.state()["motion"])
        self.assertFalse(any(e["name"] == "idle_motion" for e in self.runtime.activity()["events"]))

    def test_foreground_at_second_59_rearms_deadline_and_led_does_not(self):
        self.now = 59
        aim = self.runtime.run_behavior("aim_light_at", {"x": .9, "y": .2, "aspect": 1.5})
        self.now += aim["duration_s"]
        self.assertEqual(self.runtime.get(aim["run_id"])["status"], "SUCCESS")
        released = self.now
        self.now = released + 59
        self.runtime.run_behavior("blink")
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        self.now = released + 60.001
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        due = [e for e in self.runtime.activity()["events"] if e["kind"] == "idle_motion_due"]
        self.assertEqual(len(due), 1)

    def test_stop_ends_background_run_and_leaves_lamp_still(self):
        self.now = 60.3
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        self.now += 0.25
        self.runtime.execute("stop", {})
        frozen = self.runtime.state()
        self.now += 60
        self.assertEqual(self.runtime.state(), frozen)
        self.assertIsNone(frozen["motion"])
        self.assertEqual(self.runtime.get(self.scheduler)["status"], "CANCELED")

    def test_failed_motion_handoff_preserves_idle_ownership_and_allows_retry(self):
        self.now = 60
        self.assertEqual(self.runtime.state()["motion"], "idle_shift")
        idle, = self.runtime.resources()["lamp.motion"]
        with patch.object(self.lamp, "freeze", side_effect=RuntimeError("device busy")), \
                self.assertLogs("runtime.controller", level="ERROR"):
            failed = self.runtime.run_behavior("shy")
        self.assertEqual(failed["error"]["code"], "EXECUTION_FAILED")
        self.assertEqual(self.runtime.resources(), {"lamp.motion": {idle: "write"}, "lamp.led": {}})
        self.assertEqual(self.runtime.run_behavior("shy")["status"],
                         "RUNNING")
