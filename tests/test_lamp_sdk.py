import unittest
from concurrent.futures import ThreadPoolExecutor
from math import cos, dist, radians, sin
from random import Random
from unittest.mock import patch

from robot_sdk import Lamp
from robot_sdk.capabilities.compositions import GESTURES
from robot_sdk.capabilities.definitions import Composition, Output
from robot_sdk.lamp_model import VIEW_POSITION, VIEW_TARGET


class LampTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.lamp = Lamp(lambda: self.now)

    def test_primitive_and_composed_capabilities_share_the_sdk_entry_point(self):
        self.assertEqual(set(self.lamp.capabilities), {
            "move_joints", "set_light", "stop", "nod", "stand", "neutral", "droop", "spin", "dance_gangnam",
            "dance_uptown_funk", "dance_stayin_alive", "excited", "curious", "shy", "blink", "pulse",
            "idle_shift", "greet_person", "aim_light_at",
        })
        self.lamp.execute("set_light", {"brightness": 0.4})
        receipt = self.lamp.execute("greet_person", {})
        self.assertGreater(receipt["duration_s"], 0)
        self.assertEqual(self.lamp.state()["motion"], "greet_person")
        self.assertEqual(self.lamp.state()["light_effect"], "greet_person")
        with self.assertRaises(ValueError):
            self.lamp.execute("greet_person", {"brightness": 0.7})
        self.now = receipt["duration_s"]
        self.assertEqual(self.lamp.state()["led"]["brightness"], 0.4)

    def test_neutral_returns_all_joints_to_the_startup_pose_without_interrupting_light(self):
        initial = self.lamp.state()
        self.assertTrue(initial["is_neutral"])
        self.assertEqual(self.lamp.execute("neutral", {})["duration_s"], 0)
        away = {name: joint.minimum for name, joint in self.lamp.joints.items()}
        self.now += self.lamp.execute("move_joints", {"joints": away})["duration_s"]
        self.assertFalse(self.lamp.state()["is_neutral"])
        self.lamp.execute("pulse", {})
        duration = self.lamp.execute("neutral", {})["duration_s"]
        self.assertGreater(duration, 0)
        self.assertEqual(self.lamp.state()["light_effect"], "pulse")
        finish = self.now + duration
        self.now += duration / 2
        midway = self.lamp.state()
        self.assertEqual(midway["motion"], "neutral")
        self.assertFalse(midway["is_neutral"])
        for joint, angle in initial["joints_deg"].items():
            self.assertAlmostEqual(midway["joints_deg"][joint], (angle + away[joint]) / 2)
        self.now = finish
        settled = self.lamp.state()
        self.assertEqual(settled["joints_deg"], initial["joints_deg"])
        self.assertIsNone(settled["motion"])
        self.assertTrue(settled["is_neutral"])

    def test_neutral_status_follows_the_actual_pose_after_stop_or_manual_motion(self):
        rest = self.lamp.state()["joints_deg"]
        self.now += self.lamp.execute("droop", {})["duration_s"]
        duration = self.lamp.execute("neutral", {})["duration_s"]
        self.now += duration / 2
        self.lamp.execute("stop", {})
        self.assertIsNone(self.lamp.state()["motion"])
        self.assertFalse(self.lamp.state()["is_neutral"])
        self.now += self.lamp.execute("move_joints", {"joints": rest})["duration_s"]
        self.assertTrue(self.lamp.state()["is_neutral"])

    def test_screen_blink_waits_for_arrival_then_restores_light_and_neutral_pose(self):
        neutral = self.lamp.state()["joints_deg"]
        led = {"brightness": 0.37, "color": "#3499cc"}
        self.lamp.execute("set_light", led)
        outward = [(p - t) / dist(VIEW_POSITION, VIEW_TARGET) for p, t in zip(VIEW_POSITION, VIEW_TARGET)]
        for yaw in (0, 145):
            with self.subTest(yaw=yaw):
                self.now += self.lamp.execute("move_joints", {"joints": {"base.yaw": yaw}})["duration_s"]
                begin = self.now
                duration = self.lamp.execute("greet_person", {})["duration_s"]
                arrival = begin + max(0.85, 1.5 * (yaw + 45) / self.lamp.speeds["base.yaw"])
                self.now = arrival + 0.1
                facing = self.lamp.state()
                self.assertEqual(facing["led"], led)
                joints = facing["joints_deg"]
                self.assertAlmostEqual(joints["shoulder.pitch"] + joints["elbow.pitch"], 0)
                azimuth = radians(180 + joints["base.yaw"] + joints["neck.yaw"])
                pitch = radians(joints["head.pitch"])
                normal = (cos(azimuth) * cos(pitch), sin(azimuth) * cos(pitch), -sin(pitch))
                self.assertLess(dist(normal, outward), 1e-9)
                self.now = arrival + 0.5
                self.assertEqual(self.lamp.state()["joints_deg"], joints)
                self.assertEqual(self.lamp.state()["led"], {**led, "brightness": 0})
                self.now = arrival + 0.85
                self.assertEqual(self.lamp.state()["joints_deg"], joints)
                self.assertEqual(self.lamp.state()["led"], led)
                self.now = begin + duration
                self.assertTrue(self.lamp.state()["is_neutral"])

    def test_idle_windows_settle_at_the_deadline_within_joint_speeds(self):
        for seconds in (1, 2, 17, 30):
            with self.subTest(seconds=seconds):
                start = self.lamp.state()["joints_deg"]
                duration = self.lamp.play_idle_window(seconds, start_at=self.now)
                self.assertAlmostEqual(duration, seconds)
                self.assertTrue(any(s.target != start for s in self.lamp.motion.segments))
                for beat in self.lamp.motion.segments:
                    for joint, target in beat.target.items():
                        self.assertLessEqual(1.5 * abs(target - beat.source[joint]),
                                             self.lamp.speeds[joint] * (beat.end - beat.start) + 1e-8)
                self.now += duration
                self.assertEqual(self.lamp.state()["joints_deg"], start)
                self.assertIsNone(self.lamp.state()["motion"])

    def test_idle_motion_varies_each_round_and_settles_even_at_joint_limits(self):
        rng = Random(3)
        names = []

        def choose(options):
            value = rng.choice(options)
            if isinstance(value, str):
                names.append(value)
            return value

        with patch("robot_sdk.capabilities.idle.choice", choose), \
                patch("robot_sdk.capabilities.idle.uniform", rng.uniform):
            for limit in ("minimum", "maximum"):
                pose = {name: getattr(joint, limit) for name, joint in self.lamp.joints.items()}
                self.now += self.lamp.execute("move_joints", {"joints": pose})["duration_s"]
                for _ in range(4):
                    duration = self.lamp.execute("idle_shift", {})["duration_s"]
                    excursion = 0
                    for beat in self.lamp.motion.segments:
                        for name, target in beat.target.items():
                            joint = self.lamp.joints[name]
                            self.assertLessEqual(joint.minimum, target)
                            self.assertLessEqual(target, joint.maximum)
                            self.assertLessEqual(1.5 * abs(target - beat.source[name]),
                                                 joint.speed * (beat.end - beat.start) + 1e-8)
                            excursion = max(excursion, abs(target - pose[name]))
                    self.assertGreater(excursion, 6)
                    self.now += duration
                    self.assertEqual(self.lamp.state()["joints_deg"], pose)
        for group in (names[:4], names[4:]):
            self.assertCountEqual(group, ["look_around", "sway", "fidget", "stretch"])
        self.assertNotEqual(names[3], names[4])

    def test_idle_look_leads_with_shade_and_fidget_changes_direction_with_smaller_shakes(self):
        def choose(options):
            return pattern if pattern in options else 1

        with patch("robot_sdk.capabilities.idle.choice", choose), \
                patch("robot_sdk.capabilities.idle.uniform", side_effect=lambda low, high: (low + high) / 2):
            pattern = "look_around"
            duration = self.lamp.execute("idle_shift", {})["duration_s"]
            self.now = 0.45
            glance = self.lamp.state()["joints_deg"]
            self.assertGreater(glance["neck.yaw"], 20)
            self.assertEqual(glance["base.yaw"], 0)
            self.now = 1.25  # Inside the hold, after the speed-limited neck turn.
            turn = self.lamp.state()["joints_deg"]
            self.assertGreater(turn["base.yaw"], 25)
            self.now += 0.4
            self.assertEqual(self.lamp.state()["joints_deg"], turn)

            self.now = duration
            pattern = "fidget"
            self.lamp.execute("idle_shift", {})
            shakes = self.lamp.motion.segments[1:5]
            angles = [beat.target["neck.yaw"] for beat in shakes]
            self.assertGreater(angles[0], 8)
            for before, after in zip(angles, angles[1:]):
                self.assertLess(before * after, 0)
                self.assertLess(abs(after), abs(before))
            self.assertLess(shakes[-1].end - shakes[0].start, 1.3)

    def test_duplicate_composition_cannot_replace_a_primitive(self):
        with patch.dict(GESTURES, set_light=Composition("set_light", {})):
            with self.assertRaisesRegex(ValueError, "Duplicate capability name: set_light"):
                Lamp()

    def test_expressive_gestures_return_to_the_callers_pose_and_light(self):
        pose = {name: joint.minimum for name, joint in self.lamp.joints.items()}
        self.now += self.lamp.execute("move_joints", {"joints": pose})["duration_s"]
        self.lamp.execute("set_light", {"color": "#446688", "brightness": 0.4})
        initial = self.lamp.state()
        for name in ("dance_gangnam", "dance_uptown_funk", "dance_stayin_alive", "excited", "curious", "shy"):
            with self.subTest(name=name):
                duration = self.lamp.execute(name, {})["duration_s"]
                finish = self.now + duration
                self.now += duration / 2
                state = self.lamp.state()
                self.assertEqual(state["motion"], name)
                self.assertNotEqual(state["joints_deg"], pose)
                if name in ("curious", "excited"):
                    self.assertEqual(state["led"], initial["led"])
                    self.assertIsNone(state["light_effect"])
                self.now = finish
                self.assertEqual(self.lamp.state(), initial)

    def test_curious_looks_and_waits_before_turning_its_body(self):
        start = self.lamp.state()["joints_deg"]
        self.lamp.execute("curious", {})
        self.now = 0.5
        glance = self.lamp.state()["joints_deg"]
        self.assertEqual(glance, {**start, "neck.yaw": 27})
        self.now = 0.78
        self.assertEqual(self.lamp.state()["joints_deg"], glance)
        self.now = 1.65
        followed = self.lamp.state()["joints_deg"]
        self.assertGreater(followed["base.yaw"], start["base.yaw"])
        self.assertLess(followed["neck.yaw"], glance["neck.yaw"])

    def test_gangnam_lands_eight_lit_bounces_on_the_hook(self):
        for pose in (self.lamp.state()["joints_deg"],
                     {k: j.maximum for k, j in self.lamp.joints.items()},
                     {k: j.minimum for k, j in self.lamp.joints.items()}):
            self.now += self.lamp.execute("move_joints", {"joints": pose})["duration_s"]
            initial = self.lamp.state()
            begin = self.now
            duration = self.lamp.execute("dance_gangnam", {})["duration_s"]
            self.assertAlmostEqual(duration, 1.55 + 8 * 60 / 132)
            for beat, side in enumerate((-1, 1, -1, -1, 1, -1, 1, 1)):
                self.now = begin + 1.55 + beat * 60 / 132 - 30 / 132
                rise = self.lamp.state()
                self.assertAlmostEqual(rise["led"]["brightness"], 0.3)
                self.now += 30 / 132
                down = self.lamp.state()
                self.assertAlmostEqual(down["led"]["brightness"], 1)
                self.assertGreater(down["joints_deg"]["shoulder.pitch"], rise["joints_deg"]["shoulder.pitch"])
                yaw = self.lamp.joints["base.yaw"]
                self.assertAlmostEqual(down["joints_deg"]["base.yaw"],
                                       max(yaw.minimum, min(yaw.maximum, pose["base.yaw"] + 12 * side)))
            self.now = begin + duration + 1e-9
            self.assertEqual(self.lamp.state(), initial)

    def test_all_behaviors_stay_within_urdf_limits_and_speeds(self):
        for name in (*GESTURES, "idle_shift"):
            with self.subTest(name=name):
                duration = self.lamp.execute(name, {})["duration_s"]
                begin = self.now
                before = self.lamp.state()["joints_deg"]
                for step in range(1, 102):
                    self.now = begin + step * duration / 100
                    pose = self.lamp.state()["joints_deg"]
                    for key, angle in pose.items():
                        joint = self.lamp.joints[key]
                        self.assertLessEqual(joint.minimum, angle)
                        self.assertLessEqual(angle, joint.maximum)
                        self.assertLessEqual(abs(angle - before[key]), joint.speed * duration / 100 + 1e-8)
                    before = pose
                self.assertIsNone(self.lamp.state()["motion"])

    def test_song_cues_keep_time_at_both_joint_limits(self):
        for name, seconds in (("dance_uptown_funk", 6.30), ("dance_stayin_alive", 7.17)):
            for stop in ("minimum", "maximum"):
                with self.subTest(name=name, stop=stop):
                    pose = {k: getattr(j, stop) for k, j in self.lamp.joints.items()}
                    self.now += self.lamp.execute("move_joints", {"joints": pose})["duration_s"]
                    initial = self.lamp.state()
                    self.assertAlmostEqual(self.lamp.execute(name, {})["duration_s"], seconds)
                    self.now += seconds + 1e-8
                    self.assertEqual(self.lamp.state(), initial)

    def test_uptown_turns_in_locked_steps_on_the_horns(self):
        self.lamp.execute("dance_uptown_funk", {})
        self.now = 1.73
        windup = self.lamp.state()["joints_deg"]
        for hit in (2.12, 2.64, 3.16, 3.69, 4.21, 4.73):
            self.now = hit + 0.001
            lock = self.lamp.state()
            self.assertAlmostEqual(lock["led"]["brightness"], 1)
            self.now += 0.05
            self.assertEqual(self.lamp.state()["joints_deg"], lock["joints_deg"])
        finish = lock["joints_deg"]
        self.assertGreater(finish["base.yaw"] - windup["base.yaw"], 110)
        self.assertGreater(finish["neck.yaw"] - windup["neck.yaw"], 110)
        self.now = 4.73 + 0.25
        self.assertAlmostEqual(self.lamp.state()["led"]["brightness"], 0.16)

    def test_disco_flashes_during_the_turn_and_locks_high_then_low(self):
        self.lamp.execute("dance_stayin_alive", {})
        self.now = 1.38
        coil = self.lamp.state()["joints_deg"]
        self.now = 3.12
        mid = self.lamp.state()
        self.assertAlmostEqual(mid["led"]["brightness"], 1)
        self.now += 0.05
        self.assertGreater(self.lamp.state()["joints_deg"]["base.yaw"], mid["joints_deg"]["base.yaw"])
        self.now = 4.28 + 0.001
        high = self.lamp.state()
        for joint in ("base.yaw", "neck.yaw"):
            self.assertGreater(high["joints_deg"][joint] - coil[joint], 130)
        self.now += 0.08
        self.assertEqual(high["joints_deg"], self.lamp.state()["joints_deg"])
        self.now = 5.44
        low = self.lamp.state()
        self.assertGreater(low["joints_deg"]["head.pitch"] - high["joints_deg"]["head.pitch"], 45)
        self.assertNotEqual(high["led"]["color"], low["led"]["color"])

    def test_dance_color_holds_between_hits_freezes_and_can_be_overridden(self):
        self.lamp.execute("set_light", {"color": "#335577", "brightness": 0.42})
        self.lamp.execute("dance_uptown_funk", {})
        self.now = 2.12
        self.assertEqual(self.lamp.state()["led"]["color"], "#a9faff")
        self.now = 2.61 - 0.01
        self.assertEqual(self.lamp.state()["led"]["color"], "#a9faff")
        self.now += 0.02
        self.assertEqual(self.lamp.state()["led"]["color"], "#ffae12")
        self.lamp.execute("stop", {})
        frozen = self.lamp.state()["led"]
        self.now += 10
        self.assertEqual(self.lamp.state()["led"], frozen)
        self.lamp.execute("set_light", {"brightness": 0.4})
        self.assertEqual(self.lamp.state()["led"], {"brightness": 0.4, "color": frozen["color"]})

    def test_preemption_and_stop_preserve_current_pose(self):
        self.lamp.execute("move_joints", {"joints": {"base.yaw": 100}, "duration_s": 2})
        self.now = 1
        midpoint = self.lamp.state()["joints_deg"]
        self.assertAlmostEqual(midpoint["base.yaw"], 50)
        self.lamp.execute("nod", {})
        self.assertEqual(midpoint, self.lamp.state()["joints_deg"])
        self.now += 0.2
        self.assertNotEqual(midpoint["head.pitch"], self.lamp.state()["joints_deg"]["head.pitch"])
        self.lamp.execute("stop", {})
        stopped = self.lamp.state()
        self.now += 10
        self.assertEqual(stopped, self.lamp.state())
        self.assertEqual(stopped["joints_deg"]["base.yaw"], 50)

    def test_invalid_custom_beat_does_not_interrupt_existing_gesture(self):
        invalid = Composition("nod", {Output.MOTION: lambda pose: [(0.5, {"neck.yaw": 300})]})
        with patch.dict(GESTURES, nod=invalid):
            self.lamp = Lamp(lambda: self.now)
        self.lamp.execute("dance_gangnam", {})
        with self.assertRaises(ValueError):
            self.lamp.execute("nod", {})
        self.assertEqual(self.lamp.state()["motion"], "dance_gangnam")

    def test_invalid_second_track_aborts_entire_behavior(self):
        invalid = Composition("greet_person", {**GESTURES["greet_person"].tracks,
                                     Output.LIGHT: lambda light: [(0.3, {"brightness": 2})]})
        with patch.dict(GESTURES, greet_person=invalid):
            self.lamp = Lamp(lambda: self.now)
        before = self.lamp.state()
        with self.assertRaises(ValueError):
            self.lamp.execute("greet_person", {})
        self.now = 0.25
        self.assertEqual(before, self.lamp.state())

    def test_independent_lights_restore_and_handle_concurrent_callers(self):
        with ThreadPoolExecutor() as pool:
            results = [pool.submit(self.lamp.execute, action, args) for action, args in [
                ("spin", {}),
                ("set_light", {"color": "#00aaff", "brightness": 0.3})]]
            for result in results:
                result.result()
        for effect in ("blink", "pulse"):
            self.lamp.execute(effect, {})
            self.now += 0.1
            state = self.lamp.state()
            self.assertEqual(state["motion"], "spin")
            self.assertNotEqual(state["led"]["brightness"], 0.3)
            self.now += 2
            self.assertEqual(self.lamp.state()["led"], {"color": "#00aaff", "brightness": 0.3})

    def test_invalid_commands_leave_state_intact(self):
        initial = self.lamp.state()
        for action, args in [
            ("set_light", {"brightness": True}), ("set_light", {"color": "red"}),
            ("set_light", {}), ("move_joints", {"joints": {}}),
            ("move_joints", {"joints": {"base.yaw": 180}}),
            ("move_joints", {"joints": {"head.roll": 0}}),
            ("move_joints", {"joints": {"neck.yaw": float("nan")}}),
            ("fly", {}), ("stop", {"extra": 1}),
        ]:
            with self.subTest(action=action, args=args), self.assertRaises(ValueError):
                self.lamp.execute(action, args)
        self.assertEqual(self.lamp.state(), initial)
