import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from adapters.object_follow import ObjectFollower
from contracts.errors import BehaviorFailure
from perception.object_detection import DEFAULT_MODEL
from perception.object_tracks import Box, FRESH_S, Scene, Track
from robot_profiles.lamp import lamp_profile
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS
from scripts.render_behavior_diagram import EXPLORER, ROOT, argument_summary, build_atlas, main, refresh_explorer


class BehaviorDiagramTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.profile = lamp_profile(object_model=DEFAULT_MODEL)
        cls.atlas = build_atlas(cls.profile)
        cls.diagrams = cls.atlas["behaviors"]

    def test_every_builtin_has_a_current_explorer_entry(self):
        self.assertEqual(self.diagrams.keys(), BUILTIN_BEHAVIORS.keys())
        page = EXPLORER.read_text(encoding="utf-8")
        data = page.split('<script type="application/json" id="atlas">')[1].split('</script>', 1)[0]
        self.assertEqual(json.loads(data), self.atlas)
        catalog = self.profile.action_catalog()["run_behavior"]["behaviors"]
        for name, model in self.diagrams.items():
            with self.subTest(name=name):
                self.assertEqual(model["entry"], catalog[name])
                self.assertEqual(model["routes"].keys(), catalog[name]["enabled_starts"].keys())
                self.assertEqual("checks" in model["stages"], bool(catalog[name]["preconditions"]))
                for mode, route in model["routes"].items():
                    for item in model["outcomes"].values():
                        if mode in item["modes"]:
                            self.assertIn(item["stage"], route["order"])
                for ref in model["sources"] + [ref for step in model["stages"].values() for ref in step["sources"]]:
                    self.assertTrue((ROOT / self.atlas["sources"][ref]["file"]).is_file())

    def test_refresh_preserves_the_interface_and_writes_only_the_explorer(self):
        with TemporaryDirectory() as directory:
            page = Path(directory) / "index.html"
            before = '<h1>Edited interface</h1><script type="application/json" id="atlas">'
            after = '</script><footer>Local footer</footer>'
            page.write_text(before + '{}' + after, encoding="utf-8")
            with patch("scripts.render_behavior_diagram.EXPLORER", page), patch("sys.argv", ["render_behavior_diagram"]):
                main()
            updated = page.read_text(encoding="utf-8")
            self.assertTrue(updated.startswith(before) and updated.endswith(after))
            self.assertEqual(json.loads(updated[len(before):-len(after)]), self.atlas)
            self.assertEqual(list(page.parent.iterdir()), [page])

    def test_follow_binding_boundary_and_location_of_both_object_checks(self):
        follow = self.diagrams["follow_object"]
        locate = self.diagrams["locate_object"]
        self.assertFalse(follow["entry"]["preconditions"])
        self.assertIn("Binding check", follow["stages"]["prepare"]["title"])
        self.assertIn(f"{FRESH_S:g} s", follow["stages"]["prepare"]["summary"])
        self.assertEqual(follow["routes"]["explicit"]["order"], ["arguments", "prepare", "claims", "running"])
        self.assertEqual(locate["routes"]["explicit"]["order"], ["arguments", "claims", "running", "lookup"])
        scene = Scene(100, 1, (Track(1, Box("mug", .5, .5, .1, .1), 100),))
        follower = ObjectFollower(SimpleNamespace(scene=scene), None, None)
        with patch("perception.object_tracks.monotonic", return_value=100 + FRESH_S):
            self.assertEqual(follower.prepare({"object": "mug"})["track_id"], 1)
        with patch("perception.object_tracks.monotonic", return_value=100 + FRESH_S + .001):
            self.assertIsInstance(follower.prepare({"object": "mug"}), BehaviorFailure)
        self.assertEqual(follow["outcomes"]["rejected"]["status"], "BEHAVIOR_FAILED")
        self.assertEqual(locate["outcomes"]["no_target"]["group"], "Run endings")

    def test_declared_checks_and_interactions_follow_the_start_route(self):
        greet = self.diagrams["greet_person"]
        for route in greet["routes"].values():
            self.assertLess(route["order"].index("checks"), route["order"].index("claims"))
        self.assertIn("follow_object", " ".join(greet["routes"]["explicit"]["admission"]))
        self.assertNotIn("follow_object", " ".join(greet["routes"]["event"]["admission"]))
        for name in ("capture_frame", "locate_face"):
            diagram = self.diagrams[name]
            order = diagram["routes"]["explicit"]["order"]
            self.assertLess(order.index("claims"), order.index("checks"))
            self.assertNotIn("cancel", diagram["outcomes"])
            self.assertEqual(diagram["outcomes"]["unmet"]["status"], "PRECONDITION_FAILED")

    def test_loans_replacements_and_yields_are_distinct(self):
        follow = self.diagrams["follow_object"]
        self.assertEqual(set(follow["interactions"]["borrow_lamp_motion"]["peers"]), {
            "acknowledge", "curious", "excited", "greet_person", "nod", "shy", "spin",
            "dance_gangnam", "dance_stayin_alive", "dance_uptown_funk"})
        self.assertEqual(follow["interactions"]["borrow_lamp_motion"]["kind"], "loan")
        self.assertEqual(follow["outcomes"]["reuse"]["stage"], "prepare")
        self.assertEqual(self.diagrams["idle_motion"]["interactions"]["yield"]["kind"], "yield")
        self.assertIn("borrow_audio_output", self.diagrams["voice_session"]["interactions"])
        self.assertIn("audio.output", self.diagrams["dance_gangnam"]["entry"]["claims"])

    def test_terminal_cases_and_argument_shapes(self):
        scheduler = self.diagrams["scheduler"]
        self.assertEqual(scheduler["outcomes"]["busy"]["status"], "ALREADY_RUNNING")
        self.assertNotIn("complete", scheduler["outcomes"])
        self.assertIn("complete", self.diagrams["voice_session"]["outcomes"])
        self.assertEqual(self.diagrams["acknowledge"]["entry"]["cycles"], 3)
        self.assertIn("At least 1", self.diagrams["set_light"]["stages"]["arguments"]["summary"])
        self.assertEqual(argument_summary({"type": "object", "properties": {}}), "No caller arguments")

    def test_preset_data_is_displayed_as_text(self):
        speech = replace(self.profile.behaviors["speak"], arguments={"text": "</script> one < two & three"})
        profile = replace(self.profile, behaviors={"speech": speech}, starts={})
        atlas = build_atlas(profile)
        self.assertIn("Preset binding arguments", atlas["behaviors"]["speech"]["stages"]["arguments"]["detail"])
        with TemporaryDirectory() as directory:
            page = Path(directory) / "index.html"
            page.write_text('<script type="application/json" id="atlas">{}</script>', encoding="utf-8")
            refresh_explorer(page, atlas)
            self.assertNotIn("</script> one", page.read_text(encoding="utf-8"))
