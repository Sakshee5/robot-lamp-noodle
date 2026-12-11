from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from adapters.media import HardwareAdapter
from perception.object_detection import ObjectDetector, Yolo26n
from perception.object_tracks import Box, ObjectTracks
from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from runtime import Runtime
from runtime.triggers import Observation, StartPolicy


def book(x):
    return Box("book", x, .5, .2, .25)


class DetectorTest(TestCase):
    def test_export_input_and_class_filter(self):
        logits = np.full((1, 5, 80), -2.)
        logits[0, 0, 73] = logits[0, 1, 41] = logits[0, 2, 0] = logits[0, 3, 67] = 2
        logits[0, 2, 41] = 1  # A person is the winning label.
        logits[0, 4, 39] = -1  # A bottle below the confidence threshold.
        boxes = np.array([[[.2, .3, .1, .1], [.4, .5, .3, .2], [0.] * 4, [.7, .6, .1, .2], [0.] * 4]])
        with patch("onnxruntime.InferenceSession") as session:
            session.return_value.run.return_value = (logits, boxes)
            model = Yolo26n("weights.onnx")
            frame = np.full((40, 60, 3), (255, 0, 0), np.uint8)
            found = model.detect(frame)
        names, inputs = session.return_value.run.call_args.args
        self.assertEqual(names, ["logits", "pred_boxes"])
        self.assertEqual(inputs["pixel_values"].shape, (1, 3, 640, 640))
        np.testing.assert_array_equal(inputs["pixel_values"][0, :, 0, 0], [0, 0, 1])
        self.assertEqual(found, [Box("book", .2, .3, .1, .1), Box("mug", .4, .5, .3, .2),
                                 Box("cell phone", .7, .6, .1, .2)])

    def test_debug_log_shows_weak_winners_and_the_best_phone_even_if_it_loses(self):
        logits = np.full((1, 4, 80), -10.)
        logits[0, 0, [65, 67]] = [2., 1.]  # The best phone proposal wins as remote.
        logits[0, 1, 67] = -1.              # Another box wins as phone below the cutoff.
        logits[0, 2, 0] = 3.                # Person is unsupported.
        logits[0, 3, 39] = 0.               # Bottle qualifies at exactly 50%.
        frame = np.zeros((16, 32, 3), np.uint8)
        with patch("onnxruntime.InferenceSession") as session:
            session.return_value.run.return_value = logits, np.ones((1, 4, 4))
            model = Yolo26n("weights.onnx")
            with self.assertNoLogs("perception.object_detection", level="WARNING"), \
                    patch("perception.object_detection._debug_summary") as summary:
                self.assertEqual([box.label for box in model.detect(frame)], ["remote", "bottle"])
                summary.assert_not_called()
            with self.assertLogs("perception.object_detection", level="DEBUG") as logs, \
                    patch("perception.object_detection.monotonic", side_effect=[10., 10.9, 11.]):
                for _ in range(3):
                    self.assertEqual([box.label for box in model.detect(frame)], ["remote", "bottle"])
        self.assertEqual(len(logs.output), 2)
        for line in logs.output:
            self.assertIn("cell phone 26.9% (below cutoff)", line)
            self.assertIn("best cell phone 73.1% (same box won by remote 88.1%)", line)
            self.assertIn("person 95.3% (unsupported)", line)
            self.assertIn("bottle 50% (accepted)", line)

    def test_debug_log_handles_no_proposals(self):
        with patch("onnxruntime.InferenceSession") as session:
            session.return_value.run.return_value = np.empty((1, 0, 80)), np.empty((1, 0, 4))
            with self.assertLogs("perception.object_detection", level="DEBUG") as logs:
                self.assertEqual(Yolo26n("weights.onnx").detect(np.zeros((16, 32, 3), np.uint8)), [])
        self.assertIn("no boxes proposed", logs.output[0])

    def test_worker_skips_duplicate_frames_and_clears_failed_or_stopped_scene(self):
        frame = np.zeros((16, 32, 3), np.uint8)
        reader = Mock(side_effect=[(t, frame) for t in [1, 1, 2]] + [OSError("webcam disconnected")])
        detector = ObjectDetector(reader, "weights.onnx")
        detector.sample_interval_s = .002
        with patch("perception.object_detection.Yolo26n") as model:
            model.return_value.detect.return_value = [book(.5)]
            detector.start()
            self.addCleanup(detector.close)
            detector.thread.join(2)
            with self.assertRaisesRegex(OSError, "disconnected"):
                detector.active()
            self.assertEqual(model.return_value.detect.call_count, 2)
            self.assertFalse(detector.tracks.scene.tracks)
            detector.close()
            reader.side_effect = None
            reader.return_value = (monotonic(), frame)
            detector.start()
            deadline = monotonic() + 2
            while not detector.tracks.scene.tracks and monotonic() < deadline:
                sleep(.002)
            self.assertEqual(detector.tracks.scene.select({"object": "book"}).id, 2)
            detector.close()
            self.assertFalse(detector.tracks.scene.tracks)


class FollowTest(TestCase):
    def setUp(self):
        self.now = 10.
        self.tracks = ObjectTracks()
        detector = Mock(tracks=self.tracks)
        detector.start.return_value = None
        detector.close.side_effect = self.tracks.clear
        for module in ("perception.object_tracks", "adapters.object_follow"):
            clock = patch(module + ".monotonic", side_effect=lambda: self.now)
            clock.start()
            self.addCleanup(clock.stop)
        lamp = Lamp(lambda: self.now)
        with patch("robot_profiles.lamp.ObjectDetector", return_value=detector), \
                patch("perception.face_detection.FaceDetector.latest_target", return_value={"x": .7, "y": .4, "aspect": 4/3}):
            self.runtime = Runtime(lamp_profile(lamp, hardware=HardwareAdapter((), latest_frame=Mock()),
                                                object_model="weights.onnx", starts={
                                                    "scheduler": StartPolicy(), "detect_person": StartPolicy()}))
        self.addCleanup(self.runtime.close)
        self.detector, = self.runtime.launch()
        self.assertEqual(self.detector["arguments"]["name"], "detect_objects")
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        self.update(book(.25))

    def update(self, *boxes, dt=.1):
        self.now += dt
        self.tracks.update(self.now, 1.5, boxes)

    def follow(self, **arguments):
        run = self.runtime.run_behavior("follow_object", {"object": "book", **arguments})
        self.assertEqual(run["status"], "RUNNING", run)
        return run["run_id"]

    def target(self):
        return self.runtime.state()["aim_target"]

    def test_locate_disambiguate_follow_and_brief_occlusion(self):
        self.update(book(.25), book(.75))
        with self.assertNoLogs("runtime.controller", level="ERROR"):
            ambiguous = self.runtime.run_behavior("follow_object", {"object": "book"})
        self.assertEqual(ambiguous["error"]["code"], "BEHAVIOR_FAILED")
        self.assertIn("left or right", ambiguous["message"])
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        located = self.runtime.run_behavior("locate_object", {"object": "book", "side": "left"})["result"]
        follower = self.follow(track_id=located["track_id"])
        self.assertEqual(self.target()["x"], .25)
        self.update(book(.75), book(.255))
        self.assertEqual(self.target()["x"], .25)
        self.update(book(.75))
        self.assertIsNone(self.target())
        self.update(book(.75), book(.31))
        self.assertEqual(self.target()["x"], .31)
        self.assertEqual(self.runtime.resources()["lamp.motion"], {follower: "write"})
        self.update(book(.75), dt=1.1)
        self.assertEqual(self.runtime.get(follower)["result"], {"reason": "target_lost"})
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        self.assertIsNone(self.target())

    def test_two_nearby_books_keep_their_ids_across_reordered_detections(self):
        self.tracks.clear()
        self.update(book(.25), book(.36))
        follower = self.follow(side="right")
        self.update(book(.385), book(.26))
        self.assertEqual(self.target()["x"], .385)
        self.assertEqual(self.runtime.get(follower)["status"], "RUNNING")

    def test_stale_or_ambiguous_identity_never_steers_to_replacement(self):
        follower = self.follow()
        self.update(book(.23), book(.28))
        self.assertEqual(self.runtime.get(follower)["status"], "SUCCESS")
        self.assertIsNone(self.target())
        self.now += 1.1
        with self.assertNoLogs("runtime.controller", level="ERROR"):
            run = self.runtime.run_behavior("locate_object", {"object": "book"})
        self.assertEqual(run["error"]["code"], "BEHAVIOR_FAILED")
        self.assertIn("No fresh", run["message"])

    def test_dance_returns_motion_and_uses_the_current_position(self):
        for ending in ("cancel", "finish"):
            with self.subTest(ending=ending):
                self.update(book(.25))
                follower = self.follow()
                dance = self.runtime.run_behavior("dance_gangnam")
                self.assertEqual(dance["status"], "RUNNING")
                self.update(book(.34))
                self.assertEqual(self.runtime.resources()["lamp.motion"], {dance["run_id"]: "write"})
                self.assertEqual(self.runtime.state()["motion"], "dance_gangnam")
                if ending == "cancel":
                    self.runtime.cancel(dance["run_id"])
                else:
                    for _ in range(int(dance["duration_s"] / .2) + 2):
                        self.update(book(.34), dt=.2)
                        self.runtime.state()
                    self.assertEqual(self.runtime.get(dance["run_id"])["status"], "SUCCESS")
                self.assertEqual(self.target()["x"], .34)
                self.assertEqual(self.runtime.resources()["lamp.motion"], {follower: "write"})
                self.runtime.cancel(follower)

    def test_retarget_resolves_identity_before_replacing_the_old_follow(self):
        follower = self.follow()
        self.update(book(.27), book(.8))
        for arguments in ({"object": "book"}, {"object": "mug"}):
            with self.assertNoLogs("runtime.controller", level="ERROR"):
                failed = self.runtime.run_behavior("follow_object", arguments)
            self.assertEqual(failed["status"], "FAILED")
            self.assertEqual(self.runtime.resources()["lamp.motion"], {follower: "write"})
        self.assertEqual(self.follow(side="left"), follower)
        new = self.follow(side="right")
        self.assertNotEqual(new, follower)
        self.assertEqual(self.runtime.get(follower)["status"], "CANCELED")
        self.assertEqual(self.target()["x"], .8)
        self.runtime.cancel(follower)
        self.assertEqual(self.runtime.resources()["lamp.motion"], {new: "write"})

    def test_reasserting_a_suspended_target_returns_motion_to_the_same_run(self):
        follower = self.follow()
        greet = self.runtime.run_behavior("greet_person")
        self.assertEqual(greet["status"], "RUNNING")
        dance = self.runtime.run_behavior("dance_gangnam")
        self.assertEqual(self.runtime.get(greet["run_id"])["status"], "CANCELED")
        self.assertEqual(self.follow(), follower)
        self.assertEqual(self.runtime.get(dance["run_id"])["status"], "CANCELED")
        self.assertEqual(self.runtime.resources()["lamp.motion"], {follower: "write"})

    def test_new_aim_retires_both_the_dance_and_suspended_follow(self):
        follower = self.follow()
        dance = self.runtime.run_behavior("dance_gangnam")
        with self.assertNoLogs("runtime.controller", level="ERROR"):
            failed = self.runtime.run_behavior("follow_object", {"object": "mug"})
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(self.runtime.resources()["lamp.motion"], {dance["run_id"]: "write"})
        aim = self.runtime.run_behavior("aim_light_at", {"x": .9, "y": .3, "aspect": 1.5})
        self.assertEqual(aim["status"], "RUNNING")
        for old in (dance["run_id"], follower):
            self.assertEqual(self.runtime.get(old)["status"], "CANCELED")
        self.now += aim["duration_s"]
        self.assertFalse(self.runtime.resources()["lamp.motion"])
        self.assertEqual(self.target()["x"], .9)
        self.assertFalse(any(e["kind"] == "returned" for e in self.runtime.activity()["events"]))

    def test_gesture_checks_led_before_borrowing_and_color_can_end_a_light_effect(self):
        follower = self.follow()
        blink = self.runtime.run_behavior("blink")
        denied = self.runtime.run_behavior("greet_person")
        self.assertEqual(denied["error"]["owners"], {"lamp.led": [blink["run_id"]]})
        self.assertEqual(self.runtime.resources()["lamp.motion"], {follower: "write"})
        self.assertEqual(self.runtime.run_behavior("set_light", {"color": "#224466"})["status"], "SUCCESS")
        self.assertEqual(self.runtime.get(blink["run_id"])["status"], "CANCELED")
        greet = self.runtime.run_behavior("greet_person")
        self.assertEqual(greet["status"], "RUNNING")
        self.runtime.cancel(greet["run_id"])
        self.assertEqual(self.runtime.resources()["lamp.motion"], {follower: "write"})

    def test_face_event_cannot_use_the_explicit_greeting_loan(self):
        follower = self.follow()
        with patch("perception.face_detection.FaceDetector.start"), \
                patch("perception.face_detection.FaceDetector.active", return_value=True), \
                patch.dict(self.runtime.profile.bindings["detect_person"].observations,
                           face_alert=Mock(side_effect=[[Observation(monotonic())], []])):
            self.runtime.run_behavior("detect_person")
            self.assertEqual(self.runtime.resources()["lamp.motion"], {follower: "write"})
            failed, = [e for e in self.runtime.activity()["events"]
                       if e["name"] == "greet_person" and e["kind"] == "failed"]
            self.assertEqual((failed["trigger"], failed["blockers"]), ("event", {"lamp.motion": [follower]}))

    def test_follower_ending_while_lent_leaves_dance_in_control(self):
        for ending in ("lost", "cancel", "detector stopped"):
            with self.subTest(ending=ending):
                self.update(book(.25))
                follower = self.follow()
                dance = self.runtime.run_behavior("dance_gangnam")["run_id"]
                if ending == "cancel":
                    self.runtime.cancel(follower)
                elif ending == "detector stopped":
                    self.runtime.cancel(self.detector["run_id"])
                else:
                    self.now += 1.1
                self.assertNotEqual(self.runtime.get(follower)["status"], "RUNNING")
                self.assertEqual(self.runtime.state()["motion"], "dance_gangnam")
                self.assertEqual(self.runtime.resources()["lamp.motion"], {dance: "write"})
                self.runtime.cancel(dance)
                self.assertFalse(self.runtime.resources()["lamp.motion"])
