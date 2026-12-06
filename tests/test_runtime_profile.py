import unittest
from dataclasses import replace
from unittest.mock import Mock

from contracts.action_schema import fields
from runtime import Runtime
from runtime.behaviors import Behavior, supported_behaviors
from runtime.bindings import Binding
from runtime.profile import RobotProfile
from runtime.resources import Access


class RuntimeProfileTest(unittest.TestCase):
    def test_startup_behaviors_are_validated_without_starting_an_embedded_runtime(self):
        binding = Binding("Toggle", fields({"on": {"type": "boolean"}}, required=["on"]),
                          {}, Mock(), Mock(), Mock())
        profile = RobotProfile(lambda: 0, dict, (), {"toggle": binding}, {"toggle": Behavior("toggle")},
                               startup_behaviors=(("toggle", {"on": True}),))
        runtime = Runtime(profile)
        self.addCleanup(runtime.close)
        binding.start.assert_not_called()
        for action, message in [("unknown", "Unknown behavior"), ("toggle", "missing.*on")]:
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, message):
                Runtime(replace(profile, startup_behaviors=((action, {}),)))

    def test_behavior_requires_a_bound_capability_and_resources_from_the_robot(self):
        binding = Binding("Read sensor", fields({}), {"sensor": Access.READ}, Mock(), Mock(), Mock())
        profile = RobotProfile(lambda: 0, dict, (), {"read": binding}, {"read": Behavior("read")})
        with self.assertRaisesRegex(ValueError, "unknown resources"):
            Runtime(profile)
        with self.assertRaisesRegex(ValueError, "missing capability"):
            Runtime(replace(profile, resources=("sensor",), behaviors={"observe": Behavior("detect")}))

    def test_boolean_binding_is_validated_before_execution(self):
        start = Mock(return_value=0.0)
        binding = Binding("Toggle", fields({"on": {"type": "boolean"}}, required=["on"]),
                          {}, start, lambda state: False, lambda: None)
        profile = RobotProfile(lambda: 0, dict, (), {"toggle": binding}, {"toggle": Behavior("toggle")})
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
        profile = RobotProfile(lambda: 0, dict, (), {"configure": binding}, {"configure": Behavior("configure")})
        with self.assertRaisesRegex(ValueError, r"configure\.settings\.modes: unsupported schema type 'array'"):
            Runtime(profile)

    def test_another_sdk_can_acknowledge_with_its_own_commands_state_and_resources(self):
        now = 0
        finish = 0

        def dip_antenna(arguments, start_at):
            nonlocal finish
            finish = start_at + 0.25
            return 0.25

        def hold_antenna():
            nonlocal finish
            finish = now

        dip = Mock(wraps=dip_antenna)
        bindings = {"nod": Binding("Dip antenna", fields({}), {"antenna": Access.WRITE},
                                   dip, lambda state: state["moving"], hold_antenna)}
        profile = RobotProfile(clock=lambda: now, state=lambda: {"moving": now < finish},
                               resources=("antenna",), bindings=bindings, behaviors=supported_behaviors(bindings))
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
        self.assertEqual([call.args for call in dip.call_args_list], [({}, t) for t in (0, 0.25, 0.5)])
        self.assertEqual(runtime.cancel(run["run_id"])["status"], "CANCELED")
        self.assertEqual(runtime.state(), {"moving": False})
        self.assertEqual(runtime.resources(), {"antenna": {}})
