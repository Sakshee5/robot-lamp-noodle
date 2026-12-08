from dataclasses import fields, replace
from pathlib import Path
from shutil import which
import subprocess
from unittest import TestCase, skipUnless
from xml.etree import ElementTree

from perception.object_detection import DEFAULT_MODEL
from robot_profiles.lamp import lamp_profile
from scripts.render_behavior_diagram import diagram_dot


def svg_text(svg):
    root = ElementTree.fromstring(svg)
    return [node.text for node in root.findall(".//{http://www.w3.org/2000/svg}text")]


class BehaviorDiagramTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = lamp_profile(object_model=DEFAULT_MODEL)

    def test_example_includes_all_declared_fields_and_peers(self):
        example = Path(__file__).resolve().parents[1] / "docs/behavior_diagrams/follow_object.svg"
        labels = svg_text(example.read_bytes())
        behavior = self.profile.behaviors["follow_object"]
        for field in fields(behavior):
            self.assertTrue(any(field.name in label for label in labels), field.name)
        for peer in behavior.replace["lamp.motion"]:
            self.assertIn(peer, " ".join(labels))
        for label in ("[error]", "[cancel_reason]", "otherwise", "next_cycle (internal)"):
            self.assertIn(label, labels)

    @skipUnless(which("dot"), "Graphviz is needed to render SVGs")
    def test_catalog_renders_and_example_matches_current_definition(self):
        for name in self.profile.behaviors:
            with self.subTest(name=name):
                dot = diagram_dot(name, self.profile)
                svg = subprocess.check_output(["dot", "-Tsvg"], input=dot.encode())
                labels = svg_text(svg)
                self.assertIn(name, labels)
                if name == "follow_object":
                    example = Path(__file__).resolve().parents[1] / "docs/behavior_diagrams/follow_object.svg"
                    self.assertCountEqual(labels, svg_text(example.read_bytes()))

    def test_preset_arguments_and_escaped_text(self):
        behavior = replace(self.profile.behaviors["speak"], arguments={"text": "one < two & three"})
        profile = replace(self.profile, behaviors={"speech": behavior})
        diagram = diagram_dot("speech", profile)
        self.assertIn("one &lt; two &amp; three", diagram)
        self.assertNotIn("caller supplies arguments", diagram)

    def test_follow_target_selection_and_resource_outcomes(self):
        diagram = diagram_dot("follow_object", self.profile)
        for edge in ("request -> prepare", "prepare -> rejected", "prepare -> reuse", "prepare -> claims",
                     "claims -> grant", "claims -> busy", "claims -> yielding", "claims -> retire",
                     "retire -> grant", "yielding -> grant", "grant -> state_running"):
            self.assertIn(edge, diagram)
        self.assertNotIn("claims -> loan", diagram)
        self.assertNotIn("PRECONDITION_FAILED", diagram)

    def test_precondition_order_and_available_interactions(self):
        greeting = diagram_dot("greet_person", self.profile)
        for part in ("max_face_age_s", "request -> checks", "checks -> unmet", "checks -> claims",
                     "claims -> loan", "loan -> grant"):
            self.assertIn(part, greeting)
        self.assertNotIn("claims -> retire", greeting)

        capture = diagram_dot("capture_frame", self.profile)
        for part in ("max_frame_age_ms", "request -> claims", "grant -> checks", "checks -> state_running"):
            self.assertIn(part, capture)
        self.assertNotIn("checks -> claims", capture)

    def test_unclaimed_binding_still_checks_for_an_active_run(self):
        scheduler = diagram_dot("scheduler", self.profile)
        self.assertIn("ALREADY_RUNNING", scheduler)
        self.assertNotIn("RESOURCE_BUSY", scheduler)
