"""Select the lamp's repertoire and bind it to the configured body and peripherals."""

from dataclasses import asdict, replace
from pathlib import Path

from adapters.lamp import body_resource_map, lamp_bindings
from adapters.media import HardwareAdapter, bind_device_capability, detection_binding, webcam_bindings
from adapters.object_follow import object_bindings
from adapters.webcam_aim import FixedWebcam, WebcamAiming
from api.viewer_model import ViewerModel
from contracts.resource_names import LAMP_MOTION
from hardware_sdk import MediaDevices
from hardware_sdk.capability import device_sessions
from perception.face_detection import FaceDetector
from perception.object_detection import ObjectDetector
from robot_sdk import Lamp
from robot_sdk.lamp_model import ARM, LAMP_URDF, VIEW_POSITION, VIEW_TARGET, load_joints
from runtime.behaviors.catalog import BUILTIN_BEHAVIORS
from runtime.behaviors.definition import Behavior, supported_behaviors
from runtime.bindings.soundtrack import with_soundtrack
from runtime.profile import RobotProfile, behavior_parameters
from runtime.triggers import StartPolicy, policy_for
from voice_harness.session import voice_binding


# Mount the simulated fixed laptop camera at the modeled upright head camera position.
WEBCAM = FixedWebcam(position=(-0.120, 0.0, ARM.upright_head_z - 0.090), distance=0.60, horizontal_fov_deg=62.0)
_DEFAULT_HARDWARE = object()
LAMP_STARTS = {
    "idle_motion": StartPolicy(launch={}),
    "voice_session": StartPolicy(launch={}),
    "detect_objects": StartPolicy(launch={}),
    "detect_person": StartPolicy(launch={}),
    "greet_person": StartPolicy(events={"face_alert": {}}),
}
AUDIO_DIR = Path(__file__).resolve().parents[1] / "assets" / "audio"
DANCE_CLIPS = {
    "dance_gangnam": AUDIO_DIR / "gangnam-hook.wav",
    "dance_uptown_funk": AUDIO_DIR / "uptown-funk.wav",
    "dance_stayin_alive": AUDIO_DIR / "stayin-alive.wav",
}


def lamp_viewer_model(webcam=WEBCAM):
    return ViewerModel(urdf=LAMP_URDF, position=VIEW_POSITION, target=VIEW_TARGET, webcam=asdict(webcam),
                       joints={name: joint.urdf_name for name, joint in load_joints().items()})


def lamp_profile(lamp=None, *, hardware=_DEFAULT_HARDWARE, repertoire=BUILTIN_BEHAVIORS, starts=None,
                 visual_grounding=False, webcam=WEBCAM, object_model=None, sleep=None):
    lamp = Lamp() if lamp is None else lamp
    adapter = HardwareAdapter.from_hardware(MediaDevices() if hardware is _DEFAULT_HARDWARE else hardware)
    bindings = lamp_bindings(lamp)
    if sleep is not None:
        repertoire = {**repertoire, "sleep": Behavior("sleep", requires={}, continuous=True,
                                                     start_modes=("explicit", "schedule"))}
        bindings["sleep"] = sleep.binding()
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

    for name, clip in DANCE_CLIPS.items():
        if name in bindings:
            dance = bindings[name]
            if player is not None:
                dance = with_soundtrack(dance, player, clip, lamp.clock)
            bindings[name] = replace(dance, borrow=dance.borrow | {LAMP_MOTION})

    if starts is not None and starts.keys() - repertoire.keys():
        raise ValueError(f"Unknown behavior in start policy: {sorted(starts.keys() - repertoire.keys())}")
    policies = {**LAMP_STARTS, **(starts or {})}
    requested = {behavior.capability for behavior in repertoire.values()}
    aiming = WebcamAiming(lamp, webcam)
    if "aim_light_at" in lamp.capabilities:
        bindings["aim_light_at"] = aiming.bind_aim(bindings["aim_light_at"])
    latest_face = None
    if adapter.latest_frame is not None:
        sensors = webcam_bindings(adapter.latest_frame, bindings.get("capture_frame"))
        if "detect_person" in requested:
            detector = FaceDetector(adapter.latest_frame)
            sensors["detect_person"] = detection_binding(detector)
            latest_face = detector.latest_target
        if object_model is not None and "detect_objects" in requested:
            detector = ObjectDetector(adapter.latest_frame, object_model)
            sensors.update(object_bindings(detector, bindings.get("aim_light_at"), lamp.clock))
        for name, binding in sensors.items():
            if name not in requested:
                continue
            if name in bindings:
                raise ValueError(f"Duplicate capability in lamp profile: {name}")
            bindings[name] = binding

    if "greet_person" in lamp.capabilities:
        bindings["greet_person"] = aiming.bind_greeting(bindings["greet_person"], latest_face)

    mapping = body_resource_map()
    if "voice_session" in requested and adapter.voice_audio is not None:
        if "voice_session" in bindings:
            raise ValueError("Duplicate capability in lamp profile: voice_session")
        voice_capabilities = {*lamp.capabilities, "locate_face", "locate_object", "follow_object"}
        if sleep is not None:
            voice_capabilities.add("sleep")
        if visual_grounding:
            voice_capabilities.add("capture_frame")
        voice_repertoire = {name: spec for name, spec in repertoire.items()
                           if spec.capability in voice_capabilities and policy_for(name, spec, policies).explicit}
        available = supported_behaviors(voice_repertoire, bindings, resources, resource_map=mapping)
        tools = behavior_parameters(available, bindings) if available else None
        bindings["voice_session"] = voice_binding(adapter.voice_audio, tools, sleep=sleep)

    behaviors = supported_behaviors(repertoire, bindings, resources, resource_map=mapping)
    starts = {name: policy for name, policy in policies.items() if name in behaviors}
    return RobotProfile(clock=lamp.clock, state=aiming.state, resources=tuple(resources), bindings=bindings,
                        behaviors=behaviors, device_sessions=device_sessions(adapter.capabilities),
                        starts=starts)
