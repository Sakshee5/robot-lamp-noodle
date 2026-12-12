from threading import Event
from time import monotonic, sleep, time
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from adapters.media import HardwareAdapter
from hardware_sdk import MediaDevices
from perception.face_detection import Encounter, FaceClassifier, FaceDetector
from robot_profiles.lamp import lamp_profile
from runtime import Runtime


class EncounterTest(TestCase):
    def setUp(self):
        self.encounter = Encounter()

    def samples(self, start, end, *, frontal=False, present=False):
        return [tick for tick in range(start, end + 1)
                if self.encounter.observe(tick / 4, frontal, present)]

    def test_dwell_one_alert_and_profile_turns(self):
        self.assertEqual(self.samples(0, 1, frontal=True), [])
        self.samples(2, 2)
        self.assertEqual(self.samples(3, 163, frontal=True), [5])
        self.samples(164, 190, present=True)
        self.samples(191, 199)
        self.assertEqual(self.samples(200, 205, frontal=True), [])
        self.samples(206, 218)
        self.assertEqual(self.samples(219, 225, frontal=True), [221])

    def test_return_after_three_seconds_absent_raises_another_alert(self):
        self.assertEqual(self.samples(0, 4, frontal=True), [2])
        self.samples(5, 17)  # Three seconds between the first and last empty samples.
        self.assertEqual(self.samples(18, 40, frontal=True), [20])

    def test_duplicate_old_or_missing_frames_do_not_prove_dwell_or_departure(self):
        self.samples(0, 1, frontal=True)
        self.assertFalse(self.encounter.observe(.25, True, True))
        self.assertFalse(self.encounter.observe(.1, False, False))
        self.assertEqual(self.samples(80, 84, frontal=True), [82])
        self.samples(85, 86)
        self.samples(230, 231)
        self.assertEqual(self.samples(232, 238, frontal=True), [])

    def test_bundled_cascades_load_and_blank_frame_has_no_face(self):
        classifier = FaceClassifier()
        self.assertEqual(classifier.classify(np.zeros((480, 640, 3), np.uint8), True), ([], False))
        with patch.object(classifier, "frontal") as frontal, patch.object(classifier, "profile") as profile:
            frontal.detectMultiScale.return_value = []
            profile.detectMultiScale.side_effect = [[], [(1, 2, 30, 30)]]
            self.assertEqual(classifier.classify(np.zeros((80, 60, 3), np.uint8), True), ([], True))

    def test_scored_and_unscored_face_selection(self):
        frame = np.zeros((80, 60, 3), np.uint8)
        classifier = FaceClassifier()
        boxes = [(5, 10, 20, 30)]
        scored = boxes, [25], [3.75]
        with patch.object(classifier, "frontal") as frontal, patch.object(classifier, "profile") as profile:
            frontal.detectMultiScale.return_value = boxes
            with self.assertNoLogs("perception.face_detection", level="WARNING"):
                target = classifier.face_target(frame)
            frontal.detectMultiScale3.assert_not_called()
            frontal.detectMultiScale3.return_value = scored
            with self.assertLogs("perception.face_detection", level="DEBUG") as logs:
                self.assertEqual(classifier.face_target(frame), target)
            self.assertIn("locate_face | frontal=1 profile=skipped cascade weights=[3.75]", logs.output[0])
            profile.detectMultiScale3.assert_not_called()
            empty = (), (), ()
            frontal.detectMultiScale3.return_value = empty
            profile.detectMultiScale3.side_effect = [empty, scored]
            weights = []
            self.assertEqual(classifier.classify(frame, True, weights), ([], True))
            self.assertEqual(weights, [3.75])


class DetectorRunTest(TestCase):
    def test_debug_samples_and_immediate_encounter_transitions(self):
        timestamps = [0., .25, .5, .5, 1., 2., 3., 4., 5.]
        times = iter(timestamps)

        def read():
            timestamp = next(times)
            if timestamp == timestamps[-1]:
                detector.stop.set()
            return timestamp, timestamp

        def classify(timestamp, check_profile, weights):
            if timestamp < 1.:
                if weights is not None:
                    weights.append(2.5)
                return [{"x": .5, "y": .5, "aspect": 1}], True
            return [], check_profile and timestamp == 1.

        detector = FaceDetector(read)
        detector.sample_interval_s = 0
        classifier = Mock()
        classifier.classify.side_effect = classify
        with self.assertLogs("perception.face_detection", level="DEBUG") as logs:
            detector._sample(classifier)
        self.assertIsNone(detector.error)
        self.assertEqual(list(detector.drain_alert_times()), [.5])
        self.assertEqual(classifier.classify.call_count, len(set(timestamps)))
        messages = [record.getMessage() for record in logs.records]
        self.assertEqual(len(messages), 8)  # Six periodic samples and two transitions.
        self.assertIn("frontal dwell 0.0/0.5s", messages[0])
        self.assertIn("face_alert emitted", messages[1])
        self.assertIn("profile=detected", messages[2])
        self.assertIn("absent 1.0/3s to re-arm", messages[4])
        self.assertIn("ready for a new encounter", messages[-2])
        self.assertIn("waiting for frontal face", messages[-1])

    def test_latest_target_expires_and_clears_on_close(self):
        detector = FaceDetector(lambda: None)
        target = {"x": .75, "y": .25, "aspect": 4/3}
        detector.face_sample = (10, target)
        with patch("perception.face_detection.monotonic", return_value=10.2):
            self.assertEqual(detector.latest_target(1.0), target)
        with patch("perception.face_detection.monotonic", return_value=12):
            self.assertIsNone(detector.latest_target(1.0))
        detector.close()
        self.assertIsNone(detector.face_sample)

    def test_greeting_rejects_empty_ambiguous_and_expired_samples_before_admission(self):
        face = {"x": .75, "y": .25, "aspect": 4/3}
        def read():
            detector.stop.set()  # Sample one frame synchronously.
            return 10, None

        detector = FaceDetector(read)
        with patch("robot_profiles.lamp.FaceDetector", return_value=detector):
            runtime = Runtime(lamp_profile(hardware=HardwareAdapter((), latest_frame=read)))
        self.addCleanup(runtime.close)
        for faces, now in [([], 10), ([face, {**face, "x": .25}], 10), ([face], 11.01)]:
            with self.subTest(faces=len(faces), now=now), patch("perception.face_detection.monotonic", return_value=now):
                detector.face_sample = (9.9, face)
                detector.stop.clear()
                classifier = Mock()
                classifier.classify.return_value = (faces, bool(faces))
                detector._sample(classifier)
                self.assertIsNone(detector.error)
                run = runtime.run_behavior("greet_person")
                self.assertEqual(run["error"]["code"], "PRECONDITION_FAILED")
                events = runtime.activity()["events"]
                self.assertEqual([e["kind"] for e in events if e["run_id"] == run["run_id"]],
                                 ["requested", "precondition", "failed"])
                self.assertIsNone(runtime.state()["motion"])
                self.assertIsNone(runtime.state()["light_effect"])

    def test_final_observations_are_traced_with_frame_times_before_cancellation(self):
        devices = MediaDevices(microphone=None, speaker=None)
        frame_time, wall_time = monotonic(), time()

        def finish_sampling(detector, classifier):
            # The last inference finishes while cancel() is joining the worker.
            if detector.stop.wait(3):
                detector.pending_alerts.extend([frame_time - 40, frame_time])

        with patch("hardware_sdk.camera.Camera.open"), patch.object(devices, "latest_camera_frame"), \
                patch.object(FaceDetector, "_sample", finish_sampling):
            runtime = Runtime(lamp_profile(hardware=devices))
            self.addCleanup(runtime.close)
            run = runtime.run_behavior("detect_person")
            cursor = runtime.activity()["sequence"]
            runtime.cancel(run["run_id"])
            events = runtime.activity(cursor)["events"]
            self.assertEqual([event["kind"] for event in events], ["face_alert", "face_alert", "canceled"])
            self.assertAlmostEqual(events[0]["timestamp"], wall_time - 40, delta=.1)
            self.assertAlmostEqual(events[1]["timestamp"], wall_time, delta=.1)
            self.assertTrue(all(event["run_id"] == run["run_id"] for event in events))

    def test_camera_failure_releases_read_claim_and_detector_can_restart(self):
        devices = MediaDevices(microphone=None, speaker=None)
        missing = Event()
        frame = np.zeros((24, 32, 3), np.uint8)

        def read():
            if missing.is_set():
                raise RuntimeError("camera disconnected")
            return monotonic(), frame

        with patch("hardware_sdk.camera.Camera.open"), patch.object(devices, "latest_camera_frame", read):
            runtime = Runtime(lamp_profile(hardware=devices))
            self.addCleanup(runtime.close)
            run = runtime.run_behavior("detect_person")
            self.assertEqual(run["status"], "RUNNING")
            missing.set()
            deadline = monotonic() + 3
            with self.assertLogs("runtime.controller", level="ERROR"):
                while run["status"] == "RUNNING" and monotonic() < deadline:
                    sleep(.01)
                    run = runtime.get(run["run_id"])
            self.assertEqual(run["error"], {"code": "EXECUTION_FAILED", "message": "camera disconnected"})
            self.assertFalse(runtime.resources()["camera.rgb"])
            missing.clear()
            self.assertEqual(runtime.run_behavior("detect_person")["status"], "RUNNING")
            runtime.execute("stop", {})
            self.assertFalse(runtime.resources()["camera.rgb"])
