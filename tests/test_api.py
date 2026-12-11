import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from time import monotonic, time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from api.server import RuntimeServer
from api.viewer_model import ViewerModel
from hardware_sdk import MediaDevices
from perception.face_detection import FaceDetector
from robot_sdk import Lamp
from robot_profiles.lamp import lamp_profile, lamp_viewer_model
from runtime import Runtime


class ApiTest(unittest.TestCase):
    def test_server_setup_failure_closes_supplied_runtime(self):
        runtime = Mock(spec=Runtime)
        with patch("socket.socket", side_effect=OSError("no socket")), \
                self.assertRaisesRegex(OSError, "no socket"):
            RuntimeServer(("127.0.0.1", 0), runtime, lamp_viewer_model())
        runtime.close.assert_called_once_with()

    @classmethod
    def setUpClass(cls):
        # Keep sub-second gestures active regardless of HTTP test scheduling.
        with patch.object(MediaDevices, "play_clip") as cls.play_clip, \
                patch.object(MediaDevices, "capture_frame") as cls.capture_frame, \
                patch("hardware_sdk.camera.Camera.open", autospec=True), \
                patch("hardware_sdk.audio.AudioEndpoint.open", autospec=True):
            cls.devices = MediaDevices()
            cls.detector = FaceDetector(cls.devices.latest_camera_frame)
            with patch("robot_profiles.lamp.FaceDetector", return_value=cls.detector):
                profile = lamp_profile(Lamp(lambda: 0.0), hardware=cls.devices)
        cls.server = RuntimeServer(("127.0.0.1", 0), Runtime(profile), lamp_viewer_model())
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def request(self, path, data=None, media="application/json"):
        return urlopen(Request(self.url + path, data=data, headers={"Content-Type": media}), timeout=3)

    def action(self, action, **arguments):
        with self.request("/api/v1/actions/" + action, json.dumps(arguments).encode()) as response:
            return json.load(response)

    def test_acknowledge_is_discoverable_and_can_run_alongside_blink(self):
        self.addCleanup(self.action, "stop")
        with self.request("/api/v1/actions") as response:
            behavior = next(tool for tool in json.load(response) if tool["name"] == "run_behavior")
        self.assertIn("acknowledge", behavior["parameters"]["properties"]["name"]["enum"])
        self.assertEqual(behavior["behaviors"]["acknowledge"]["claims"], {"lamp.motion": "write"})
        blink = self.action("run_behavior", name="blink", arguments={"cycles": 1})
        nods = self.action("run_behavior", name="acknowledge")
        self.assertAlmostEqual(nods["duration_s"], 2.85)
        with self.request("/api/v1/resources") as response:
            self.assertEqual(json.load(response), {"lamp.motion": {nods["run_id"]: "write"},
                                                  "lamp.led": {blink["run_id"]: "write"},
                                                  "camera.rgb": {}, "audio.input": {}, "audio.output": {}})

    def test_duplicate_scheduler_returns_a_conflict_with_the_reason(self):
        self.addCleanup(self.action, "stop")
        self.action("run_behavior", name="scheduler")
        with self.assertRaises(HTTPError) as duplicate:
            self.action("run_behavior", name="scheduler")
        with duplicate.exception as response:
            self.assertEqual(response.code, 409)
            self.assertEqual(json.load(response)["error"]["code"], "ALREADY_RUNNING")

    def test_nod_and_pulse_then_conflict_cancel_and_retry(self):
        self.addCleanup(self.action, "stop")
        nod = self.action("run_behavior", name="nod")
        pulse = self.action("run_behavior", name="pulse", arguments={"cycles": 1})
        self.assertEqual((nod["status"], pulse["status"]), ("RUNNING", "RUNNING"))
        with self.assertRaises(HTTPError) as raised:
            self.action("run_behavior", name="curious")
        with raised.exception as response:
            self.assertEqual(response.code, 409)
            failed = json.load(response)
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(failed["error"], {"code": "RESOURCE_BUSY", "owners": {"lamp.motion": [nod["run_id"]]}})
        with self.request("/api/v1/runs/" + failed["run_id"]) as response:
            self.assertEqual(json.load(response), failed)
        canceled = self.action("cancel_run", run_id=nod["run_id"])
        self.assertEqual(canceled["status"], "CANCELED")
        gesture = self.action("run_behavior", name="curious")
        with self.request("/api/v1/resources") as response:
            self.assertEqual(json.load(response), {"lamp.motion": {gesture["run_id"]: "write"},
                                                  "lamp.led": {pulse["run_id"]: "write"},
                                                  "camera.rgb": {}, "audio.input": {}, "audio.output": {}})
        with self.request("/api/v1/state") as response:
            state = json.load(response)
            self.assertEqual((state["motion"], state["light_effect"]), ("curious", "pulse"))
        self.assertEqual(self.action("stop")["status"], "SUCCESS")
        for run in (gesture, pulse):
            with self.request("/api/v1/runs/" + run["run_id"]) as response:
                self.assertEqual(json.load(response)["status"], "CANCELED")

    def test_neutral_is_discoverable_and_respects_motion_ownership(self):
        self.addCleanup(self.action, "stop")
        with self.request("/api/v1/actions") as response:
            behavior = next(tool for tool in json.load(response) if tool["name"] == "run_behavior")
        self.assertEqual(behavior["behaviors"]["neutral"]["claims"], {"lamp.motion": "write"})
        nod = self.action("run_behavior", name="nod")
        self.assertEqual(self.action("run_behavior", name="neutral")["status"], "SUCCESS")
        with self.request("/api/v1/runs/" + nod["run_id"]) as response:
            self.assertEqual(json.load(response)["status"], "CANCELED")
        self.action("run_behavior", name="pulse", arguments={"cycles": 1})
        # The fixed clock kept the nod at its starting pose.
        run = self.action("run_behavior", name="neutral")
        self.assertEqual((run["status"], run["duration_s"]), ("SUCCESS", 0))
        with self.request("/api/v1/state") as response:
            state = json.load(response)
        self.assertTrue(state["is_neutral"])
        self.assertEqual(state["light_effect"], "pulse")

    def test_dances_select_their_clip_and_own_motion_led_and_speaker(self):
        self.addCleanup(self.action, "stop")
        with self.request("/api/v1/actions") as response:
            group = next(entry for entry in json.load(response) if entry["name"] == "run_behavior")
        claims = {"lamp.motion": "write", "lamp.led": "write", "audio.output": "write"}
        for name, filename in (("dance_gangnam", "gangnam-hook.wav"),
                               ("dance_uptown_funk", "uptown-funk.wav"),
                               ("dance_stayin_alive", "stayin-alive.wav")):
            with self.subTest(name=name):
                self.play_clip.reset_mock()
                self.assertEqual(group["behaviors"][name]["claims"], claims)
                operation = self.play_clip.return_value
                operation.playback_elapsed_s = 0
                operation.duration_s = 1
                run = self.action("run_behavior", name=name)
                self.assertEqual((run["status"], run["claims"]), ("RUNNING", claims))
                with self.assertRaises(HTTPError) as refused:
                    self.action("run_behavior", name="speak", arguments={"text": "hello"})
                with refused.exception as response:
                    self.assertEqual(json.load(response)["error"]["owners"], {"audio.output": [run["run_id"]]})
                self.action("cancel_run", run_id=run["run_id"])
                operation.cancel.assert_called_once()
                clip = Path(__file__).resolve().parents[1] / "assets" / "audio" / filename
                self.play_clip.assert_called_once_with(path=str(clip))

    def test_face_lookup_distinguishes_a_miss_from_a_classifier_fault(self):
        with patch("adapters.media.FaceClassifier.classify", return_value=([], False)):
            self.devices._camera.latest = (monotonic(), object())
            with self.request("/api/v1/actions/run_behavior", b'{"name":"locate_face"}') as response:
                self.assertEqual(response.status, 200)
                miss = json.load(response)
        self.assertEqual((miss["status"], miss["error"]["code"]), ("FAILED", "BEHAVIOR_FAILED"))
        with self.request("/api/v1/runs/" + miss["run_id"]) as response:
            self.assertEqual(json.load(response), miss)
        with patch("adapters.media.FaceClassifier.classify", side_effect=ValueError("invalid frame")), \
                self.assertLogs("runtime.controller", level="ERROR"), self.assertRaises(HTTPError) as raised:
            self.devices._camera.latest = (monotonic(), object())
            self.action("run_behavior", name="locate_face")
        with raised.exception as response:
            self.assertEqual(response.code, 500)
            self.assertEqual(json.load(response)["error"]["code"], "EXECUTION_FAILED")

    def test_frame_capture_is_discoverable_and_returns_media_on_its_run(self):
        with self.request("/api/v1/actions") as response:
            actions = {entry["name"]: entry for entry in json.load(response)}
        self.assertEqual(actions["run_behavior"]["behaviors"]["capture_frame"]["claims"], {"camera.rgb": "read"})
        self.assertEqual(actions["run_behavior"]["behaviors"]["capture_frame"]["preconditions"],
                         {"max_frame_age_ms": 200})
        launch = self.capture_frame
        launch.reset_mock()
        operation = launch.return_value
        operation.duration_s = None
        operation.active.return_value = True
        operation.result = {"mime_type": "image/png", "data_base64": "AQ=="}
        frame = object()
        self.devices._camera.latest = (monotonic() - 1, frame)
        with self.assertRaises(HTTPError) as stale:
            self.action("run_behavior", name="capture_frame")
        with stale.exception as response:
            self.assertEqual(response.code, 409)
            self.assertEqual(json.load(response)["error"]["code"], "PRECONDITION_FAILED")
        launch.assert_not_called()
        self.devices._camera.latest = (monotonic(), frame)
        capture = self.action("run_behavior", name="capture_frame")
        self.assertEqual(capture["status"], "RUNNING")
        with self.assertRaises(HTTPError) as denied:
            self.action("run_behavior", name="capture_frame")
        with denied.exception as response:
            self.assertEqual(response.code, 409)
        launch.assert_called_once_with(frame=frame)
        operation.active.return_value = False
        with self.request("/api/v1/runs/" + capture["run_id"]) as response:
            finished = json.load(response)
        self.assertEqual(finished["status"], "SUCCESS")
        self.assertEqual(finished["result"], operation.result)

    def test_runtime_repetitions_and_single_led_effects_through_http(self):
        self.addCleanup(self.action, "stop")
        for name in ("blink", "pulse", "spin", "curious"):
            with self.subTest(name=name):
                run = self.action("run_behavior", name=name)
                single = Lamp(lambda: 0).execute(name, {})["duration_s"]
                self.assertAlmostEqual(run["duration_s"], single * (3 if name in ("blink", "pulse") else 1))
                self.action("cancel_run", run_id=run["run_id"])
                if name in ("blink", "pulse"):
                    effect = self.action("run_behavior", name=name, arguments={"cycles": 1})
                    self.assertAlmostEqual(effect["duration_s"], single)
                    self.action("cancel_run", run_id=effect["run_id"])

    def test_viewer_and_model_mesh_resolve_through_public_urls(self):
        with self.request("/") as response:
            self.assertEqual(response.headers.get_content_type(), "text/html")
            page = response.read()
            self.assertIn(b"/sim/main.js", page)
            self.assertIn(b"/sim/activity.js", page)
        with self.request("/sim/activity.js") as response:
            self.assertIn(b"/api/v1/activity", response.read())
        with self.request("/sim/main.js") as response:
            self.assertIn(b"./scene.js", response.read())
        with self.request("/api/v1/model") as response:
            model_url = json.load(response)["url"]
        with self.request(model_url) as response:
            mesh = ElementTree.parse(response).find(".//mesh").attrib["filename"]
        with self.request(urljoin(model_url, mesh)) as response:
            self.assertGreater(len(response.read()), 0)

    def test_another_server_serves_its_own_view_and_model_files(self):
        with TemporaryDirectory() as directory:
            urdf = Path(directory) / "antenna robot.urdf"
            urdf.write_text('<robot name="antenna"/>')
            mesh = urdf.parent / "antenna.stl"
            mesh.write_bytes(b"antenna mesh")
            model = ViewerModel(urdf, (1, 2, 3), (0, 1, 0), {"tilt": "antenna_joint"})
            with RuntimeServer(("127.0.0.1", 0), Mock(spec=Runtime), model) as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_port}"
                    with urlopen(base + "/api/v1/model", timeout=3) as response:
                        manifest = json.load(response)
                    self.assertEqual(manifest, {"url": "/robot/antenna%20robot.urdf",
                                                "view": {"position": [1, 2, 3], "target": [0, 1, 0]},
                                                "joints": {"tilt": "antenna_joint"}})
                    with urlopen(base + manifest["url"], timeout=3) as response:
                        self.assertEqual(response.read(), urdf.read_bytes())
                    with urlopen(base + "/robot/antenna.stl", timeout=3) as response:
                        self.assertEqual(response.read(), mesh.read_bytes())
                    with self.assertRaises(HTTPError) as missing:
                        self.request("/robot/antenna.stl")
                    self.assertEqual(missing.exception.code, 404)
                    missing.exception.close()
                finally:
                    server.shutdown()
                    thread.join()

    def test_activity_stream_delivers_short_runs_and_replays_on_reconnect(self):
        with self.request("/api/v1/activity") as stream:
            self.assertEqual(stream.headers.get_content_type(), "text/event-stream")
            initial = json.loads(stream.readline().removeprefix(b"data: "))
            self.assertTrue(initial["reset"])
            stream.readline()
            light = self.action("run_behavior", name="set_light", arguments={"brightness": 0.7})
            update = json.loads(stream.readline().removeprefix(b"data: "))
        self.assertFalse(update["reset"])
        self.assertEqual([event["kind"] for event in update["events"]], ["requested", "admitted", "success"])
        self.assertTrue(all(event["run_id"] == light["run_id"] for event in update["events"]))
        self.assertEqual(update["resources"]["lamp.led"], [])
        with self.request("/api/v1/activity") as stream:
            replay = json.loads(stream.readline().removeprefix(b"data: "))
        self.assertTrue(replay["reset"])
        self.assertEqual(replay["events"][-3:], update["events"])

    def test_face_alert_streams_and_replays_under_detector_run_with_voice_off(self):
        self.addCleanup(self.action, "stop")
        with patch("hardware_sdk.camera.Camera.latest_frame", side_effect=lambda: (monotonic(), None)), \
                patch("perception.face_detection.FaceClassifier.classify", return_value=([{"x": .8, "y": .25, "aspect": 4/3}], True)):
            started = time()
            detector = self.action("run_behavior", name="detect_person")
            try:
                with self.request("/api/v1/activity") as stream:
                    deadline = monotonic() + 4
                    while monotonic() < deadline:
                        line = stream.readline()
                        if line.startswith(b"data: "):
                            update = json.loads(line[6:])
                            alerts = [e for e in update["events"] if e["kind"] == "face_alert"
                                      and e["run_id"] == detector["run_id"]]
                            if alerts:
                                break
                    else:
                        self.fail("The activity stream did not deliver the camera observation")
                alert, = alerts
                self.assertEqual(alert["name"], "detect_person")
                self.assertLessEqual(started, alert["timestamp"])
                self.assertLessEqual(alert["timestamp"], time())
                self.assertEqual(update["resources"]["audio.input"], [])
                self.assertEqual(update["resources"]["camera.rgb"][0]["run_id"], detector["run_id"])
            finally:
                self.action("cancel_run", run_id=detector["run_id"])
        with self.request("/api/v1/activity") as stream:
            replay = json.loads(stream.readline().removeprefix(b"data: "))
        events = [e for e in replay["events"] if e["run_id"] == detector["run_id"]]
        self.assertEqual([e["kind"] for e in events], ["requested", "admitted", "face_alert", "canceled"])
        self.assertEqual(events[2], alert)

    def test_discovery_model_and_browser_stream(self):
        with self.request("/api/v1/actions") as response:
            tools = {action["name"]: action for action in json.load(response)}
        self.assertIn("nod", tools["run_behavior"]["parameters"]["properties"]["name"]["enum"])
        with self.request("/api/v1/model") as response:
            model = json.load(response)
        with self.request(model["url"]) as response:
            self.assertIn(model["joints"]["head.pitch"].encode(), response.read())
        with self.request("/api/v1/actions/run_behavior", b'{"name":"curious"}') as response:
            self.assertGreater(json.load(response)["duration_s"], 0)
        for _ in range(2):
            with self.request("/api/v1/events") as stream:
                self.assertEqual(stream.headers.get_content_type(), "text/event-stream")
                self.assertEqual(json.loads(stream.readline().removeprefix(b"data: "))["motion"], "curious")
        with self.request("/api/v1/actions/stop", b"{}") as response:
            self.assertEqual(response.status, 200)
        with self.request("/api/v1/state") as response:
            self.assertIsNone(json.load(response)["motion"])

    def test_catalog_and_admission_agree_on_greet_claims(self):
        self.addCleanup(self.action, "stop")
        with self.request("/api/v1/actions") as response:
            tools = {tool["name"]: tool for tool in json.load(response)}
        behavior = tools["run_behavior"]
        self.assertEqual(behavior["behaviors"]["voice_session"]["lend"], ["audio.output"])
        self.assertEqual(behavior["behaviors"]["voice_session"]["borrow"], {})
        self.assertEqual(behavior["behaviors"]["speak"]["borrow"], {})
        self.assertEqual(behavior["behaviors"]["greet_person"]["lend"], [])
        self.assertEqual(behavior["behaviors"]["greet_person"]["borrow"], {})
        for dance in ("dance_gangnam", "dance_uptown_funk", "dance_stayin_alive"):
            self.assertEqual(behavior["behaviors"][dance]["borrow"], {"audio.output": ["voice_session"]})
        self.assertIn("greet_person", behavior["parameters"]["properties"]["name"]["enum"])
        advertised = behavior["behaviors"]["greet_person"]["claims"]
        self.assertEqual(advertised, {"lamp.motion": "write", "lamp.led": "write"})
        self.assertEqual(behavior["behaviors"]["move_joints"]["claims"], behavior["behaviors"]["nod"]["claims"])
        self.assertEqual(behavior["behaviors"]["set_light"]["claims"], behavior["behaviors"]["pulse"]["claims"])
        with self.assertRaises(HTTPError) as raised:
            self.action("run_behavior", name="greet_person")
        with raised.exception as response:
            self.assertEqual(response.code, 409)
            self.assertEqual(json.load(response)["error"]["code"], "PRECONDITION_FAILED")
        self.detector.face_sample = (monotonic(), {"x": .7, "y": .4, "aspect": 4/3})
        self.addCleanup(setattr, self.detector, "face_sample", None)
        pulse = self.action("run_behavior", name="pulse", arguments={"cycles": 1})
        with self.assertRaises(HTTPError) as raised:
            self.action("run_behavior", name="greet_person")
        with raised.exception as response:
            self.assertEqual(response.code, 409)
            denied = json.load(response)
        self.assertEqual(denied["claims"], advertised)
        self.assertEqual(denied["error"]["owners"], {"lamp.led": [pulse["run_id"]]})
        with self.request("/api/v1/state") as response:
            self.assertIsNone(json.load(response)["motion"])
        self.action("cancel_run", run_id=pulse["run_id"])
        greet = self.action("run_behavior", name="greet_person")
        self.assertEqual(greet["status"], "RUNNING")
        self.assertEqual(greet["claims"], advertised)

    def test_one_behavior_catalog_reports_observations_and_startup(self):
        with self.request("/api/v1/actions") as response:
            tools = {tool["name"]: tool for tool in json.load(response)}
        self.assertEqual(set(tools), {"run_behavior", "stop", "cancel_run"})
        behaviors = tools["run_behavior"]["behaviors"]
        self.assertEqual({name for name, entry in behaviors.items() if entry["on_startup"]},
                         {"scheduler", "detect_person", "voice_session"})
        self.assertEqual(behaviors["detect_person"]["emits"], ["face_alert"])
        self.assertEqual(behaviors["voice_session"]["handles"], ["face_alert"])
        self.assertEqual(behaviors["blink"]["emits"], [])
        self.assertEqual(behaviors["acknowledge"]["capability"], "nod")
        self.assertEqual(behaviors["acknowledge"]["cycles"], 3)
        self.assertFalse(behaviors["idle_motion"]["continuous"])
        self.assertEqual(behaviors["scheduler"]["emits"], ["idle_motion_due"])
        self.assertEqual(behaviors["idle_motion"]["enabled_starts"]["event"], {"idle_motion_due": None})

    def test_errors(self):
        for path, data, media, code in [
            ("run_behavior", b'{"name":"greet"}', "application/json", 400),
            ("run_behavior", b"bad", "application/json", 400),
            ("run_behavior", b'{"name":"set_light","arguments":{"brightness":2}}', "application/json", 400),
            ("stop", b"{}", "text/plain", 415),
            ("play_light_effect", b'{"name":"blink"}', "application/json", 404),
            ("run_behavior", b'{"name":"speak"}', "application/json", 400),
            ("run_behavior", b'{"name":"nod","arguments":{"brightness":0.5}}', "application/json", 400),
            ("run_behavior", b'{"name":"blink","arguments":{"cycles":true}}', "application/json", 400),
            ("unknown", b"{}", "application/json", 404),
            ("cancel_run", b'{"run_id":"missing"}', "application/json", 404),
        ]:
            with self.subTest(path=path), self.assertRaises(HTTPError) as raised:
                self.request("/api/v1/actions/" + path, data, media)
            self.assertEqual(raised.exception.code, code)
            raised.exception.close()
