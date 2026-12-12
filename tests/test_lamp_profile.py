import unittest
from contextlib import contextmanager
from time import monotonic
from unittest.mock import Mock, patch

from adapters.media import HardwareAdapter
from contracts.action_schema import fields
from hardware_sdk import DeviceCapability, MediaDevices
from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from robot_sdk.capabilities.compositions import LIGHT_EFFECTS, pulse
from robot_sdk.capabilities.definitions import Composition, Output
from runtime import Runtime
from runtime.behaviors.definition import Behavior
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS, CAMERA, LIGHT, MOTION
from runtime.resources import Access


class LampProfileTest(unittest.TestCase):
    def test_parameterized_lamp_behaviors_publish_runnable_form_examples(self):
        with patch("robot_profiles.lamp.ObjectDetector"):
            profile = lamp_profile(object_model="test.onnx")
        entries = profile.action_catalog()["run_behavior"]["behaviors"]

        def starter(schema):
            if "anyOf" in schema:
                return starter(schema["anyOf"][0])
            if schema["type"] == "object":
                return {key: value for key, child in schema["properties"].items()
                        if (value := starter(child)) is not None}
            return next(iter(schema.get("examples", [])), None)

        for name, entry in entries.items():
            if entry["parameters"].get("properties") or entry["parameters"].get("anyOf"):
                with self.subTest(name=name):
                    args = starter(entry["parameters"])
                    self.assertTrue(args)
                    profile.resolve(name, args)
        point, nudge = entries["aim_light_at"]["parameters"]["anyOf"]
        self.assertEqual(starter(point), {"x": .5, "y": .5, "aspect": 1.333})
        self.assertEqual(starter(nudge), {"direction": "right"})

    def test_capabilities_from_a_generator_share_one_driver_session(self):
        events = []

        @contextmanager
        def open_sensor():
            events.append("open")
            try:
                yield
            finally:
                events.append("close")

        sensor = (DeviceCapability(name, resource, name, fields({}), Mock(), open_sensor)
                  for name, resource in (("image", "sensor.rgb"), ("depth", "sensor.depth")))
        repertoire = {"depth": Behavior("depth", requires={"sensor.depth": Access.WRITE})}
        runtime = Runtime(lamp_profile(hardware=sensor, repertoire=repertoire))
        self.addCleanup(runtime.close)
        self.assertEqual(events, ["open"])
        self.assertEqual(runtime.actions["run_behavior"]["behaviors"]["depth"]["claims"], {"sensor.depth": "write"})
        runtime.close()
        self.assertEqual(events, ["open", "close"])

    def setUp(self):
        for method in ("hardware_sdk.camera.Camera.open", "hardware_sdk.audio.AudioEndpoint.open"):
            patcher = patch(method, autospec=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_both_sdk_bindings_use_the_same_resource_inventory_for_admission(self):
        probe = DeviceCapability("calibrate_joints", "lamp.motion", "Calibrate joints.", fields({}), Mock())
        repertoire = {**BUILTIN_BEHAVIORS, "calibrate_joints": Behavior("calibrate_joints", requires=MOTION)}
        profile = lamp_profile(Lamp(lambda: 0), hardware=[probe], repertoire=repertoire)
        self.assertEqual(profile.resources, ("lamp.motion", "lamp.led"))
        runtime = Runtime(profile)
        self.addCleanup(runtime.close)
        nod = runtime.run_behavior("nod")
        denied = runtime.run_behavior("calibrate_joints")
        self.assertEqual(denied["error"], {"code": "RESOURCE_BUSY", "owners": {"lamp.motion": [nod["run_id"]]}})
        probe.launch.assert_not_called()

    def test_sdk_and_profile_share_the_lamps_light_effect_definitions(self):
        effect = Composition("glow", {Output.LIGHT: pulse})
        with patch.dict(LIGHT_EFFECTS, glow=effect):
            lamp = Lamp(lambda: 0)
        profile = lamp_profile(lamp, repertoire={"glow": Behavior("glow", requires=LIGHT)})
        runtime = Runtime(profile)
        sdk = lamp.capabilities["glow"]
        exposed = runtime.actions["run_behavior"]["behaviors"]["glow"]
        self.assertEqual(exposed["parameters"], sdk.parameters)
        self.assertEqual(exposed["claims"], {"lamp.led": "write"})
        single = lamp.execute("glow", {})
        run = runtime.run_behavior("glow")
        self.assertEqual(run["duration_s"], single["duration_s"])
        self.assertEqual(run["status"], "RUNNING")
        self.assertNotIn("glow", lamp_profile().behaviors)

    def mock_devices(self):
        for name in ("capture_frame", "record_audio", "speak"):
            patcher = patch.object(MediaDevices, name)
            self.addCleanup(patcher.stop)
            patcher.start().return_value.duration_s = None
        return MediaDevices()

    def test_reusable_behavior_is_offered_only_on_a_robot_with_its_capability(self):
        devices = self.mock_devices()
        hello = Behavior("speak", requires={"audio.output": Access.WRITE}, arguments={"text": "Hello!"})
        repertoire = {"peek": Behavior("capture_frame", requires=CAMERA), "hello": hello}
        equipped = Runtime(lamp_profile(hardware=devices, repertoire=repertoire))
        unequipped = Runtime(lamp_profile(hardware=MediaDevices(camera=None), repertoire=repertoire))
        self.addCleanup(unequipped.close)
        entries = equipped.actions["run_behavior"]["behaviors"]
        self.assertEqual(entries["peek"]["claims"], {"camera.rgb": "read"})
        self.assertNotIn("peek", unequipped.actions["run_behavior"]["behaviors"])
        run = equipped.run_behavior("peek")
        self.assertEqual(run["claims"], entries["peek"]["claims"])
        devices.capture_frame.assert_called_once_with()
        spoken = equipped.run_behavior("hello")
        self.assertEqual(spoken["claims"], {"audio.output": "write"})
        devices.speak.assert_called_once_with(text="Hello!")
        equipped.close()

    def test_invalid_behavior_arguments_fail_during_discovery(self):
        with self.assertRaisesRegex(ValueError, r"run_behavior\.hello.*text"):
            Runtime(lamp_profile(repertoire={"hello": Behavior("speak", requires={"audio.output": Access.WRITE}, arguments={})}))

    def test_gangnam_sync_uses_speaker_clock_and_cancels_every_output(self):
        now = 10
        devices = MediaDevices()
        audio = Mock(duration_s=5.18636, playback_elapsed_s=0.04)
        def launch(path):
            nonlocal now
            now += 0.21  # Opening this speaker takes time.
            return audio

        with patch.object(MediaDevices, "play_clip", side_effect=launch) as play:
            runtime = Runtime(lamp_profile(Lamp(lambda: now), hardware=devices))
        self.addCleanup(runtime.close)
        self.assertNotIn("play_clip", runtime.profile.behaviors)
        run = runtime.run_behavior("dance_gangnam")
        claims = {"lamp.motion": "write", "lamp.led": "write", "audio.output": "write"}
        self.assertEqual(run["claims"], claims)
        self.assertEqual(runtime.actions["run_behavior"]["behaviors"]["dance_gangnam"]["claims"], claims)
        now += 1.55 - audio.playback_elapsed_s
        self.assertAlmostEqual(runtime.state()["led"]["brightness"], 1)
        self.assertEqual(runtime.run_behavior("speak", {"text": "hello"})["error"]["owners"],
                         {"audio.output": [run["run_id"]]})
        runtime.execute("stop", {})
        play.assert_called_once()
        audio.cancel.assert_called_once()
        self.assertEqual(runtime.get(run["run_id"])["status"], "CANCELED")
        frozen = runtime.state()
        now += 20
        self.assertEqual(frozen, runtime.state())
        self.assertFalse(any(runtime.resources().values()))

    def test_gangnam_admission_audio_failure_and_delayed_audio_completion(self):
        now = 0
        audio = Mock(duration_s=5.2, playback_elapsed_s=0)
        with patch.object(MediaDevices, "play_clip", return_value=audio) as play:
            runtime = Runtime(lamp_profile(Lamp(lambda: now)))
        args = {"name": "dance_gangnam"}
        pulse = runtime.run_behavior("pulse", {"cycles": 1})
        self.assertEqual(runtime.execute("run_behavior", args)["error"]["owners"],
                         {"lamp.led": [pulse["run_id"]]})
        play.assert_not_called()
        runtime.cancel(pulse["run_id"])
        with self.assertLogs("runtime.controller", level="ERROR"):
            play.side_effect = FileNotFoundError("missing clip")
            self.assertEqual(runtime.execute("run_behavior", args)["status"], "FAILED")
        self.assertFalse(any(runtime.resources().values()))
        play.side_effect = None
        run = runtime.execute("run_behavior", args)
        audio.active.side_effect = RuntimeError("speaker disconnected")
        with self.assertLogs("runtime.controller", level="ERROR"):
            self.assertEqual(runtime.get(run["run_id"])["status"], "FAILED")
        self.assertIsNone(runtime.state()["motion"])
        self.assertIsNone(runtime.state()["light_effect"])
        audio.cancel.assert_called_once()
        audio.active.side_effect = None
        audio.duration_s = None
        run = runtime.execute("run_behavior", args)
        self.assertIsNone(run["duration_s"])
        now = 6
        self.assertIsNone(runtime.state()["motion"])
        self.assertEqual(runtime.resources()["audio.output"], {run["run_id"]: "write"})
        audio.active.return_value = False
        self.assertEqual(runtime.get(run["run_id"])["status"], "SUCCESS")
        self.assertFalse(any(runtime.resources().values()))

    def test_default_and_partial_profiles_publish_only_configured_capabilities(self):
        runtime = Runtime(lamp_profile())
        self.assertEqual(set(runtime.resources()),
                         {"lamp.motion", "lamp.led", "camera.rgb", "audio.input", "audio.output"})
        for action, resource in (("record_audio", "audio.input"),
                                 ("speak", "audio.output")):
            self.assertEqual(runtime.actions["run_behavior"]["behaviors"][action]["claims"], {resource: "write"})
        camera_only = Runtime(lamp_profile(hardware=MediaDevices(microphone=None, speaker=None)))
        self.assertEqual(camera_only.profile.startup_behaviors, (("scheduler", {}), ("detect_person", {})))
        for action in ("capture_frame", "detect_person"):
            self.assertEqual(camera_only.actions["run_behavior"]["behaviors"][action]["claims"], {"camera.rgb": "read"})
        self.assertEqual(camera_only.actions["run_behavior"]["behaviors"]["dance_gangnam"]["borrow"], {})
        self.assertEqual(set(camera_only.resources()), {"lamp.motion", "lamp.led", "camera.rgb"})
        self.assertEqual(runtime.profile.behaviors.keys() - camera_only.profile.behaviors.keys(), {"record_audio", "speak", "voice_session"})

    def test_single_dance_works_with_all_declared_peers_missing(self):
        runtime = Runtime(lamp_profile(hardware=None, repertoire={"dance_gangnam": BUILTIN_BEHAVIORS["dance_gangnam"]}))
        self.addCleanup(runtime.close)
        entry = runtime.actions["run_behavior"]["behaviors"]["dance_gangnam"]
        self.assertEqual((entry["borrow"], entry["replace"], entry["cancel_existing"]), ({}, {}, True))
        first = runtime.run_behavior("dance_gangnam")
        again = runtime.run_behavior("dance_gangnam")
        self.assertEqual(again["status"], "RUNNING")
        self.assertEqual(runtime.get(first["run_id"])["status"], "CANCELED")

    def test_missing_either_audio_endpoint_removes_voice_from_discovery_startup_and_invocation(self):
        for microphone, speaker in ((None, "default"), ("default", None), (None, None)):
            with self.subTest(microphone=microphone, speaker=speaker):
                runtime = Runtime(lamp_profile(hardware=MediaDevices(camera=None, microphone=microphone, speaker=speaker)))
                self.addCleanup(runtime.close)
                catalog = runtime.actions["run_behavior"]
                self.assertNotIn("voice_session", catalog["behaviors"])
                self.assertNotIn("voice_session", catalog["parameters"]["properties"]["name"]["enum"])
                self.assertNotIn(("voice_session", {}), runtime.profile.startup_behaviors)
                with self.assertRaises(ValueError):
                    runtime.run_behavior("voice_session")
                self.assertEqual("record_audio" in catalog["behaviors"], microphone is not None)
                self.assertEqual("speak" in catalog["behaviors"], speaker is not None)
                dance = catalog["behaviors"]["dance_gangnam"]
                self.assertEqual(dance["requires"], {"lamp.motion": "write", "lamp.led": "write"})
                self.assertEqual(dance["borrow"], {})

    def test_audio_resources_alone_do_not_supply_the_duplex_operation(self):
        devices = MediaDevices(camera=None)
        direct = lamp_profile(hardware=tuple(devices))
        self.assertIn("audio.input", direct.resources)
        self.assertIn("audio.output", direct.resources)
        self.assertNotIn("voice_session", direct.behaviors)
        factory = Mock()
        streams = HardwareAdapter((), voice_audio=factory)
        profile = lamp_profile(hardware=streams, repertoire={"voice_session": BUILTIN_BEHAVIORS["voice_session"]})
        runtime = Runtime(profile)
        self.addCleanup(runtime.close)
        self.assertEqual(set(profile.behaviors), {"voice_session"})
        self.assertEqual(profile.startup_behaviors, (("voice_session", {}),))
        entry = runtime.actions["run_behavior"]["behaviors"]["voice_session"]
        self.assertTrue(entry["continuous"])
        self.assertEqual(entry["handles"], ["face_alert"])
        factory.assert_not_called()
        with patch("voice_harness.session.LiveWorker") as worker:
            run = runtime.run_behavior("voice_session")
            self.assertEqual(run["claims"], {"audio.input": "write", "audio.output": "write"})
            factory.assert_called_once_with()
            tools = worker.call_args.args[1]
            self.assertEqual(tools.definitions, {})
            runtime.cancel(run["run_id"])

    def test_capture_ownership_results_and_independent_cancellation(self):
        devices = self.mock_devices()
        frame = devices.capture_frame.return_value
        frame.active.return_value = True
        frame.result = {"mime_type": "image/png", "data_base64": "AQ=="}
        runtime = Runtime(lamp_profile(hardware=devices))
        image = object()
        devices._camera.latest = (monotonic(), image)
        capture = runtime.run_behavior("capture_frame")
        self.assertIsNone(capture["duration_s"])
        conflict = runtime.run_behavior("capture_frame")
        self.assertEqual(conflict["error"]["owners"], {"camera.rgb": [capture["run_id"]]})
        devices.capture_frame.assert_called_once_with(frame=image)
        speech = runtime.run_behavior("speak", {"text": "Hi"})
        devices.speak.assert_called_once_with(text="Hi")
        self.assertEqual(runtime.cancel(speech["run_id"])["status"], "CANCELED")
        devices.speak.return_value.cancel.assert_called_once()
        frame.cancel.assert_not_called()
        frame.active.return_value = False
        done = runtime.get(capture["run_id"])
        self.assertEqual((done["status"], done["result"]), ("SUCCESS", frame.result))
        self.assertNotIn("result", runtime.state())
        self.assertEqual(runtime.resources()["camera.rgb"], {})

    def test_failed_recording_can_retry_and_shutdown_releases_device(self):
        devices = self.mock_devices()
        recording = devices.record_audio.return_value
        recording.duration_s = 1
        recording.active.side_effect = RuntimeError("mic unplugged")
        runtime = Runtime(lamp_profile(hardware=devices))
        run = runtime.run_behavior("record_audio", {"duration_s": 1})
        self.assertEqual(run["duration_s"], 1)
        with self.assertLogs("runtime.controller", level="ERROR"):
            failed = runtime.get(run["run_id"])
        self.assertEqual(failed["error"], {"code": "EXECUTION_FAILED", "message": "mic unplugged"})
        recording.cancel.assert_called_once()
        recording.active.side_effect = None
        retry = runtime.run_behavior("record_audio", {"duration_s": 1})
        self.assertEqual(retry["status"], "RUNNING")
        runtime.close()
        self.assertEqual(runtime.get(retry["run_id"])["status"], "CANCELED")
        self.assertEqual(recording.cancel.call_count, 2)
        self.assertFalse(runtime.resources()["audio.input"])
        with self.assertRaisesRegex(ValueError, "closed"):
            runtime.run_behavior("record_audio", {"duration_s": 1})

    def test_replacement_camera_and_additional_sensor_use_the_same_runtime_binding(self):
        frame = Mock(duration_s=None, result={"frame": 1})
        frame.active.return_value = False
        capture = DeviceCapability("capture_frame", "camera.rgb", "Get a frame.", fields({}),
                                   Mock(return_value=frame))
        scan = DeviceCapability("scan", "lidar.range", "Get ranges.", fields({}),
                                Mock(return_value=Mock(duration_s=0.25)))
        hardware = [*MediaDevices(camera=None), capture, scan]
        repertoire = {**BUILTIN_BEHAVIORS, "peek": Behavior("capture_frame", requires=CAMERA),
                      "scan": Behavior("scan", requires={"lidar.range": Access.WRITE})}
        runtime = Runtime(lamp_profile(hardware=hardware, repertoire=repertoire))
        self.addCleanup(runtime.close)
        # This driver supports an unchecked peek but cannot enforce the built-in capture contract.
        self.assertNotIn("capture_frame", runtime.profile.behaviors)
        peek = runtime.run_behavior("peek")
        sweep = runtime.run_behavior("scan")
        self.assertEqual(runtime.get(peek["run_id"])["result"], {"frame": 1})
        self.assertEqual(peek["claims"], {"camera.rgb": "write"})
        self.assertEqual(sweep["duration_s"], 0.25)
        self.assertEqual(runtime.resources()["lidar.range"], {sweep["run_id"]: "write"})
        self.assertIn("speak", runtime.profile.behaviors)
        capture.launch.assert_called_once_with()
        scan.launch.assert_called_once_with()

    def test_two_drivers_cannot_silently_replace_the_same_capability(self):
        with self.assertRaisesRegex(ValueError, "Duplicate capability.*capture_frame"):
            lamp_profile(hardware=[*MediaDevices(), *MediaDevices()])
