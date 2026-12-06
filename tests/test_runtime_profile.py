import unittest
from dataclasses import replace
from unittest.mock import Mock

from contracts.action_schema import fields
from contracts.resource_names import BODY_MOTION
from runtime import Runtime
from runtime.behaviors.definition import Behavior, supported_behaviors
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS
from runtime.bindings import Binding
from runtime.profile import RobotProfile
from runtime.resources import Access
from runtime.triggers import StartPolicy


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
        bindings["borrow"] = Binding("Borrow", fields({}), claims, Mock(), Mock(), Mock(), borrow=frozenset(claims))
        behaviors["borrow"] = Behavior("borrow", requires=claims, optional_borrow=tuple(claims))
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
