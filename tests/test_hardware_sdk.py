import base64
from ctypes.util import find_library
from io import BytesIO
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

import cv2
import numpy as np
import sounddevice as sd

from hardware_sdk import MediaDevices
from hardware_sdk.camera import Camera
from hardware_sdk.speech import synthesize
from robot_profiles.lamp import lamp_profile
from runtime import Runtime


class MediaSDKTest(unittest.TestCase):
    def test_sdk_capture_rejects_a_stale_frame_that_perception_can_still_read(self):
        devices = MediaDevices()
        camera = devices._camera
        image = np.zeros((2, 2, 3), np.uint8)
        camera.latest = (1.0, image)
        with patch("hardware_sdk.camera.monotonic", return_value=1.25):
            self.assertIs(devices.latest_camera_frame()[1], image)
            with self.assertRaisesRegex(RuntimeError, "200 ms"):
                devices.capture_frame()

    def test_capture_traces_the_age_and_outcome_for_the_exact_frame_it_encodes(self):
        devices = MediaDevices(microphone=None, speaker=None)
        camera = devices._camera
        frame = np.full((3, 4, 3), 57, dtype=np.uint8)
        with patch.object(camera, "open"):
            runtime = Runtime(lamp_profile(hardware=devices))
        self.addCleanup(runtime.close)
        for age_ms, passed in [(None, False), (3200, False), (200.001, False), (200, True), (0, True)]:
            with self.subTest(age_ms=age_ms):
                camera.latest = None if age_ms is None else (0.0, frame)
                with patch("hardware_sdk.camera.monotonic", return_value=(age_ms or 0) / 1000), \
                        patch.object(camera, "latest_frame", side_effect=AssertionError("frame read twice")), \
                        patch("hardware_sdk.camera.cv2.imencode", wraps=cv2.imencode) as encode:
                    run = runtime.run_behavior("capture_frame")
                events = [e for e in runtime.activity()["events"] if e["run_id"] == run["run_id"]]
                self.assertEqual([e["kind"] for e in events],
                                 ["requested", "admitted", "precondition", "success" if passed else "failed"])
                check = events[2]
                self.assertEqual((check["condition"], check["limit"], check["passed"]),
                                 ("max_frame_age_ms", 200, passed))
                if age_ms is None:
                    self.assertIsNone(check["frame_age_ms"])
                else:
                    self.assertAlmostEqual(check["frame_age_ms"], age_ms)
                if passed:
                    encode.assert_called_once()
                    self.assertTrue(np.all(encode.call_args.args[1] == 57))
                else:
                    encode.assert_not_called()
                    self.assertEqual(run["error"]["code"], "PRECONDITION_FAILED")
                self.assertFalse(runtime.resources()["camera.rgb"])

    def test_camera_opens_once_and_multiple_actions_return_latest_png(self):
        devices = MediaDevices(microphone=None, speaker=None)
        camera = Mock()
        color = [32]
        def read():
            sleep(.005)
            return True, np.full((48, 64, 3), color[0], dtype=np.uint8)
        camera.retrieve.side_effect = read
        camera.read.side_effect = read
        with patch("hardware_sdk.camera.cv2.VideoCapture", return_value=camera) as open_camera:
            open_camera.waitAny.return_value = (True, [0])
            runtime = Runtime(lamp_profile(hardware=devices))
            try:
                def snapshot():
                    run = runtime.run_behavior("capture_frame")
                    self.assertEqual(run["status"], "SUCCESS")
                    png = np.frombuffer(base64.b64decode(run["result"]["data_base64"]), dtype=np.uint8)
                    return cv2.imdecode(png, cv2.IMREAD_COLOR)
                self.assertEqual(snapshot()[0, 0, 0], 32)
                color[0] = 64
                deadline = monotonic() + 1
                while snapshot()[0, 0, 0] != 64:
                    self.assertLess(monotonic(), deadline)
                open_camera.assert_called_once()
            finally:
                runtime.close()
        camera.release.assert_called_once()

    def test_windows_camera_uses_a_numeric_index_and_reads_frames(self):
        frame = np.zeros((2, 2, 3), np.uint8)
        camera = Camera("1")
        with patch("hardware_sdk.camera.sys.platform", "win32"), \
                patch("hardware_sdk.camera.cv2.VideoCapture") as open_camera:
            capture = open_camera.return_value
            capture.read.return_value = (True, frame)
            with camera.open():
                self.assertIs(camera.latest_frame()[1], frame)
            open_camera.assert_called_once_with(1, cv2.CAP_DSHOW)
            open_camera.waitAny.assert_not_called()
            capture.release.assert_called_once()

    def test_microphone_discards_idle_samples_and_cancel_keeps_stream_open(self):
        devices = MediaDevices(camera=None, speaker=None)
        with patch("sounddevice.RawInputStream") as open_input:
            runtime = Runtime(lamp_profile(hardware=devices))
            try:
                callback = open_input.call_args.kwargs["callback"]
                callback(bytes(3200), 1600, None, None)
                run = runtime.run_behavior("record_audio", {"duration_s": .1})
                self.assertEqual(runtime.get(run["run_id"])["status"], "RUNNING")
                runtime.cancel(run["run_id"])
                run = runtime.run_behavior("record_audio", {"duration_s": .1})
                data = b"\x01\x00" * 1600
                callback(data, 1600, None, None)
                result = runtime.get(run["run_id"])["result"]
                with wave.open(BytesIO(base64.b64decode(result["data_base64"]))) as clip:
                    self.assertEqual(clip.getframerate(), 16000)
                    self.assertEqual(clip.readframes(1600), data)
                open_input.return_value.start.assert_called_once()
            finally:
                runtime.close()
        open_input.return_value.close.assert_called_once()

    def test_speaker_is_shared_by_speech_and_clip_and_drains_before_completion(self):
        devices = MediaDevices(camera=None, microphone=None)
        stop = Event()
        timing = SimpleNamespace(outputBufferDacTime=0.01, currentTime=0)
        with patch("sounddevice.OutputStream") as output, TemporaryDirectory() as directory:
            with devices.open():
                render = output.call_args.kwargs["callback"]
                heard = Event()
                def callback():
                    while not stop.wait(.005):
                        samples = np.empty((441, 1), dtype=np.float32)
                        render(samples, 441, timing, None)
                        if np.any(samples):
                            heard.set()
                thread = Thread(target=callback)
                thread.start()
                try:
                    path = Path(directory) / "music.wav"
                    with wave.open(str(path), "wb") as clip:
                        clip.setparams((1, 2, 44100, 0, "NONE", "NONE"))
                        clip.writeframes(b"\x01\x00" * 2205)
                    play = devices.play_clip(path)
                    self.assertAlmostEqual(play.duration_s, .05)
                    self.assertTrue(play.active())
                    deadline = monotonic() + 2
                    while play.active():
                        self.assertLess(monotonic(), deadline)
                        sleep(.005)
                    self.assertTrue(heard.is_set())
                    with patch("hardware_sdk.media.synthesize",
                               side_effect=lambda text, destination: copyfile(path, destination)) as tts:
                        speech = devices.speak("Hello, lamp!")
                    tts.assert_called_once_with("Hello, lamp!", unittest.mock.ANY)
                    self.assertAlmostEqual(speech.duration_s, .05)
                    speech.cancel()
                    self.assertFalse(speech.active())
                    output.assert_called_once()
                    output.return_value.start.assert_called_once()
                finally:
                    stop.set()
                    thread.join()
            output.return_value.close.assert_called_once()

    @unittest.skipUnless(sys.platform.startswith("linux") and find_library("flite") and
                         find_library("flite_cmu_us_kal"), "Requires the optional Linux Flite voice libraries")
    def test_local_synthesis_writes_a_nonempty_speech_wave(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            synthesize("Hello, lamp!", path)
            with wave.open(str(path), "rb") as clip:
                self.assertEqual(clip.getcomptype(), "NONE")
                self.assertGreater(clip.getnframes(), 0)
                self.assertTrue(any(clip.readframes(clip.getnframes())))

    def test_unavailable_device_does_not_block_robot_and_reports_failed_run(self):
        devices = MediaDevices(camera=None, speaker=None)
        with patch("sounddevice.RawInputStream", side_effect=sd.PortAudioError("unplugged")), \
                self.assertLogs("runtime.controller", level="WARNING") as logs:
            runtime = Runtime(lamp_profile(hardware=devices))
            self.addCleanup(runtime.close)
            run = runtime.run_behavior("record_audio", {"duration_s": .1})
        self.assertIn("audio.input unavailable at startup", logs.output[0])
        self.assertEqual(run["error"]["code"], "EXECUTION_FAILED")
        self.assertFalse(runtime.resources()["audio.input"])
        self.assertEqual(runtime.run_behavior("set_light", {"brightness": .5})["status"], "SUCCESS")

    def test_invalid_arguments_do_not_start_operations(self):
        devices = MediaDevices()
        for text in (" ", "x" * 501, "a\0b"):
            with self.assertRaises(ValueError):
                devices.speak(text)
        with self.assertRaises(ValueError):
            devices.record_audio(0)
