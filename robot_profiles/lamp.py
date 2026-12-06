"""Select the lamp's repertoire and bind it to the configured body and peripherals."""

from pathlib import Path

from adapters.lamp import body_resource_map, lamp_bindings
from adapters.media import HardwareAdapter, bind_device_capability, detection_binding
from hardware_sdk import MediaDevices
from hardware_sdk.capability import device_sessions
from robot_sdk import Lamp
from runtime.behaviors import supported_behaviors
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS
from runtime.behaviors.soundtrack import with_soundtrack
from runtime.profile import RobotProfile, behavior_parameters
from voice_harness.session import voice_binding


_DEFAULT_HARDWARE = object()
START_ON_LAUNCH = ("idle_motion", "voice_session", "detect_person")
AUDIO_DIR = Path(__file__).resolve().parents[1] / "assets" / "audio"
DANCE_CLIPS = {
    "dance_gangnam": AUDIO_DIR / "gangnam-hook.wav",
    "dance_uptown_funk": AUDIO_DIR / "uptown-funk.wav",
    "dance_stayin_alive": AUDIO_DIR / "stayin-alive.wav",
}


def lamp_profile(lamp=None, *, hardware=_DEFAULT_HARDWARE, repertoire=BUILTIN_BEHAVIORS):
    lamp = Lamp() if lamp is None else lamp
    adapter = HardwareAdapter.from_hardware(MediaDevices() if hardware is _DEFAULT_HARDWARE else hardware)
    bindings = lamp_bindings(lamp)
    resources = dict.fromkeys(resource for binding in bindings.values() for resource in binding.claims)
    resources.update(dict.fromkeys(adapter.resources))
    player = None
    for capability in adapter.capabilities:
        if capability.name in bindings or (capability.name == "play_clip" and player is not None):
            raise ValueError(f"Duplicate capability in lamp profile: {capability.name}")
        if capability.name == "play_clip":
            player = capability
        else:
            bindings[capability.name] = bind_device_capability(capability)

    if player is not None:
        for name, clip in DANCE_CLIPS.items():
            if name in bindings:
                bindings[name] = with_soundtrack(bindings[name], player, clip, lamp.clock)

    requested = {behavior.capability for behavior in repertoire.values()}
    if "detect_person" in requested and adapter.latest_frame is not None:
        if "detect_person" in bindings:
            raise ValueError("Duplicate capability in lamp profile: detect_person")
        bindings["detect_person"] = detection_binding(adapter.latest_frame)

    mapping = body_resource_map()
    if "voice_session" in requested and adapter.voice_audio is not None:
        if "voice_session" in bindings:
            raise ValueError("Duplicate capability in lamp profile: voice_session")
        body = {name: spec for name, spec in repertoire.items()
                if spec.capability in lamp.capabilities}
        available_body = supported_behaviors(body, bindings, resources, resource_map=mapping)
        tools = behavior_parameters(available_body, bindings) if available_body else None
        bindings["voice_session"] = voice_binding(adapter.voice_audio, tools)

    behaviors = supported_behaviors(repertoire, bindings, resources, resource_map=mapping)
    startup = tuple((name, {}) for name in START_ON_LAUNCH if name in behaviors)
    return RobotProfile(clock=lamp.clock, state=lamp.state, resources=tuple(resources), bindings=bindings,
                        behaviors=behaviors, device_sessions=device_sessions(adapter.capabilities),
                        startup_behaviors=startup)
