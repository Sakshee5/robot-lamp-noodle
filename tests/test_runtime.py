import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from statemachine.exceptions import TransitionNotAllowed

from adapters.media import HardwareAdapter
from adapters.lamp import LAMP_RESOURCE_BY_OUTPUT
from robot_profiles.lamp import lamp_profile
from robot_sdk import Lamp
from robot_sdk.capabilities.compositions import GESTURES, nod, pulse
from robot_sdk.capabilities.definitions import Composition, Output
from runtime import Runtime
from runtime.behaviors.definition import Behavior
from runtime.behaviors.catalog import MOTION_AND_LIGHT
from runtime.resources import Access, ResourceBoard
from runtime.run import Run


class ResourceBoardTest(unittest.TestCase):
    def test_release_finishes_other_returns_after_one_lender_fails(self):
        board = ResourceBoard(("speaker", "other", "motion"))
        speaker = Mock(side_effect=[None, OSError("device unavailable")])
        other = Mock()
        for resource, switch in [("speaker", speaker), ("other", other)]:
            board.acquire(resource, {resource: Access.WRITE}, lend={resource: switch})
        claims = dict.fromkeys(("speaker", "other", "motion"), Access.WRITE)
        self.assertFalse(board.acquire("dance", claims, borrow={"speaker": ("speaker",), "other": ("other",)}))
        self.assertEqual(board.release("dance"), {"speaker": ["Could not return speaker: device unavailable"]})
        self.assertEqual(board.snapshot(), {"speaker": {}, "other": {"other": Access.WRITE}, "motion": {}})
        self.assertEqual([call.args for call in other.call_args_list], [(False,), (True,)])
        self.assertFalse(board.acquire("next", {"speaker": Access.WRITE}))
        self.assertEqual(board.release("next"), {})
        self.assertEqual(speaker.call_count, 2)

    def test_idle_writer_yields_to_readers_and_waits_for_the_last_release(self):
        now = 0
        board = ResourceBoard(("motion",), clock=lambda: now)
        board.acquire("idle", {"motion": Access.WRITE}, yields=("motion",))

        def retire(owner, *, yielding, handoff):
            self.assertTrue(yielding)
            board.release(owner, handoff=handoff)

        for reader in ("first", "second"):
            self.assertFalse(board.acquire(reader, {"motion": Access.READ}, retire=retire))
        board.release("first")
        self.assertIsNone(board.free_period("motion"))
        now = 12
        board.release("second", behavior="reader")
        self.assertEqual(board.free_period("motion").since, 12)
        self.assertEqual(board.free_period("motion").previous_behavior, "reader")

    def test_failed_lender_handoff_restores_previously_paused_lender_and_keeps_claims(self):
        board = ResourceBoard(("motion", "a", "b"))
        pause_idle = Mock()
        switch_a = Mock()
        switch_b = Mock(side_effect=RuntimeError("unavailable"))
        board.acquire("idle", {"motion": Access.WRITE}, yields=("motion",))
        claims = {"a": Access.WRITE, "b": Access.WRITE}
        board.acquire("voice", claims, lend={"a": switch_a, "b": switch_b})
        original = board.snapshot()
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            board.acquire("dance", {"motion": Access.WRITE, **claims}, borrow=dict.fromkeys(claims, ("voice",)), retire=pause_idle)
        self.assertEqual(board.snapshot(), original)
        self.assertEqual([item.args for item in switch_a.call_args_list], [(False,), (True,)])
        pause_idle.assert_not_called()

    def test_shared_reads_exclusive_writes_and_all_or_nothing_acquisition(self):
        board = ResourceBoard(("a", "b"))
        self.assertFalse(board.acquire("first", {"a": Access.READ}))
        self.assertFalse(board.acquire("second", {"a": Access.READ}))
        self.assertEqual(board.acquire("writer", {"b": Access.WRITE, "a": Access.WRITE}),
                         {"a": ["first", "second"]})
        self.assertEqual(board.snapshot()["b"], {})
        board.release("first")
        self.assertEqual(board.acquire("writer", {"a": Access.WRITE}), {"a": ["second"]})
        board.release("second")
        self.assertFalse(board.acquire("writer", {"a": Access.WRITE}))
        self.assertEqual(board.acquire("reader", {"a": Access.READ}), {"a": ["writer"]})


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.lamp = Lamp(lambda: self.now)
        self.runtime = Runtime(lamp_profile(self.lamp, hardware=None))

    def test_spin_holds_motion_from_neutral_preparation_through_sweep(self):
        rest = self.runtime.state()["joints_deg"]
        away = {"base.yaw": 60, "head.pitch": 10}
        self.now += self.runtime.run_behavior("move_joints", {"joints": away})["duration_s"]
        prep = max(1.5 * abs(angle - rest[joint]) / self.lamp.speeds[joint] for joint, angle in away.items())
        start = self.now
        run = self.runtime.run_behavior("spin")

        def phases():
            return [e["phase"] for e in self.runtime.activity()["events"]
                    if e["run_id"] == run["run_id"] and e["kind"] == "phase_started"]

        self.assertEqual(phases(), ["neutral"])
        self.now += prep / 2
        self.assertAlmostEqual(self.runtime.state()["joints_deg"]["base.yaw"], 30)
        self.assertEqual(self.runtime.run_behavior("nod")["error"]["owners"], {"lamp.motion": [run["run_id"]]})
        self.now = start + prep
        self.assertEqual(self.runtime.state()["joints_deg"], rest)
        self.assertEqual(phases(), ["neutral", "sweep"])
        self.assertEqual(self.runtime.resources()["lamp.motion"], {run["run_id"]: "write"})
        self.now += .5
        self.assertLess(self.runtime.state()["joints_deg"]["base.yaw"], 0)
        self.now = start + run["duration_s"]
        self.assertEqual(self.runtime.get(run["run_id"])["status"], "SUCCESS")
        self.assertTrue(self.runtime.state()["is_neutral"])
        self.assertEqual(phases(), ["neutral", "sweep"])
        run = self.runtime.run_behavior("spin")
        self.assertEqual(phases(), ["neutral", "sweep"])

    def test_canceling_spin_during_preparation_never_starts_the_sweep(self):
        self.now += self.runtime.run_behavior("droop")["duration_s"]
        run = self.runtime.run_behavior("spin")
        self.now += .1
        pose = self.runtime.state()["joints_deg"]
        self.assertEqual(self.runtime.cancel(run["run_id"])["status"], "CANCELED")
        self.now += run["duration_s"]
        self.assertEqual(self.runtime.state()["joints_deg"], pose)
        events = [e for e in self.runtime.activity()["events"] if e["run_id"] == run["run_id"]]
        self.assertEqual([e["kind"] for e in events], ["requested", "admitted", "phase_started", "canceled"])
        self.assertEqual(events[2]["phase"], "neutral")
        self.assertFalse(self.runtime.resources()["lamp.motion"])

    def test_acknowledge_keeps_one_owner_through_three_complete_sdk_nods(self):
        start = self.runtime.state()["joints_deg"]
        with patch.object(self.lamp, "execute", wraps=self.lamp.execute) as execute:
            run = self.runtime.run_behavior("acknowledge")
            self.assertNotIn("acknowledge", self.lamp.capabilities)
            self.assertAlmostEqual(run["duration_s"], 2.85)
            for cycle in range(3):
                self.now = cycle * 0.95
                blocked = self.runtime.run_behavior("curious")
                self.assertEqual(blocked["error"]["owners"], {"lamp.motion": [run["run_id"]]})
                self.assertAlmostEqual(self.runtime.state()["joints_deg"]["head.pitch"], start["head.pitch"])
                self.now += 0.45
                state = self.runtime.state()
                self.assertEqual(state["motion"], "nod")
                self.assertAlmostEqual(state["joints_deg"]["head.pitch"], start["head.pitch"] + 22)
            self.now = run["duration_s"]
            self.assertEqual(self.runtime.get(run["run_id"])["status"], "SUCCESS")
            self.assertEqual(self.runtime.state()["joints_deg"], start)
            self.assertEqual(self.runtime.resources()["lamp.motion"], {})
            self.assertEqual([call.args for call in execute.call_args_list], [("nod", {})] * 3)

    def test_acknowledge_catches_up_and_cancels_without_stopping_the_led(self):
        for effect in ("pulse", "blink"):
            with self.subTest(effect=effect):
                start = self.now
                nods = self.runtime.run_behavior("acknowledge")
                self.now = start + 1.4  # First refresh at the peak of the second nod.
                light = self.runtime.run_behavior(effect, {"cycles": 1})
                self.assertEqual(light["status"], "RUNNING")
                self.assertEqual(self.runtime.cancel(nods["run_id"])["status"], "CANCELED")
                frozen = self.runtime.state()
                self.assertEqual(frozen["light_effect"], effect)
                self.assertIsNone(frozen["motion"])
                self.assertEqual(self.runtime.resources(), {
                    "lamp.motion": {}, "lamp.led": {light["run_id"]: "write"}})
                self.now += 3
                self.assertEqual(self.runtime.state()["joints_deg"], frozen["joints_deg"])
                self.assertEqual(self.runtime.get(light["run_id"])["status"], "SUCCESS")

    def test_acknowledge_reconciles_all_cycles_after_a_gap_and_stop_is_terminal(self):
        run = self.runtime.run_behavior("acknowledge")
        self.now = 5
        self.assertEqual(self.runtime.cancel(run["run_id"])["status"], "SUCCESS")
        run = self.runtime.run_behavior("acknowledge")
        self.now += 1.2
        self.runtime.execute("stop", {})
        frozen = self.runtime.state()
        self.now += 3
        self.assertEqual(self.runtime.state(), frozen)
        self.assertEqual(self.runtime.get(run["run_id"])["status"], "CANCELED")

    def test_later_nod_failure_releases_motion_and_preserves_an_active_pulse(self):
        run = self.runtime.run_behavior("acknowledge")
        light = self.runtime.run_behavior("pulse", {"cycles": 1})
        self.now = 1.1
        with patch.object(self.lamp, "execute", side_effect=RuntimeError("driver failed")), \
                self.assertLogs("runtime.controller", level="ERROR"):
            failed = self.runtime.get(run["run_id"])
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(failed["error"]["code"], "EXECUTION_FAILED")
        self.assertEqual(self.runtime.resources(), {
            "lamp.motion": {}, "lamp.led": {light["run_id"]: "write"}})
        self.assertEqual(self.runtime.run_behavior("nod")["status"], "RUNNING")

    def test_behavior_repetition_counts_and_motion_ownership(self):
        for name, resource, count in (("pulse", "lamp.led", 3), ("blink", "lamp.led", 3),
                                      ("spin", "lamp.motion", 1), ("curious", "lamp.motion", 1)):
            with self.subTest(behavior=name):
                lamp = Lamp(lambda: self.now)
                runtime = Runtime(lamp_profile(lamp, hardware=None))
                start = self.now
                initial = runtime.state()
                single = Lamp(lambda: 0).execute(name, {})["duration_s"]
                with patch.object(lamp, "execute", wraps=lamp.execute) as execute:
                    run = runtime.run_behavior(name)
                    self.assertAlmostEqual(run["duration_s"], count * single)
                    for cycle in range(count):
                        self.now = start + (cycle + 0.5) * single
                        self.assertEqual(runtime.resources()[resource], {run["run_id"]: "write"})
                        self.assertEqual(execute.call_count, cycle + 1)
                        blocked = runtime.run_behavior(name)
                        self.assertEqual(blocked["error"]["owners"], {resource: [run["run_id"]]})
                    self.now = start + run["duration_s"]
                    self.assertEqual(runtime.get(run["run_id"])["status"], "SUCCESS")
                    self.assertEqual([call.args for call in execute.call_args_list], [(name, {})] * count)
                    self.assertEqual(runtime.resources()[resource], {})
                    self.assertEqual(runtime.state(), initial)

    def test_repeated_light_can_outlast_acknowledgement(self):
        nods = self.runtime.run_behavior("acknowledge")
        pulses = self.runtime.run_behavior("pulse")
        self.now = 3
        self.assertEqual(self.runtime.get(nods["run_id"])["status"], "SUCCESS")
        self.assertEqual(self.runtime.state()["light_effect"], "pulse")
        self.assertEqual(self.runtime.resources(), {
            "lamp.motion": {}, "lamp.led": {pulses["run_id"]: "write"}})
        self.assertEqual(self.runtime.cancel(pulses["run_id"])["status"], "CANCELED")
        frozen = self.runtime.state()
        self.now = 7
        self.assertEqual(self.runtime.state(), frozen)

    def test_new_composition_is_exposed_when_selected_by_the_profile(self):
        wave = Composition("wave", {Output.MOTION: nod, Output.LIGHT: pulse})
        with patch.dict(GESTURES, wave=wave):
            lamp = Lamp(lambda: self.now)
        self.assertNotIn("wave", lamp_profile(lamp, hardware=None).behaviors)
        runtime = Runtime(lamp_profile(lamp, hardware=None, repertoire={"wave": Behavior("wave", requires=MOTION_AND_LIGHT)}))
        self.assertIn("wave", lamp.capabilities)
        claims = runtime.actions["run_behavior"]["behaviors"]["wave"]["claims"]
        self.assertEqual(claims, {"lamp.motion": "write", "lamp.led": "write"})
        run = runtime.run_behavior("wave")
        self.assertEqual((run["claims"], run["status"]), (claims, "RUNNING"))
        self.assertEqual(runtime.state()["motion"], "wave")
        self.assertEqual(runtime.state()["light_effect"], "wave")

    def test_runtime_can_serialize_independent_sdk_outputs(self):
        with patch.dict(LAMP_RESOURCE_BY_OUTPUT, {Output.LIGHT: "lamp.motion"}):
            runtime = Runtime(lamp_profile(self.lamp, hardware=None))
            pulse_run = runtime.run_behavior("pulse", {"cycles": 1})
            blocked = runtime.run_behavior("nod")
            self.assertEqual(blocked["error"]["owners"], {"lamp.motion": [pulse_run["run_id"]]})
            self.now = 0.2
            self.assertEqual(runtime.get(pulse_run["run_id"])["status"], "RUNNING")
            runtime.cancel(pulse_run["run_id"])
            self.assertIsNone(runtime.state()["light_effect"])
            self.assertEqual(runtime.run_behavior("nod")["status"], "RUNNING")

    def configure_detected_face(self):
        hardware = HardwareAdapter((), latest_frame=Mock())
        with patch("perception.face_detection.FaceDetector.latest_target",
                   return_value={"x": .7, "y": .4, "aspect": 4/3}):
            self.runtime = Runtime(lamp_profile(self.lamp, hardware=hardware))
        self.addCleanup(self.runtime.close)

    def test_greet_never_starts_motion_when_led_is_busy(self):
        self.configure_detected_face()
        pose = self.runtime.state()["joints_deg"]
        pulse = self.runtime.run_behavior("pulse", {"cycles": 1})
        greet = self.runtime.run_behavior("greet_person")
        self.assertEqual(greet["status"], "FAILED")
        self.assertEqual(greet["claims"], {"lamp.motion": "write", "lamp.led": "write"})
        self.assertEqual(greet["error"], {"code": "RESOURCE_BUSY", "owners": {"lamp.led": [pulse["run_id"]]}})
        self.now = 0.2
        state = self.runtime.state()
        self.assertEqual(state["joints_deg"], pose)
        self.assertIsNone(state["motion"])
        self.assertEqual(state["light_effect"], "pulse")
        self.assertEqual(self.runtime.resources(), {"camera.rgb": {}, "lamp.motion": {}, "lamp.led": {pulse["run_id"]: "write"}})

    def test_greet_holds_both_claims_until_longer_track_ends(self):
        self.configure_detected_face()
        start = self.runtime.state()
        run = self.runtime.run_behavior("greet_person")
        owner = {run["run_id"]: "write"}
        self.now = 0.25
        state = self.runtime.state()
        self.assertNotEqual(state["joints_deg"]["head.pitch"], start["joints_deg"]["head.pitch"])
        self.assertEqual(state["led"], start["led"])
        self.now = 1.35
        self.assertEqual(self.runtime.state()["led"]["brightness"], 0)
        self.now = 1.8
        self.assertIsNone(self.runtime.state()["light_effect"])
        self.assertEqual(self.runtime.resources(), {"camera.rgb": {}, "lamp.motion": owner, "lamp.led": owner})
        self.now = run["duration_s"]
        self.assertEqual(self.runtime.get(run["run_id"])["status"], "SUCCESS")
        self.assertEqual(self.runtime.state(), start)
        self.assertEqual(self.runtime.resources(), {"camera.rgb": {}, "lamp.motion": {}, "lamp.led": {}})

    def test_cancel_greet_freezes_and_releases_both_outputs(self):
        self.configure_detected_face()
        run = self.runtime.run_behavior("greet_person")
        self.now = 0.25
        self.assertEqual(self.runtime.cancel(run["run_id"])["status"], "CANCELED")
        frozen = self.runtime.state()
        self.now = 3
        self.assertEqual(self.runtime.state(), frozen)
        self.assertEqual(self.runtime.resources(), {"camera.rgb": {}, "lamp.motion": {}, "lamp.led": {}})

    def test_shy_dims_relative_to_current_brightness_and_holds_both_claims(self):
        self.runtime.run_behavior("set_light", {"brightness": 0.4})
        start = self.runtime.state()
        run = self.runtime.run_behavior("shy")
        self.now = 1.0
        self.assertAlmostEqual(self.runtime.state()["led"]["brightness"], 0.14)
        for action, args, resource in (
            ("run_behavior", {"name": "blink", "arguments": {"cycles": 1}}, "lamp.led"),
            ("run_behavior", {"name": "curious"}, "lamp.motion"),
        ):
            blocked = self.runtime.execute(action, args)
            self.assertEqual(blocked["error"]["owners"], {resource: [run["run_id"]]})
        self.now = run["duration_s"]
        self.assertEqual(self.runtime.get(run["run_id"])["status"], "SUCCESS")
        self.assertEqual(self.runtime.state(), start)

    def test_cancel_freezes_only_owned_channel_and_stale_cancel_is_harmless(self):
        nod = self.runtime.run_behavior("nod")
        pulse = self.runtime.run_behavior("pulse", {"cycles": 1})
        self.now = 0.2
        before = self.runtime.state()
        self.assertEqual(self.runtime.cancel(nod["run_id"])["status"], "CANCELED")
        self.now = 0.4
        state = self.runtime.state()
        self.assertEqual(state["joints_deg"], before["joints_deg"])
        self.assertNotEqual(state["led"], before["led"])
        gesture = self.runtime.run_behavior("curious")
        self.runtime.cancel(nod["run_id"])
        self.runtime.cancel(pulse["run_id"])
        brightness = self.runtime.state()["led"]
        self.now = 1.5
        self.assertEqual(self.runtime.state()["led"], brightness)
        self.assertEqual(self.runtime.get(gesture["run_id"])["status"], "RUNNING")

    def test_duration_completion_and_late_cancellation(self):
        run = self.runtime.run_behavior("move_joints", {"joints": {"base.yaw": 120}, "duration_s": 0})
        self.assertGreater(run["duration_s"], 1)
        self.now = run["duration_s"]
        self.assertEqual(self.runtime.cancel(run["run_id"])["status"], "SUCCESS")
        self.assertEqual(self.runtime.resources()["lamp.motion"], {})
        light = self.runtime.run_behavior("set_light", {"brightness": 0.6})
        self.assertEqual(light["status"], "SUCCESS")
        self.assertEqual(self.runtime.resources()["lamp.led"], {})

    def test_invalid_internal_transitions_raise_and_leave_state_intact(self):
        board = ResourceBoard(("lamp.motion",))
        binding = self.runtime.profile.bindings["nod"]
        run = Run("nod", {}, binding, 1, {}, board)
        with self.assertRaises(TransitionNotAllowed):
            run.complete()
        self.assertTrue(run.acquiring.is_active)
        run.admit([])
        with self.assertRaises(TransitionNotAllowed):
            run.start()
        self.assertTrue(board.owns(run.run_id, "lamp.motion"))
        run.complete()
        with self.assertRaises(TransitionNotAllowed):
            run.cancel()
        self.assertTrue(run.success.is_active)

    def test_cancel_of_archived_runs_returns_original_receipt_without_new_events(self):
        success = self.runtime.run_behavior("set_light", {"brightness": 0.5})
        nod = self.runtime.run_behavior("nod")
        failed = self.runtime.run_behavior("nod")
        canceled = self.runtime.cancel(nod["run_id"])
        self.assertIn("by request", canceled["message"])
        self.assertIsNone(canceled["error"])
        cursor = self.runtime.activity()["sequence"]
        for receipt in (success, failed, canceled):
            with self.subTest(status=receipt["status"]):
                self.assertEqual(self.runtime.execute("cancel_run", {"run_id": receipt["run_id"]}), receipt)
        self.assertIsNone(self.runtime.activity(cursor))

    def test_stop_and_shutdown_report_the_cancel_source_in_the_trace(self):
        for reason in ("by the stop command", "during runtime shutdown"):
            with self.subTest(reason=reason):
                run = self.runtime.run_behavior("nod")
                if reason == "by the stop command":
                    self.runtime.execute("stop", {})
                else:
                    self.runtime.close()
                receipt = self.runtime.get(run["run_id"])
                self.assertEqual(receipt["status"], "CANCELED")
                self.assertIn(reason, receipt["message"])
                event, = [e for e in self.runtime.activity()["events"]
                          if e["run_id"] == run["run_id"] and e["kind"] == "canceled"]
                self.assertEqual(event["message"], receipt["message"])

    def test_sdk_timeout_and_cleanup_failure_keep_both_reasons(self):
        with patch.object(self.lamp, "execute", side_effect=TimeoutError()), \
                patch.object(self.lamp, "freeze", side_effect=OSError("driver unavailable")), \
                self.assertLogs("runtime.controller", level="ERROR"):
            run = self.runtime.run_behavior("nod")
        self.assertEqual(run["error"], {"code": "EXECUTION_FAILED",
                         "message": "Operation timed out. Could not cancel SDK work: driver unavailable"})
        self.assertEqual(self.runtime.activity()["events"][-1]["message"], run["message"])
        self.assertFalse(any(self.runtime.resources().values()))

    def test_sdk_failure_releases_its_resources(self):
        with patch.object(self.lamp, "execute", side_effect=RuntimeError("driver failed")), \
                self.assertLogs("runtime.controller", level="ERROR"):
            failed = self.runtime.run_behavior("nod")
        self.assertEqual(failed["status"], "FAILED")
        self.assertEqual(failed["error"]["code"], "EXECUTION_FAILED")
        self.assertEqual(self.runtime.resources()["lamp.motion"], {})
        self.assertEqual(self.runtime.run_behavior("nod")["status"], "RUNNING")

    def test_history_eviction_preserves_active_owner(self):
        self.runtime.history_limit = 2
        pulse = self.runtime.run_behavior("pulse", {"cycles": 1})
        attempts = [self.runtime.run_behavior("shy") for _ in range(3)]
        self.assertTrue(all(run["error"]["code"] == "RESOURCE_BUSY" for run in attempts))
        with self.assertRaises(KeyError):
            self.runtime.get(attempts[0]["run_id"])
        self.assertEqual(self.runtime.get(pulse["run_id"])["status"], "RUNNING")

    def test_activity_window_keeps_current_owners_after_old_events_expire(self):
        nod = self.runtime.run_behavior("nod")
        cursor = self.runtime.activity()["sequence"]
        self.assertIsNone(self.runtime.activity(cursor))
        for _ in range(90):
            self.runtime.run_behavior("set_light", {"brightness": 0.5})
        snapshot = self.runtime.activity(cursor)
        self.assertTrue(snapshot["reset"])
        self.assertEqual(len(snapshot["events"]), 256)
        self.assertEqual([event["sequence"] for event in snapshot["events"]],
                         list(range(snapshot["first_sequence"], snapshot["sequence"] + 1)))
        self.assertEqual(snapshot["resources"]["lamp.motion"][0]["run_id"], nod["run_id"])
        self.assertEqual(snapshot["resources"]["lamp.led"], [])

    def test_simultaneous_motion_requests_have_one_owner(self):
        barrier = threading.Barrier(6)

        def submit(_):
            barrier.wait(timeout=3)
            return self.runtime.run_behavior("nod")

        with ThreadPoolExecutor(6) as pool:
            runs = list(pool.map(submit, range(6)))
        winners = [r["run_id"] for r in runs if r["status"] == "RUNNING"]
        self.assertEqual(len(winners), 1)
        for run in runs:
            if run["run_id"] not in winners:
                self.assertEqual(run["error"], {"code": "RESOURCE_BUSY", "owners": {"lamp.motion": winners}})
