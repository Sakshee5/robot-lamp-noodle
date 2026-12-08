import unittest
from dataclasses import replace
from unittest.mock import Mock

from contracts.action_schema import fields
from contracts.preconditions import CheckResult
from contracts.resource_names import BODY_MOTION
from runtime import Runtime
from runtime.behaviors.definition import Behavior, supported_behaviors
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS
from runtime.bindings import Binding
from runtime.profile import RobotProfile
from runtime.resources import Access
from runtime.triggers import Schedule, StartPolicy


class RuntimeProfileTest(unittest.TestCase):
    def test_failed_handoff_rollback_closes_only_the_lender_that_could_not_resume(self):
        switches = {"first": Mock(), "speaker": Mock(side_effect=[None, OSError("speaker offline")]),
                    "last": Mock(side_effect=OSError("device would not pause"))}
        bindings = {}
        behaviors = {}
        for resource, switch in switches.items():
            claims = {resource: Access.WRITE}
            bindings[resource] = Binding(resource, fields({}), claims, Mock(return_value=None),
                                         Mock(return_value=True), Mock(), lend={resource: switch})
            behaviors[resource] = Behavior(resource, requires=claims, lends=(resource,))
        claims = dict.fromkeys(switches, Access.WRITE)
        bindings["borrow"] = Binding("Borrow", fields({}), claims, Mock(), Mock(), Mock())
        behaviors["borrow"] = Behavior("borrow", requires=claims, borrow={resource: (resource,) for resource in claims})
        runtime = Runtime(RobotProfile(lambda: 0, dict, tuple(claims), bindings, behaviors))
        self.addCleanup(runtime.close)
        owners = {name: runtime.run_behavior(name)["run_id"] for name in switches}
        with self.assertLogs("runtime.controller", level="ERROR"):
            receipt = runtime.run_behavior("borrow")
        self.assertEqual(receipt["status"], "FAILED")
        self.assertIn("device would not pause", receipt["message"])
        self.assertIn("Could not return speaker: speaker offline", receipt["message"])
        self.assertEqual(runtime.get(owners["speaker"])["error"]["code"], "RESOURCE_RETURN_FAILED")
        self.assertEqual(runtime.resources(), {"first": {owners["first"]: "write"}, "speaker": {},
                                               "last": {owners["last"]: "write"}})
        self.assertEqual([call.args for call in switches["first"].call_args_list], [(False,), (True,)])
        bindings["borrow"].start.assert_not_called()

    def test_replacement_checks_the_original_lender_and_every_new_claim(self):
        motion = {"joints": Access.WRITE}
        light = {"lamp": Access.WRITE}
        switch = Mock()
        rules = {
            "tracking": Behavior("tracking", requires=motion, lends=("joints",)),
            "other_tracker": Behavior("other_tracker", requires=motion, lends=("joints",)),
            "first": Behavior("first", requires=motion, borrow={"joints": ("tracking",)}),
            "wrong_peer": Behavior("wrong_peer", requires=motion, replace={"joints": ("first",)},
                                   borrow={"joints": ("other_tracker",)}),
            "second": Behavior("second", requires={**motion, **light}, replace={"joints": ("first",)},
                               borrow={"joints": ("tracking",)}),
            "light": Behavior("light", requires=light),
        }
        bindings = {name: Binding(name, fields({}), spec.requires, Mock(return_value=None), Mock(return_value=True),
                                  Mock(), lend={resource: switch for resource in spec.lends})
                    for name, spec in rules.items()}
        runtime = Runtime(RobotProfile(lambda: 0, dict, ("joints", "lamp"), bindings, rules))
        self.addCleanup(runtime.close)
        tracking = runtime.run_behavior("tracking")["run_id"]
        first = runtime.run_behavior("first")["run_id"]
        self.assertEqual(runtime.run_behavior("wrong_peer")["error"]["owners"], {"joints": [tracking]})
        light = runtime.run_behavior("light")["run_id"]
        self.assertEqual(runtime.run_behavior("second")["error"]["owners"], {"lamp": [light]})
        bindings["first"].cancel.assert_not_called()
        switch.assert_called_once_with(False)
        runtime.cancel(light)
        bindings["second"].start.side_effect = OSError("driver offline")
        with self.assertLogs("runtime.controller"):
            failed = runtime.run_behavior("second")
        self.assertEqual(failed["error"]["code"], "EXECUTION_FAILED")
        self.assertEqual(runtime.get(first)["status"], "CANCELED")
        self.assertEqual(runtime.resources(), {"joints": {tracking: "write"}, "lamp": {}})
        self.assertEqual([c.args for c in switch.call_args_list], [(False,), (True,)])

    def test_yielding_a_run_transfers_its_other_loan_only_after_its_driver_stops(self):
        motion = {"joints": Access.WRITE}
        both = {**motion, "speaker": Access.WRITE}
        switch = Mock()
        tracking = Binding("Track", fields({}), motion, Mock(return_value=None), Mock(return_value=True),
                           Mock(), lend={"joints": switch})
        lower = Binding("Audio gesture", fields({}), both, Mock(return_value=None), Mock(return_value=True),
                        Mock(side_effect=OSError("cannot stop")))
        upper = replace(lower, start=Mock(return_value=None), cancel=Mock())
        borrow = {"joints": ("tracking",)}
        rules = {"tracking": Behavior("tracking", requires=motion, lends=("joints",)),
                 "lower": Behavior("lower", requires=both, yields=("speaker",), borrow=borrow),
                 "upper": Behavior("upper", requires=both, borrow=borrow)}
        runtime = Runtime(RobotProfile(lambda: 0, dict, tuple(both),
                                       {"tracking": tracking, "lower": lower, "upper": upper}, rules))
        self.addCleanup(runtime.close)
        owner = runtime.run_behavior("tracking")["run_id"]
        outgoing = runtime.run_behavior("lower")["run_id"]
        with self.assertLogs("runtime.controller"):
            self.assertEqual(runtime.run_behavior("upper")["status"], "FAILED")
        self.assertEqual(runtime.resources()["joints"], {outgoing: "write"})
        upper.start.assert_not_called()
        lower.cancel.side_effect = None
        incoming = runtime.run_behavior("upper")
        self.assertEqual(incoming["status"], "RUNNING")
        self.assertEqual(runtime.get(outgoing)["status"], "CANCELED")
        switch.assert_called_once_with(False)
        runtime.cancel(incoming["run_id"])
        self.assertEqual(runtime.resources()["joints"], {owner: "write"})

    def test_failed_retirement_returns_the_inherited_loan_without_starting_the_successor(self):
        claims = {"joints": Access.WRITE}
        switch = Mock()
        tracking = Binding("Tracking", fields({}), claims, Mock(return_value=None), Mock(return_value=True),
                           Mock(), lend={"joints": switch})
        dance = Binding("Dance", fields({}), claims, Mock(return_value=None), Mock(return_value=True),
                        Mock(side_effect=OSError("could not stop playback")))
        rules = {"tracking": Behavior("tracking", requires=claims, lends=("joints",)),
                 "dance": Behavior("dance", requires=claims, borrow={"joints": ("tracking",)}, cancel_existing=True)}
        runtime = Runtime(RobotProfile(lambda: 0, dict, ("joints",), {"tracking": tracking, "dance": dance}, rules))
        self.addCleanup(runtime.close)
        lender = runtime.run_behavior("tracking")["run_id"]
        outgoing = runtime.run_behavior("dance")["run_id"]
        with self.assertLogs("runtime.controller"):
            incoming = runtime.run_behavior("dance")
        self.assertEqual(runtime.get(outgoing)["status"], "FAILED")
        self.assertEqual(incoming["status"], "FAILED")
        dance.start.assert_called_once()
        self.assertEqual(runtime.resources()["joints"], {lender: "write"})
        self.assertEqual([c.args for c in switch.call_args_list], [(False,), (True,)])

    def test_scheduled_replacement_requires_opt_in_and_a_passing_precondition(self):
        claims = {"antenna": Access.WRITE}
        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                now = 0
                check = Mock(return_value=CheckResult(False, {}, reason="target unavailable"))
                track = Binding("Track", fields({}), claims, Mock(return_value=None), Mock(return_value=True), Mock())
                aim = replace(track, cancel=Mock(), start=Mock(return_value=None), checks={"visible": check})
                rules = {"tracking": Behavior("tracking", requires=claims),
                         "aim": Behavior("aim", requires=claims, replace={"antenna": ("tracking", "absent")},
                                         interrupt_on=("explicit", "schedule") if allowed else ("explicit",),
                                         preconditions={"visible": True})}
                runtime = Runtime(RobotProfile(lambda: now, dict, ("antenna",), {"tracking": track, "aim": aim},
                                               rules, starts={"aim": StartPolicy(schedule=Schedule(1))}))
                self.addCleanup(runtime.close)
                owner = runtime.run_behavior("tracking")["run_id"]
                now = 1
                self.assertEqual(runtime.resources()["antenna"], {owner: "write"})
                track.cancel.assert_not_called()
                self.assertEqual(runtime.activity()["events"][-1]["error_code"],
                                 "PRECONDITION_FAILED" if allowed else "RESOURCE_BUSY")
                check.return_value = CheckResult(True, {})
                now = 2
                self.assertEqual(runtime.get(owner)["status"], "CANCELED" if allowed else "RUNNING")
                self.assertEqual(aim.start.call_count, int(allowed))

    def test_immediate_run_reports_final_observation_error_before_becoming_terminal(self):
        claims = {"sensor": Access.READ}
        binding = Binding("Sample", fields({}), claims, Mock(return_value=0), Mock(return_value=False), Mock(),
                          observations={"sample": Mock(side_effect=OSError("sensor disconnected"))})
        behavior = Behavior("sample", requires=claims, emits=("sample",))
        runtime = Runtime(RobotProfile(lambda: 0, dict, ("sensor",), {"sample": binding}, {"sample": behavior}))
        self.addCleanup(runtime.close)
        receipt = runtime.run_behavior("sample")
        self.assertEqual(receipt["status"], "FAILED")
        self.assertIn("Could not collect final observations: sensor disconnected", receipt["message"])
        self.assertEqual(runtime.resources(), {"sensor": {}})
        self.assertEqual(runtime.cancel(receipt["run_id"]), receipt)

    def test_startup_behaviors_are_validated_without_starting_an_embedded_runtime(self):
        binding = Binding("Toggle", fields({"on": {"type": "boolean"}}, required=["on"]),
                          {}, Mock(), Mock(), Mock())
        profile = RobotProfile(lambda: 0, dict, (), {"toggle": binding}, {"toggle": Behavior("toggle", requires={})},
                               starts={"toggle": StartPolicy(launch={"on": True})})
        runtime = Runtime(profile)
        self.addCleanup(runtime.close)
        binding.start.assert_not_called()
        for action, message in [("unknown", "Unknown behavior"), ("toggle", "missing.*on")]:
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, message):
                Runtime(replace(profile, starts={action: StartPolicy(launch={})}))

    def test_behavior_requires_a_bound_capability_and_resources_from_the_robot(self):
        binding = Binding("Read sensor", fields({}), {"sensor": Access.READ}, Mock(), Mock(), Mock())
        profile = RobotProfile(lambda: 0, dict, (), {"read": binding}, {"read": Behavior("read", requires={"sensor": Access.READ})})
        with self.assertRaisesRegex(ValueError, "unknown resources"):
            Runtime(profile)
        with self.assertRaisesRegex(ValueError, "missing capability"):
            Runtime(replace(profile, resources=("sensor",), behaviors={"observe": Behavior("detect", requires={"sensor": Access.READ})}))

    def test_operation_resource_access_and_event_handlers_must_match_the_definition(self):
        voice = BUILTIN_BEHAVIORS["voice_session"]
        claims = dict(voice.requires)
        binding = Binding("Conversation", fields({}), claims, Mock(), Mock(), Mock(),
                          lend={"audio.output": Mock()}, on_observation={"face_alert": Mock()})
        repertoire = {"talk": voice}
        self.assertIn("talk", supported_behaviors(repertoire, {"voice_session": binding}, claims))
        for label, bindings, resources in (
            ("missing operation", {"audio": binding}, claims),
            ("absent microphone", {"voice_session": binding}, ("audio.output",)),
            ("read-only microphone", {"voice_session": replace(binding, claims={**claims, "audio.input": Access.READ})}, claims),
            ("no speaker handoff", {"voice_session": replace(binding, lend={})}, claims),
            ("no event handler", {"voice_session": replace(binding, on_observation={})}, claims),
        ):
            with self.subTest(label=label):
                self.assertEqual(supported_behaviors(repertoire, bindings, resources), {})
        invalid = RobotProfile(lambda: 0, dict, tuple(claims),
                               {"voice_session": replace(binding, on_observation={})}, repertoire)
        with self.assertRaisesRegex(ValueError, "talk.*requirements"):
            Runtime(invalid)

    def test_boolean_binding_is_validated_before_execution(self):
        start = Mock(return_value=0.0)
        binding = Binding("Toggle", fields({"on": {"type": "boolean"}}, required=["on"]),
                          {}, start, lambda state: False, lambda: None)
        profile = RobotProfile(lambda: 0, dict, (), {"toggle": binding}, {"toggle": Behavior("toggle", requires={})})
        runtime = Runtime(profile)
        for value in ("yes", 1, None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "arguments.on"):
                runtime.run_behavior("toggle", {"on": value})
        start.assert_not_called()
        for value in (False, True):
            run = runtime.run_behavior("toggle", {"on": value})
            self.assertEqual(run["status"], "SUCCESS")
            start.assert_called_with({"on": value}, 0)

    def test_unsupported_nested_schema_fails_at_catalog_construction(self):
        parameters = fields({"settings": fields({"modes": {"type": "array"}})})
        binding = Binding("Configure", parameters, {}, Mock(), Mock(), Mock())
        profile = RobotProfile(lambda: 0, dict, (), {"configure": binding}, {"configure": Behavior("configure", requires={})})
        with self.assertRaisesRegex(ValueError, r"configure\.settings\.modes: unsupported schema type 'array'"):
            Runtime(profile)

    def test_another_sdk_can_acknowledge_with_its_own_commands_state_and_resources(self):
        now = 0
        finish = 0

        def dip_antenna(*, when):
            nonlocal finish
            finish = when + 0.25
            return finish

        def hold_antenna():
            nonlocal finish
            finish = now

        dip = Mock(wraps=dip_antenna)
        # The vendor SDK takes a timestamp and returns an absolute finish time.
        def start_nod(arguments, start_at):
            return dip(when=start_at) - start_at

        bindings = {"nod": Binding("Dip antenna", fields({}), {"antenna": Access.WRITE},
                                   start_nod, lambda state: state["moving"], hold_antenna)}
        repertoire = {"acknowledge": BUILTIN_BEHAVIORS["acknowledge"], "spin": BUILTIN_BEHAVIORS["spin"]}
        behaviors = supported_behaviors(repertoire, bindings, ("antenna",), resource_map={BODY_MOTION: "antenna"})
        profile = RobotProfile(clock=lambda: now, state=lambda: {"moving": now < finish},
                               resources=("antenna",), bindings=bindings, behaviors=behaviors)
        runtime = Runtime(profile)
        catalog = runtime.actions["run_behavior"]
        self.assertEqual(catalog["parameters"]["properties"]["name"]["enum"], ["acknowledge"])
        self.assertEqual(catalog["behaviors"]["acknowledge"]["claims"], {"antenna": "write"})
        with self.assertRaises(ValueError):
            runtime.run_behavior("spin")
        run = runtime.run_behavior("acknowledge")
        self.assertEqual(run["duration_s"], 0.75)
        now = 0.5
        self.assertEqual(runtime.resources(), {"antenna": {run["run_id"]: "write"}})
        self.assertEqual([call.kwargs for call in dip.call_args_list], [{"when": t} for t in (0, 0.25, 0.5)])
        self.assertEqual(runtime.cancel(run["run_id"])["status"], "CANCELED")
        self.assertEqual(runtime.state(), {"moving": False})
        self.assertEqual(runtime.resources(), {"antenna": {}})
