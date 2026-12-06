"""Build the lamp SDK's inventory of executable capabilities."""

from functools import partial

from contracts.action_schema import check_schema, fields
from ..aiming import POINT
from .compositions import GESTURES, LIGHT_EFFECTS
from .definitions import Capability, Output


def build_catalog(primitives, idle_shift, play, greet_person):
    capabilities = dict(primitives)
    capabilities["greet_person"] = Capability(
        "greet_person", "Turn toward the detected face or supplied webcam target, blink, then return to rest.",
        fields({"target": POINT}), (Output.MOTION, Output.LIGHT), greet_person)
    for capability in capabilities.values():
        check_schema(capability.parameters, capability.name)
    for composition in (*GESTURES.values(), idle_shift, *LIGHT_EFFECTS.values()):
        name = composition.name
        if name in capabilities:
            raise ValueError(f"Duplicate capability name: {name}")
        capabilities[name] = Capability(
            name, composition.description or f"Play {name}.", fields({}),
            tuple(composition.tracks), partial(play, composition))
    return capabilities
