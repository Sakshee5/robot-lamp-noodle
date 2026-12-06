"""Build the lamp SDK's inventory of executable capabilities."""

from functools import partial

from contracts.action_schema import check_schema, fields
from .compositions import GESTURES, LIGHT_EFFECTS
from .definitions import Capability


def build_catalog(primitives, idle_shift, play):
    capabilities = dict(primitives)
    for name, capability in primitives.items():
        check_schema(capability.parameters, name)
    for composition in (*GESTURES.values(), idle_shift, *LIGHT_EFFECTS.values()):
        name = composition.name
        if name in capabilities:
            raise ValueError(f"Duplicate capability name: {name}")
        capabilities[name] = Capability(
            name, composition.description or f"Play {name}.", fields({}),
            tuple(composition.tracks), partial(play, composition))
    return capabilities
