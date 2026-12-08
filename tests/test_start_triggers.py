from dataclasses import replace
from time import monotonic
from unittest import TestCase
from unittest.mock import patch

from contracts.resource_names import LAMP_MOTION

from hardware_sdk import MediaDevices
from perception.face_detection import FaceDetector
from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from runtime import Runtime
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS
from runtime.behaviors.scheduler import IdleMotionRule, scheduler_binding
from runtime.triggers import Observation, Schedule, StartPolicy


class StartTriggersTest(TestCase):
    def setUp(self):
        self.now = 0
        self.lamp = Lamp(lambda: self.now)

    def runtime(self, **options):
        runtime = Runtime(lamp_profile(self.lamp, **options))
        self.addCleanup(runtime.close)
        return runtime

    def test_launch_only_is_idempotent_and_uses_profile_arguments(self):
        policy = StartPolicy(explicit=False, launch={"brightness": .4})
        runtime = self.runtime(hardware=None, starts={"set_light": policy})
        entry = runtime.actions["run_behavior"]["behaviors"]["set_light"]
        self.assertEqual(entry["enabled_starts"], {"launch": {"brightness": .4}})
        with self.assertRaises(ValueError):
            runtime.run_behavior("set_light", {"brightness": 1})
        runs = runtime.launch()
        self.assertEqual([r["arguments"]["name"] for r in runs], ["scheduler", "set_light"])
        self.assertEqual(runtime.state()["led"]["brightness"], .4)
        self.assertEqual(runtime.launch(), [])

    def test_schedule_coalesces_late_ticks_skips_active_runs_and_checks_admission(self):
        policy = StartPolicy(explicit=False, schedule=Schedule(1, {"cycles": 1}))
        runtime = self.runtime(hardware=None, starts={"blink": policy})
        with self.assertRaises(ValueError):
            runtime.run_behavior("blink")
        runtime.state()
        self.assertEqual(runtime.activity()["events"], [])
        self.now = 3.8
        runtime.state()
        self.now = 4
        runtime.resources()  # The 3.8-second blink still owns the LED.
        self.now = 4.9
        runtime.run_behavior("pulse")
        self.now = 5
        runtime.state()
        events = [e for e in runtime.activity()["events"] if e["name"] == "blink"]
        self.assertEqual([e["kind"] for e in events], ["requested", "admitted", "success", "requested", "failed"])
        self.assertEqual(events[-1]["error_code"], "RESOURCE_BUSY")
        self.assertTrue(all(e["trigger"] == "schedule" for e in events))
        runtime.close()
        self.now = 10
        runtime.state()
        self.assertFalse(any(runtime.resources().values()))

    def test_scheduler_rules_share_event_dispatch_and_a_stale_idle_deadline_is_dropped(self):
        class AimRule:
            def __init__(self):
                self.sent = False

            def poll(self, now, board):
                if now >= 60 and not self.sent:
                    self.sent = True
                    yield Observation(payload={"direction": "left"})

        rules = {"aim_due": AimRule, "idle_motion_due": lambda: IdleMotionRule(LAMP_MOTION)}
        profile = lamp_profile(self.lamp, hardware=None, starts={"aim_light_at": StartPolicy(events={"aim_due": None})})
        bindings = {**profile.bindings, "scheduler": scheduler_binding(rules)}
        behaviors = {**profile.behaviors, "scheduler": replace(profile.behaviors["scheduler"], emits=tuple(rules))}
        runtime = Runtime(replace(profile, bindings=bindings, behaviors=behaviors))
        self.addCleanup(runtime.close)
        runtime.launch()
        self.now = 60
        self.assertEqual(runtime.state()["motion"], "aim_light_at")
        events = runtime.activity()["events"]
        self.assertTrue(any(e["kind"] == "idle_motion_due" for e in events))
        self.assertFalse(any(e["name"] == "idle_motion" for e in events))
        aim, = runtime.resources()[LAMP_MOTION]
        self.now += runtime.get(aim)["duration_s"]
        self.assertEqual(runtime.get(aim)["status"], "SUCCESS")
        self.now += 60.001
        self.assertEqual(runtime.state()["motion"], "idle_shift")

    def test_invalid_forwarded_arguments_fail_only_the_event_start(self):
        runtime = self.runtime(hardware=None, starts={"idle_motion": StartPolicy(),
                                                     "move_joints": StartPolicy(events={"idle_motion_due": None})})
        scheduler, = runtime.launch()
        self.now = 60
        runtime.state()
        self.assertEqual(runtime.get(scheduler["run_id"])["status"], "RUNNING")
        failed, = [event for event in runtime.activity()["events"] if event["kind"] == "failed"]
        self.assertEqual((failed["name"], failed["error_code"]), ("move_joints", "INVALID_EVENT_ARGUMENTS"))
        self.assertFalse(runtime.resources()[LAMP_MOTION])

    def test_camera_only_greeting_is_enabled_by_default_and_can_be_disabled(self):
        for routed in (False, True):
            with self.subTest(routed=routed), patch("hardware_sdk.camera.Camera.open"), \
                    patch.object(FaceDetector, "start"), patch.object(FaceDetector, "active", return_value=True), \
                    patch.object(FaceDetector, "drain_alert_times", side_effect=[[monotonic()], []]):
                starts = {} if routed else {"greet_person": StartPolicy()}
                runtime = self.runtime(hardware=MediaDevices(microphone=None, speaker=None), starts=starts)
                source = runtime.run_behavior("detect_person")
                runtime.state()
                events = runtime.activity()["events"]
                self.assertEqual([e["run_id"] for e in events if e["kind"] == "face_alert"], [source["run_id"]])
                self.assertFalse(any(e["name"] == "voice_session" for e in events))
                children = [e["name"] for e in events if e["kind"] == "requested" and e.get("parent_run_id")]
                self.assertEqual(children, ["greet_person"] if routed else [])
                runtime.close()

    def test_stop_and_close_do_not_start_runs_from_final_observations(self):
        for action in ("stop", "close"):
            with self.subTest(action=action), patch("hardware_sdk.camera.Camera.open"), \
                    patch.object(FaceDetector, "start"), patch.object(FaceDetector, "active", return_value=True), \
                    patch.object(FaceDetector, "drain_alert_times", return_value=[monotonic()]):
                starts = {"greet_person": StartPolicy(events={"face_alert": {}})}
                runtime = self.runtime(hardware=MediaDevices(microphone=None, speaker=None), starts=starts)
                runtime.run_behavior("detect_person")
                if action == "stop":
                    runtime.execute("stop", {})
                else:
                    runtime.close()
                runtime.state()
                events = runtime.activity()["events"]
                self.assertTrue(any(e["kind"] == "face_alert" for e in events))
                self.assertFalse(any(e["name"] == "greet_person" for e in events))

    def test_profile_checks_supported_modes_and_validates_automatic_arguments(self):
        spec = replace(BUILTIN_BEHAVIORS["nod"], start_modes=("event",))
        with self.assertRaisesRegex(ValueError, "start modes"):
            self.runtime(hardware=None, repertoire={"nod": spec}, starts={"nod": StartPolicy()})
        for policy in (StartPolicy(schedule=Schedule(5)), StartPolicy(events={"face_alert": {}})):
            with self.subTest(policy=policy), self.assertRaisesRegex(ValueError, "joints"):
                self.runtime(hardware=None, starts={"move_joints": policy})
        for invalid in (0, -2, True, float("nan"), float("inf")):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "interval"):
                Schedule(invalid)
