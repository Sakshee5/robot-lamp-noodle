import asyncio
import base64
import json
import os
from dataclasses import replace
from queue import Empty, Queue
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from hardware_sdk import MediaDevices
from hardware_sdk.duplex import DuplexAudio, Resampler
from perception.face_detection import FaceDetector
from perception.object_tracks import Box, ObjectTracks
from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from runtime import Runtime
from runtime.triggers import StartPolicy
from voice_harness.live import converse
from voice_harness.tools import LampTools


class Wire:
    """Fake only the WebSocket boundary; run real transport, device callbacks, and controller."""

    def __init__(self):
        self.incoming = Queue()
        self.sent = Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.recv()

    async def recv(self):
        while True:
            try:
                return json.dumps(self.incoming.get_nowait())
            except Empty:
                await asyncio.sleep(.001)

    async def send(self, data):
        event = json.loads(data)
        self.sent.put(event)
        if event["type"] == "session.start":
            self.incoming.put({"type": "session.started"})

    def tool(self, call_id, name, arguments, terminal="response.completed"):
        def nested(event):
            self.incoming.put({"type": "response.event", "delegation_id": call_id, "event": event})
        nested({"type": "response.output_item.done", "item": {
            "type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(arguments)}})
        nested({"type": terminal})


class VoiceTest(TestCase):
    def setUp(self):
        def patched(target, *args, **kwargs):
            mock = patch(target, *args, **kwargs)
            self.addCleanup(mock.stop)
            return mock.start()

        key = patch.dict(os.environ, OPENAI_API_KEY="local-test")
        key.start()
        self.addCleanup(key.stop)
        self.wire = Wire()
        self.connect = patched("voice_harness.live.connect", return_value=self.wire)
        self.mic = patched("sounddevice.RawInputStream")
        self.speaker = patched("sounddevice.OutputStream")
        self.clip = patched("hardware_sdk.media.MediaDevices.play_clip")
        self.clip.return_value = Mock(duration_s=1, playback_elapsed_s=0)
        self.now = 0
        self.runtime = Runtime(lamp_profile(Lamp(lambda: self.now), hardware=MediaDevices(camera=None)))
        self.addCleanup(self.runtime.close)
        self.received = []

    def until(self, predicate):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            self.runtime.state()
            result = predicate()
            if result:
                return result
            sleep(.005)
        self.fail("Timed out waiting for voice session")

    def event(self, kind):
        def take():
            while not self.wire.sent.empty():
                self.received.append(self.wire.sent.get_nowait())
            for index, event in enumerate(self.received):
                if event["type"] == kind:
                    return self.received.pop(index)
        return self.until(take)

    def start_voice(self):
        run = self.runtime.run_behavior("voice_session")
        self.assertEqual(run["status"], "RUNNING", run)
        start = self.event("session.start")["session"]
        self.assertEqual(start["model"], "gpt-live-1")
        self.assertIn("You are Noodle", start["instructions"])
        self.assertEqual(start["audio"]["format"], {"type": "audio/pcm", "rate": 24000})
        delegation = start["delegation"]["responses"]
        self.assertEqual(delegation["model"], "gpt-6.2-sol")
        tools = delegation["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["run_behavior"])
        allowed = set(tools[0]["parameters"]["properties"]["name"]["enum"])
        self.assertTrue({"move_joints", "set_light", "blink", "greet_person"} <= allowed)
        self.assertTrue(allowed.isdisjoint({"voice_session", "detect_person", "speak", "stop", "idle_motion", "idle_shift"}))
        return run["run_id"]

    def behavior(self, name):
        return self.runtime.run_behavior(name)

    def test_voice_and_delegate_receive_their_respective_body_language_instructions(self):
        self.runtime.run_behavior("voice_session")
        start = self.event("session.start")["session"]
        self.assertIn("silent acknowledgment", start["instructions"])
        self.assertNotIn("run_behavior", start["instructions"])
        backend = start["delegation"]["responses"]
        self.assertIn("social intent", backend["instructions"])
        tool, = backend["tools"]
        selector = tool["parameters"]["properties"]["name"]
        repertoire = dict(line.split(" — ", 1) for line in selector["description"].splitlines())
        self.assertEqual(set(repertoire), set(selector["enum"]))
        self.assertIn("Flash off and on", repertoire["blink"])
        self.assertIn("Omit cycles for 3 repetitions", repertoire["blink"])
        self.assertIn("3 times per call", repertoire["acknowledge"])
        self.assertNotIn("3 times", repertoire["nod"])
        self.assertIn("lean in", repertoire["curious"])

    def render(self):
        out = np.zeros((441, 1), dtype=np.float32)
        self.speaker.call_args.kwargs["callback"](out, 441, None, None)
        return out

    def send_audio(self):
        pcm = np.full(480, 1000, dtype="<i2").tobytes()
        self.wire.incoming.put({"type": "session.output_audio.delta", "delta": base64.b64encode(pcm).decode()})

    def test_face_encounter_reaches_current_conversation_once_while_camera_is_shared(self):
        self.runtime.close()
        devices = MediaDevices()
        frame = np.zeros((24, 32, 3), np.uint8)
        camera = Mock()
        def retrieve():
            sleep(.005)
            return True, frame
        camera.retrieve.side_effect = retrieve
        camera.read.side_effect = retrieve
        with patch("hardware_sdk.camera.cv2.VideoCapture", return_value=camera) as open_camera, \
                patch("perception.face_detection.FaceClassifier.classify", return_value=([{"x": .8, "y": .25, "aspect": 4/3}], True)), \
                patch.object(FaceDetector, "sample_interval_s", .01):
            open_camera.waitAny.return_value = (True, [0])
            self.runtime = Runtime(lamp_profile(Lamp(lambda: self.now), hardware=devices))
            self.addCleanup(self.runtime.close)
            voice = self.start_voice()
            detector = self.runtime.run_behavior("detect_person")
            self.assertEqual(detector["status"], "RUNNING", detector)
            self.assertEqual(self.runtime.run_behavior("detect_person")["error"]["owners"],
                             {"camera.rgb": [detector["run_id"]]})
            self.assertEqual(self.runtime.run_behavior("capture_frame")["status"], "SUCCESS")
            dance = self.behavior("dance_gangnam")
            alert = self.event("session.commentary.append")
            self.assertIsNone(alert["delegation_id"])
            observation = json.loads(alert["content"])
            self.assertEqual(observation["event"], "face_alert")
            self.assertFalse(observation["speaker_available"])
            self.assertEqual(observation["motion"], "dance_gangnam")
            events = self.runtime.activity()["events"]
            alerts = [e for e in events if e["kind"] == "face_alert"]
            self.assertEqual([e["run_id"] for e in alerts], [detector["run_id"]])
            blocked, = [e for e in events if e["name"] == "greet_person" and e["kind"] == "failed"]
            self.assertEqual(blocked["error_code"], "RESOURCE_BUSY")
            self.assertEqual(self.runtime.get(voice)["status"], "RUNNING")
            self.runtime.cancel(dance["run_id"])
            self.assertEqual(self.runtime.resources()["audio.output"], {voice: "write"})
            self.connect.assert_called_once()
            open_camera.assert_called_once()
            self.assertEqual(self.runtime.cancel(detector["run_id"])["status"], "CANCELED")
            self.assertEqual(self.runtime.resources()["camera.rgb"], {})
            self.assertEqual(self.runtime.run_behavior("capture_frame")["status"], "SUCCESS")
            self.assertEqual(self.runtime.get(voice)["status"], "RUNNING")
            self.assertTrue(self.wire.sent.empty())

    def test_voice_follow_and_dance_share_motion_and_speaker(self):
        self.runtime.close()
        tracks = ObjectTracks()
        devices = MediaDevices()
        with patch.object(devices._camera, "open"), patch("robot_profiles.lamp.ObjectDetector") as make, \
                patch.object(FaceDetector, "latest_target", return_value={"x": .7, "y": .4, "aspect": 4/3}):
            make.return_value.tracks = tracks
            self.runtime = Runtime(lamp_profile(Lamp(lambda: self.now), hardware=devices, object_model="weights.onnx"))
        self.addCleanup(self.runtime.close)
        voice = self.runtime.run_behavior("voice_session")["run_id"]
        tools = self.event("session.start")["session"]["delegation"]["responses"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], ["run_behavior", "cancel_run"])
        names = tools[0]["parameters"]["properties"]["name"]["enum"]
        self.assertTrue({"locate_object", "follow_object"} <= set(names))
        self.assertNotIn("capture_frame", names)
        self.assertNotIn("detect_objects", names)

        def call(call_id, name, values):
            self.wire.tool(call_id, name, values)
            return json.loads(self.event("response.item.create")["item"]["output"])

        for name in ("locate_object", "follow_object"):
            tracks.update(monotonic(), 1.5, [])
            miss = call(name, "run_behavior", {"name": name, "arguments": {"object": "mug"}})
            self.assertEqual(miss["status"], "FAILED")
            self.assertEqual(miss["error"], {"code": "BEHAVIOR_FAILED", "message": "No matching mug in view."})
            event = next(e for e in self.runtime.activity()["events"]
                         if e["run_id"] == miss["run_id"] and e["kind"] == "failed")
            self.assertEqual((event["parent_run_id"], event["call_id"], event["message"]), (voice, name, miss["message"]))

        tracks.update(monotonic(), 1.5, [Box("cell phone", .3, .4, .2, .2)])
        locate = call("where", "run_behavior", {"name": "locate_object", "arguments": {"object": "cell phone"}})
        follow = call("light", "run_behavior", {"name": "follow_object", "arguments": {
            "object": "cell phone", "track_id": locate["target"]["track_id"]}})
        self.assertEqual(follow["status"], "RUNNING")
        for args in ({}, {"user_requested": False}):
            greet = call("social" + str(len(args)), "run_behavior", {"name": "greet_person", **args})
            self.assertEqual(greet["error"]["code"], "RESOURCE_BUSY")
        tracks.update(monotonic(), 1.5, [Box("cell phone", .3, .4, .2, .2)])
        dance = call("dance", "run_behavior", {"name": "dance_gangnam", "user_requested": True})["run_id"]
        owners = self.runtime.resources()
        self.assertEqual(owners["lamp.motion"], owners["audio.output"])
        self.assertEqual(owners["lamp.motion"], {dance: "write"})
        for index, song in enumerate(("dance_uptown_funk", "dance_uptown_funk")):
            cursor = self.runtime.activity()["sequence"]
            successor = call("switch-" + str(index), "run_behavior", {"name": song, "user_requested": True})
            self.assertEqual(successor["status"], "RUNNING")
            self.assertEqual(self.runtime.get(dance)["status"], "CANCELED")
            dance = successor["run_id"]
            events = self.runtime.activity(cursor)["events"]
            self.assertEqual({(e["resource"], e["lender_run_id"]) for e in events if e["kind"] == "inherited"},
                             {("audio.output", voice), ("lamp.motion", follow["run_id"])})
            self.assertFalse(any(e["kind"] in ("returned", "lent") for e in events))
            self.assertEqual(self.runtime.resources()["audio.output"], {dance: "write"})
            self.assertEqual(self.runtime.resources()["lamp.motion"], {dance: "write"})
        color = call("color", "run_behavior", {"name": "set_light", "arguments": {"brightness": .5},
                                               "user_requested": True})
        self.assertEqual(color["error"]["owners"], {"lamp.led": [dance]})
        denied = call("wrong", "cancel_run", {"run_id": dance})
        self.assertEqual(denied["status"], "FAILED")
        tracks.update(monotonic(), 1.5, [Box("cell phone", .38, .4, .2, .2)])
        self.runtime.cancel(dance)
        owners = self.runtime.resources()
        self.assertEqual(owners["lamp.motion"], {follow["run_id"]: "write"})
        self.assertEqual(owners["audio.output"], {voice: "write"})
        self.assertEqual(self.runtime.state()["aim_target"]["x"], .38)
        stopped = call("stop-following", "cancel_run", {"run_id": follow["run_id"]})
        self.assertEqual(stopped["status"], "CANCELED")
        self.assertFalse(self.runtime.resources()["lamp.motion"])

    def test_opt_in_visual_request_returns_image_then_aims_and_corrects(self):
        self.runtime.close()
        frame = np.zeros((48, 64, 3), np.uint8)
        devices = MediaDevices()
        with patch.object(devices._camera, "open"):
            self.runtime = Runtime(lamp_profile(Lamp(lambda: self.now), hardware=devices, visual_grounding=True))
        self.addCleanup(self.runtime.close)
        self.start_voice()
        devices._camera.latest = (monotonic(), frame)
        self.wire.tool("look", "run_behavior", {"name": "capture_frame"})
        metadata, image = self.event("response.item.create")["item"]["output"]
        self.assertEqual(json.loads(metadata["text"])["aspect"], 4/3)
        self.assertTrue(image["image_url"].startswith("data:image/png;base64,"))
        self.wire.tool("mug", "run_behavior", {"name": "aim_light_at",
                                               "arguments": {"x": .8, "y": .3, "aspect": 4/3}})
        aim = json.loads(self.event("response.item.create")["item"]["output"])
        self.assertEqual(aim["status"], "RUNNING")
        self.now += self.runtime.get(aim["run_id"])["duration_s"]
        self.assertEqual(self.runtime.get(aim["run_id"])["status"], "SUCCESS")
        self.wire.tool("correct", "run_behavior", {"name": "aim_light_at", "arguments": {"direction": "left"}})
        correction = json.loads(self.event("response.item.create")["item"]["output"])
        self.assertEqual(correction["status"], "RUNNING")
        self.assertNotEqual(correction["run_id"], aim["run_id"])
        self.assertAlmostEqual(self.runtime.state()["aim_target"]["x"], .75)

    def test_voice_can_nudge_diagonally_after_droop_without_camera(self):
        self.start_voice()
        droop = self.runtime.run_behavior("droop")
        self.now += droop["duration_s"]
        before = self.runtime.state()["joints_deg"]
        self.wire.tool("diagonal", "run_behavior", {"name": "aim_light_at", "arguments": {"direction": "up-left"}})
        receipt = json.loads(self.event("response.item.create")["item"]["output"])
        self.assertEqual(receipt["status"], "RUNNING")
        self.now += self.runtime.get(receipt["run_id"])["duration_s"]
        self.assertEqual(self.runtime.state()["joints_deg"], {**before, "neck.yaw": before["neck.yaw"] + 5,
                                                             "head.pitch": before["head.pitch"] - 5})

    def test_camera_voice_defaults_to_local_face_coordinates(self):
        self.runtime.close()
        devices = MediaDevices()
        with patch.object(devices._camera, "open"):
            self.runtime = Runtime(lamp_profile(hardware=devices))
        self.addCleanup(self.runtime.close)
        self.start_voice()
        self.wire.tool("image", "run_behavior", {"name": "capture_frame"})
        self.assertEqual(json.loads(self.event("response.item.create")["item"]["output"])["status"], "FAILED")
        devices._camera.latest = (monotonic(), np.zeros((48, 64, 3), np.uint8))
        self.wire.tool("miss", "run_behavior", {"name": "locate_face"})
        reply = self.event("response.item.create")["item"]
        self.assertEqual(reply["call_id"], "miss")
        miss = json.loads(reply["output"])
        self.assertEqual(miss["status"], "FAILED")
        self.assertEqual(miss["error"], {"code": "BEHAVIOR_FAILED", "message": "Expected one frontal face, detected 0"})
        self.assertNotIn("target", miss)
        devices._camera.latest = (monotonic(), np.zeros((48, 64, 3), np.uint8))
        with patch("perception.face_detection.FaceClassifier._boxes", return_value=[(32, 12, 16, 12)]):
            self.wire.tool("face", "run_behavior", {"name": "locate_face"})
            item = json.loads(self.event("response.item.create")["item"]["output"])
        self.assertEqual(item["target"], {"x": .625, "y": .375, "aspect": 4/3})

    def test_default_face_alert_is_traced_without_starting_an_idle_voice_session(self):
        self.runtime.close()
        with patch("hardware_sdk.camera.Camera.open"), patch.object(FaceDetector, "start"), \
                patch.object(FaceDetector, "active", return_value=True), \
                patch.object(FaceDetector, "drain_alert_times", side_effect=[[monotonic()], []]):
            self.runtime = Runtime(lamp_profile(hardware=MediaDevices()))
            self.addCleanup(self.runtime.close)
            self.assertIn("voice_session", self.runtime.profile.behaviors)
            detector = self.runtime.run_behavior("detect_person")
            self.runtime.state()
            events = self.runtime.activity()["events"]
            self.assertEqual([e["run_id"] for e in events if e["kind"] == "face_alert"], [detector["run_id"]])
            self.assertEqual([e["name"] for e in events if e["kind"] == "requested"], ["detect_person", "greet_person"])
            self.connect.assert_not_called()
            self.runtime.close()

    def test_face_trigger_starts_voice_and_delivers_to_the_same_conversation(self):
        self.runtime.close()
        observations = []

        def drain(detector):
            batch = observations.copy()
            observations.clear()
            return batch

        with patch("hardware_sdk.camera.Camera.open"), patch.object(FaceDetector, "start"), \
                patch.object(FaceDetector, "active", return_value=True), patch.object(FaceDetector, "drain_alert_times", drain):
            starts = {"voice_session": StartPolicy(explicit=False, events={"face_alert": {}}),
                      "nod": StartPolicy(explicit=False)}
            self.runtime = Runtime(lamp_profile(hardware=MediaDevices(), starts=starts))
            self.addCleanup(self.runtime.close)
            detector = self.runtime.run_behavior("detect_person")
            with self.assertRaises(ValueError):
                self.runtime.run_behavior("voice_session")
            before = monotonic() - 0.5
            observations.append(monotonic())
            start = self.event("session.start")["session"]
            tool = start["delegation"]["responses"]["tools"][0]
            self.assertNotIn("nod", tool["parameters"]["properties"]["name"]["enum"])
            alert = self.event("session.commentary.append")
            self.assertEqual(json.loads(alert["content"])["event"], "face_alert")
            # A delayed observation from before this run must not enter the conversation.
            observations.append(before)
            self.runtime.state()
            self.wire.tool("after-stale-face", "run_behavior", {"name": "blink"})
            self.event("response.item.create")
            self.assertFalse(any(e["type"] == "session.commentary.append" for e in self.received))
            observations.append(monotonic())
            self.assertEqual(json.loads(self.event("session.commentary.append")["content"])["event"], "face_alert")
            starts = [e for e in self.runtime.activity()["events"]
                      if e["name"] == "voice_session" and e["kind"] == "requested"]
            self.assertEqual([(e["trigger"], e["trigger_event"], e["parent_run_id"]) for e in starts],
                             [("event", "face_alert", detector["run_id"])])
            self.connect.assert_called_once()

    def test_face_alert_starts_gesture_and_allows_voice_playback_without_delegation(self):
        self.runtime.close()
        with patch("hardware_sdk.camera.Camera.open"), patch.object(FaceDetector, "start"), \
                patch.object(FaceDetector, "active", return_value=True), \
                patch.object(FaceDetector, "latest_target", return_value={"x": .7, "y": .4, "aspect": 4/3}), \
                patch.object(FaceDetector, "drain_alert_times", return_value=[]) as drain:
            self.runtime = Runtime(lamp_profile(Lamp(lambda: self.now), hardware=MediaDevices()))
            self.addCleanup(self.runtime.close)
            voice = self.start_voice()
            detector = self.runtime.run_behavior("detect_person")
            self.runtime.run_behavior("scheduler")
            self.now += 60
            self.assertEqual(self.runtime.state()["motion"], "idle_shift")
            drain.return_value = [monotonic()]
            self.runtime.state()
            drain.return_value = []
            alert = json.loads(self.event("session.commentary.append")["content"])
            self.assertEqual(alert["event"], "face_alert")
            self.assertTrue(alert["speaker_available"])
            self.assertEqual(alert["motion"], "greet_person")
            admitted, = [e for e in self.runtime.activity()["events"]
                         if e["name"] == "greet_person" and e["kind"] == "admitted"]
            self.assertEqual(admitted["parent_run_id"], detector["run_id"])
            self.send_audio()
            self.until(lambda: np.any(self.render()))
            self.assertEqual(self.runtime.resources()["audio.output"], {voice: "write"})
            self.now += 6
            self.assertEqual(self.runtime.get(admitted["run_id"])["status"], "SUCCESS")
            self.assertTrue(self.runtime.state()["is_neutral"])

    def test_stop_as_live_handshake_completes(self):
        async def check():
            recv = self.wire.recv

            async def stop_on_handshake():
                message = await recv()
                if json.loads(message)["type"] == "session.started":
                    asyncio.get_running_loop().call_soon(task.cancel)
                return message

            audio = Mock(sample_rate=24000)
            audio.take_input.return_value = b""
            with patch.object(self.wire, "recv", stop_on_handshake):
                task = asyncio.create_task(converse(audio, LampTools({}), "test", Event()))
                try:
                    done, _ = await asyncio.wait({task}, timeout=1)
                    self.assertIn(task, done)
                    self.assertTrue(task.cancelled())
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        asyncio.run(check())

    def test_dance_tool_borrows_speaker_and_reports_actual_outcome(self):
        owner = self.start_voice()
        self.send_audio()
        self.until(lambda: np.any(self.render()))
        self.wire.tool("dance-call", "run_behavior", {"name": "dance_gangnam", "user_requested": True})
        item = self.event("response.item.create")["item"]
        self.assertEqual(item["call_id"], "dance-call")
        child = json.loads(item["output"])
        self.assertEqual(child["status"], "RUNNING", child)
        claims = self.runtime.resources()
        self.assertEqual(claims["audio.output"], {child["run_id"]: "write"})
        self.assertEqual(claims["audio.input"], {owner: "write"})
        activity = self.runtime.activity()
        speaker, = activity["resources"]["audio.output"]
        self.assertEqual((speaker["name"], speaker["access"], speaker["run_id"]),
                         ("dance_gangnam", "write", child["run_id"]))
        events = [e for e in activity["events"] if e["run_id"] == child["run_id"]]
        self.assertEqual([e["kind"] for e in events], ["requested", "lent", "admitted"])
        self.assertEqual((events[1]["resource"], events[1]["lender_run_id"]), ("audio.output", owner))
        self.send_audio()
        self.mic.call_args.kwargs["callback"](b"\x10\x00" * 320, 320, None, None)
        self.assertTrue(self.event("session.input_audio.append")["audio"])
        self.assertFalse(np.any(self.render()))
        self.now = 30
        self.clip.return_value.active.return_value = False
        update = json.loads(self.event("session.commentary.append")["content"])
        self.assertEqual((update["call_id"], update["run_id"], update["status"]),
                         ("dance-call", child["run_id"], "SUCCESS"))
        self.assertIn("dance_gangnam", update["message"])
        self.assertEqual(self.runtime.resources()["audio.output"], {owner: "write"})
        update = self.runtime.activity(activity["sequence"])
        self.assertEqual([e["kind"] for e in update["events"]], ["returned", "success"])
        self.assertEqual(update["events"][0]["lender_run_id"], owner)
        for event in events + update["events"]:
            self.assertEqual((event["call_id"], event["parent_run_id"]), ("dance-call", owner))
        self.assertEqual(update["resources"]["audio.output"][0]["run_id"], owner)
        self.assertEqual(self.runtime.get(owner)["status"], "RUNNING")
        self.assertFalse(np.any(self.render()))
        self.send_audio()
        self.until(lambda: np.any(self.render()))
        self.connect.assert_called_once()

    def test_voice_executes_parameterized_behavior_and_rejects_operator_only_names(self):
        self.start_voice()
        self.wire.tool("dim", "run_behavior", {"name": "set_light", "arguments": {"brightness": 0.25}})
        receipt = json.loads(self.event("response.item.create")["item"]["output"])
        self.assertEqual(receipt["status"], "SUCCESS")
        self.assertEqual(self.runtime.state()["led"]["brightness"], 0.25)

        self.wire.tool("camera", "run_behavior", {"name": "capture_frame"})
        receipt = json.loads(self.event("response.item.create")["item"]["output"])
        self.assertEqual(receipt["status"], "FAILED")
        self.assertFalse(any(event.get("call_id") == "camera" for event in self.runtime.activity()["events"]))

    def test_conflicts_do_not_interrupt_and_voice_cannot_cancel(self):
        owner = self.start_voice()
        nod = self.behavior("nod")
        self.assertEqual(self.behavior("dance_gangnam")["error"]["owners"], {"lamp.motion": [nod["run_id"]]})
        self.clip.assert_not_called()
        self.assertEqual(self.runtime.run_behavior("speak", {"text": "hi"})["error"]["owners"], {"audio.output": [owner]})
        self.assertEqual(self.runtime.run_behavior("record_audio", {"duration_s": 1})["error"]["owners"], {"audio.input": [owner]})
        self.assertEqual(self.runtime.run_behavior("voice_session")["error"]["code"], "RESOURCE_BUSY")
        self.wire.tool("stop-call", "stop", {})
        self.assertEqual(json.loads(self.event("response.item.create")["item"]["output"])["status"], "FAILED")
        self.wire.tool("busy", "run_behavior", {"name": "spin"})
        failure = json.loads(self.event("response.item.create")["item"]["output"])
        self.assertIn("lamp.motion", failure["message"])
        self.assertEqual(failure["error"]["code"], "RESOURCE_BUSY")
        rejected = [e for e in self.runtime.activity()["events"] if e.get("call_id") == "busy"]
        self.assertEqual([e["kind"] for e in rejected], ["requested", "failed"])
        self.assertEqual(rejected[-1]["blockers"], {"lamp.motion": [nod["run_id"]]})
        self.send_audio()
        self.until(lambda: np.any(self.render()))
        self.assertEqual(self.runtime.get(nod["run_id"])["status"], "RUNNING")

    def test_dance_failure_returns_speaker_and_voice_failure_leaves_dance_running(self):
        owner = self.start_voice()
        self.clip.side_effect = OSError("missing song")
        with self.assertLogs("runtime.controller", level="ERROR"):
            failure = self.behavior("dance_uptown_funk")
        self.assertIn("missing song", failure["message"])
        self.assertEqual(self.runtime.resources()["audio.output"], {owner: "write"})
        self.clip.side_effect = None
        child = self.behavior("dance_stayin_alive")
        self.wire.incoming.put({"type": "error", "error": {"code": "connection_lost", "message": "peer closed"}})
        with self.assertLogs("runtime.controller", level="ERROR"):
            self.until(lambda: self.runtime.get(owner)["status"] == "FAILED")
        self.assertIn("connection_lost (peer closed)", self.runtime.get(owner)["message"])
        self.assertEqual(self.runtime.get(child["run_id"])["status"], "RUNNING")
        self.runtime.cancel(child["run_id"])
        kinds = [e["kind"] for e in self.runtime.activity()["events"] if e["run_id"] == child["run_id"]]
        self.assertEqual(kinds, ["requested", "lent", "admitted", "canceled"])
        self.assertFalse(any(self.runtime.resources().values()))

    def test_failed_and_duplicate_delegations_do_not_replay_motion(self):
        self.start_voice()
        self.wire.tool("aborted", "run_behavior", {"name": "greet_person"}, terminal="response.failed")
        for _ in range(2):
            self.wire.tool("once", "run_behavior", {"name": "nod"})
        self.wire.tool("last", "run_behavior", {"name": "invalid"})
        first = self.event("response.item.create")["item"]
        last = self.event("response.item.create")["item"]
        self.assertEqual((first["call_id"], last["call_id"]), ("once", "last"))
        self.assertEqual(json.loads(first["output"])["status"], "RUNNING")
        self.assertEqual(json.loads(last["output"])["status"], "FAILED")

    def test_missing_key_releases_devices_and_retry_works(self):
        with patch.dict(os.environ, OPENAI_API_KEY=""), self.assertLogs("runtime.controller", level="ERROR"):
            failure = self.runtime.run_behavior("voice_session")
        self.assertIn("OPENAI_API_KEY", failure["message"])
        self.assertFalse(any(self.runtime.resources().values()))
        self.start_voice()

    def test_start_during_dance_is_busy_and_does_not_open_connection(self):
        child = self.behavior("dance_gangnam")
        run = self.runtime.run_behavior("voice_session")
        self.assertEqual(run["error"]["owners"], {"audio.output": [child["run_id"]]})
        self.connect.assert_not_called()
        self.assertEqual(self.runtime.resources()["audio.input"], {})

    def test_operator_cancel_returns_loan_without_ending_conversation(self):
        owner = self.start_voice()
        dance = self.behavior("dance_gangnam")
        self.assertEqual(self.runtime.cancel(dance["run_id"])["status"], "CANCELED")
        self.assertEqual(self.runtime.resources()["audio.output"], {owner: "write"})
        self.assertEqual(self.runtime.get(owner)["status"], "RUNNING")
        self.send_audio()
        self.until(lambda: np.any(self.render()))

    def test_failed_speaker_return_releases_both_runs_and_preserves_original_error(self):
        original_switch = DuplexAudio.set_playback

        def switch(audio, enabled):
            if enabled:
                raise OSError("speaker disconnected")
            original_switch(audio, enabled)

        for ending in ("cancel", "complete", "playback failure"):
            with self.subTest(ending=ending):
                voice = self.start_voice()
                dance = self.behavior("dance_gangnam")["run_id"]
                self.clip.return_value.active.return_value = ending != "complete"
                self.now += 30
                with patch.object(DuplexAudio, "set_playback", switch), self.assertLogs("runtime.controller"):
                    if ending == "playback failure":
                        self.clip.return_value.active.side_effect = OSError("decoder stopped")
                    result = self.runtime.cancel(dance) if ending == "cancel" else self.runtime.get(dance)
                self.clip.return_value.active.side_effect = None
                for receipt in (result, self.runtime.get(voice)):
                    self.assertEqual(receipt["status"], "FAILED")
                    self.assertIn("Could not return audio.output: speaker disconnected", receipt["message"])
                    self.assertEqual(self.runtime.cancel(receipt["run_id"]), receipt)
                self.assertEqual(self.runtime.get(voice)["error"]["code"], "RESOURCE_RETURN_FAILED")
                if ending == "playback failure":
                    self.assertIn("decoder stopped", result["message"])
                    self.assertEqual(result["error"]["code"], "EXECUTION_FAILED")
                else:
                    self.assertEqual(result["error"]["code"], "RESOURCE_RETURN_FAILED")
                self.assertFalse(any(self.runtime.resources().values()))
                events = [e for e in self.runtime.activity()["events"] if e["run_id"] == dance]
                self.assertNotIn("returned", [e["kind"] for e in events])
                self.assertEqual(events[-1]["message"], result["message"])
        self.start_voice()

    def test_clean_provider_close_releases_audio_and_allows_new_session(self):
        owner = self.start_voice()
        self.wire.incoming.put({"type": "session.closed"})
        self.until(lambda: self.runtime.get(owner)["status"] == "SUCCESS")
        self.assertFalse(any(self.runtime.resources().values()))
        self.assertNotEqual(self.start_voice(), owner)

    def test_cli_triggers_once_unless_voice_is_disabled(self):
        from runtime.__main__ import main

        light = ("set_light", {"brightness": 0.4})
        nod = ("nod", {})

        def profile_with_startup(hardware, visual_grounding, object_model):
            profile = lamp_profile(hardware=hardware, visual_grounding=visual_grounding, object_model=object_model)
            return replace(profile, starts={"set_light": StartPolicy(launch=light[1]), **profile.starts,
                                            "nod": StartPolicy(launch={})})

        scheduler = ("scheduler", {})
        detect = ("detect_person", {})
        for arguments, expected in [([], [light, scheduler, ("voice_session", {}), detect, nod]),
                                    (["--no-voice", "--debug-face"], [light, scheduler, detect, nod]),
                                    (["--debug-yolo", "--object-model", __file__], [light, scheduler, ("voice_session", {}),
                                                                    ("detect_objects", {}), detect, nod]),
                                    (["--camera", "none"], [light, scheduler, ("voice_session", {}), nod]),
                                    (["--microphone", "none", "--debug-yolo", "--debug-face"], [light, scheduler, detect, nod])]:
            with self.subTest(arguments=arguments), patch("runtime.__main__.DEFAULT_MODEL", is_file=lambda: False), \
                    patch("runtime.__main__.RuntimeServer") as server, \
                    patch("runtime.__main__.Runtime") as make_runtime, patch("builtins.print"), \
                    patch.dict("runtime.__main__.PROFILES", test_robot=(profile_with_startup, lambda: model)), \
                    patch("sys.argv", ["runtime", "--profile", "test_robot", *arguments]), \
                    patch("runtime.__main__.logging") as logging, patch("signal.signal"):
                model = object()
                loggers = {}
                logging.getLogger.side_effect = lambda name: loggers.setdefault(name, Mock())
                runtime = server.return_value.__enter__.return_value.runtime
                main()
                for flag, detector in [("--debug-yolo", "perception.object_detection"),
                                       ("--debug-face", "perception.face_detection")]:
                    if flag in arguments:
                        loggers[detector].setLevel.assert_called_once_with(logging.DEBUG)
                    else:
                        self.assertNotIn(detector, loggers)
                self.assertEqual(server.call_args.args, (("127.0.0.1", 8765), make_runtime.return_value, model))
                reader = server.call_args.kwargs["latest_frame"]
                self.assertEqual(callable(reader), "--camera" not in arguments)
                runtime.launch.assert_called_once_with()
                profile = make_runtime.call_args.args[0]
                self.assertEqual(list(profile.startup_behaviors), expected)
                if "--no-voice" in arguments:
                    self.assertEqual(profile.start_policy("voice_session"), StartPolicy())

    def test_resampling_is_independent_of_packet_boundaries(self):
        pcm = np.arange(1801, dtype="<i2")
        for source, target in [(16000, 24000), (24000, 44100)]:
            stream = Resampler(source, target)
            chunks = [stream.convert(chunk) for chunk in np.array_split(pcm, 23)]
            np.testing.assert_allclose(np.concatenate(chunks), Resampler(source, target).convert(pcm))


class ToolDelegationTest(TestCase):
    def test_full_delegation_table_accepts_calls_for_an_existing_delegation(self):
        tools = LampTools({})

        def add_call(delegation, call_id):
            item = {"type": "function_call", "name": "run_behavior", "call_id": call_id, "arguments": "{}"}
            tools.observe({"delegation_id": delegation, "event": {"type": "response.output_item.done", "item": item}})

        for index in range(32):
            add_call(str(index), f"call-{index}")
        add_call("0", "second-call")
        with self.assertRaisesRegex(RuntimeError, "Too many outstanding"):
            add_call("new", "new-call")
        tools.observe({"delegation_id": "0", "event": {"type": "response.completed"}})
        self.assertEqual([call["call_id"] for call in tools.requests.get_nowait()], ["call-0", "second-call"])
        add_call("new", "new-call")
