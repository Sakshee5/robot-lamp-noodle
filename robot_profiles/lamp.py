"""Assemble the lamp's SDK capabilities, resource inventory, and public actions."""

from dataclasses import replace
from pathlib import Path

from contracts.action_schema import fields
from contracts.resource_names import CAMERA_RGB
from hardware_sdk import MediaDevices
from hardware_sdk.capability import device_sessions
from hardware_sdk.face_detection import FaceDetector
from robot_sdk import Lamp
from runtime.behaviors import Behavior, supported_behaviors
from runtime.bindings import Binding
from runtime.bindings.hardware import bind_device_capability
from runtime.bindings.lamp import bind_lamp_capability
from runtime.profile import RobotProfile, behavior_parameters
from runtime.resources import Access
from voice_harness.session import voice_binding
from .idle_motion import IdleMotion


AUDIO_DIR = Path(__file__).resolve().parents[1] / "assets" / "audio"
_DEFAULT_HARDWARE = object()
DANCE_CLIPS = {
    "dance_gangnam": AUDIO_DIR / "gangnam-hook.wav",
    "dance_uptown_funk": AUDIO_DIR / "uptown-funk.wav",
    "dance_stayin_alive": AUDIO_DIR / "stayin-alive.wav",
}


def _with_soundtrack(visual, player, clip, clock):
    operation = None

    def start(arguments, start_at):
        nonlocal operation
        operation = player.launch(path=str(clip))
        # A driver can report the audio already submitted during speaker startup.
        cue = clock() - getattr(operation, "playback_elapsed_s", 0.0)
        visual_duration = visual.start(arguments, cue)
        if operation.duration_s is None:
            return None
        return cue - start_at + max(visual_duration, operation.duration_s)

    def active(state):
        nonlocal operation
        # Poll audio even during the bounce so a device failure stops every track.
        if operation is not None and not operation.active():
            operation = None
        return operation is not None or visual.active(state)

    def cancel():
        nonlocal operation
        try:
            if operation is not None:
                operation.cancel()
        finally:
            operation = None
            visual.cancel()

    return replace(visual, claims={**visual.claims, player.resource: Access.WRITE},
                   borrow=frozenset({player.resource}), start=start, active=active, cancel=cancel)


def lamp_profile(lamp=None, *, hardware=_DEFAULT_HARDWARE):
    lamp = Lamp() if lamp is None else lamp
    if hardware is _DEFAULT_HARDWARE:
        hardware = MediaDevices()

    bindings = {name: bind_lamp_capability(lamp, capability)
                for name, capability in lamp.capabilities.items()}
    resources = dict.fromkeys(resource for binding in bindings.values() for resource in binding.claims)
    bindings["idle_motion"] = replace(
        bindings["idle_shift"], description="After five seconds of free motion, alternate movement and rest "
        "for independently chosen intervals of 1 to 30 seconds.",
        start=lambda arguments, start_at: lamp.play_idle_window(arguments["duration_s"], start_at=start_at))
    device_capabilities = () if hardware is None else tuple(hardware)
    player = None
    for capability in device_capabilities:
        resources[capability.resource] = None
        # File selection belongs to the profile. HTTP callers select a dance by name.
        if capability.name == "play_clip":
            if player is not None:
                raise ValueError("Duplicate capability in lamp profile: play_clip")
            player = capability
            continue
        if capability.name in bindings:
            raise ValueError(f"Duplicate capability in lamp profile: {capability.name}")
        bindings[capability.name] = bind_device_capability(capability)

    if player is not None:
        for name, clip in DANCE_CLIPS.items():
            bindings[name] = _with_soundtrack(bindings[name], player, clip, lamp.clock)

    behaviors = supported_behaviors(bindings, (name for name in bindings if name != "stop"))
    behaviors["idle_motion"] = Behavior("idle_motion", statechart=IdleMotion)
    startup = [("idle_motion", {})]
    if isinstance(hardware, MediaDevices) and hardware.microphone is not None and hardware.speaker is not None:
        # Voice can delegate only behaviors backed by the lamp body SDK.
        body = {name: behavior for name, behavior in behaviors.items()
                if behavior.capability in lamp.capabilities}
        parameters = behavior_parameters(body, bindings)
        bindings["voice_session"] = voice_binding(hardware, parameters)
        behaviors["voice_session"] = Behavior("voice_session")
        startup.append(("voice_session", {}))
    if isinstance(hardware, MediaDevices) and hardware.camera is not None:
        detector = FaceDetector(hardware.latest_camera_frame)
        bindings["detect_person"] = Binding(
            "Watch for a person facing the camera.", fields({}), {CAMERA_RGB: Access.READ},
            start=lambda arguments, start_at: detector.start(), active=lambda state: detector.active(),
            cancel=detector.close, observations={"face_alert": detector.drain_alert_times})
        behaviors["detect_person"] = Behavior("detect_person")
        startup.append(("detect_person", {}))

    return RobotProfile(clock=lamp.clock, state=lamp.state, resources=tuple(resources), bindings=bindings,
                        behaviors=behaviors, device_sessions=device_sessions(device_capabilities),
                        startup_behaviors=tuple(startup))
