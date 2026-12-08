"""Adapt a hardware SDK operation to the runtime run lifecycle."""

from collections.abc import Callable
from dataclasses import dataclass

from contracts.action_schema import fields
from contracts.resource_names import AUDIO_INPUT, AUDIO_OUTPUT, CAMERA_RGB
from hardware_sdk import DeviceCapability, MediaDevices
from hardware_sdk.camera import Snapshot
from perception.face_detection import FaceClassifier
from runtime.bindings import Binding
from runtime.resources import Access
from runtime.triggers import Observation


class _DeviceSession:
    # Each binding drives one operation at a time.
    def __init__(self, launch):
        self.launch = launch
        self.operation = None

    def start(self, arguments, start_at):
        self.operation = self.launch(**arguments)
        return self.operation.duration_s

    def active(self, state):
        return self.operation.active()

    def cancel(self):
        if self.operation is not None:
            self.operation.cancel()
            self.operation = None

    def result(self):
        result = self.operation.result
        self.operation = None
        return result


def bind_device_capability(capability: DeviceCapability) -> Binding:
    session = _DeviceSession(capability.launch)
    return Binding(description=capability.description, parameters=capability.parameters,
                   claims={capability.resource: Access.READ if capability.shared_read else Access.WRITE}, start=session.start,
                   active=session.active, cancel=session.cancel, result=session.result, checks=capability.checks)


@dataclass(frozen=True)
class HardwareAdapter:
    """Operations plus optional stream factories used by long-running behaviors."""
    capabilities: tuple[DeviceCapability, ...]
    voice_audio: Callable | None = None
    latest_frame: Callable | None = None

    @property
    def resources(self):
        resources = dict.fromkeys(capability.resource for capability in self.capabilities)
        if self.voice_audio is not None:
            resources.update(dict.fromkeys((AUDIO_INPUT, AUDIO_OUTPUT)))
        if self.latest_frame is not None:
            resources[CAMERA_RGB] = None
        return tuple(resources)

    @classmethod
    def from_hardware(cls, hardware):
        if isinstance(hardware, cls):
            return hardware
        capabilities = tuple(hardware) if hardware is not None else ()
        if not isinstance(hardware, MediaDevices):
            return cls(capabilities)
        duplex = hardware.microphone is not None and hardware.speaker is not None
        return cls(capabilities, voice_audio=hardware.voice_audio if duplex else None,
                   latest_frame=hardware.latest_camera_frame if hardware.camera is not None else None)


def webcam_bindings(latest_frame, capture_binding):
    def start_preview(arguments, start_at):
        latest_frame()

    def locate(frame):
        return Snapshot(FaceClassifier().face_target(frame))

    bindings = {"preview_camera": Binding("Show the host webcam in the simulator.", fields({}),
                                         {CAMERA_RGB: Access.READ}, start_preview, lambda state: True, lambda: None)}
    if capture_binding is not None:
        face = DeviceCapability("locate_face", CAMERA_RGB,
                                "Return the center of a single frontal face as normalized webcam x, y "
                                "and aspect (frame width / height).",
                                fields({}), locate, shared_read=True, checks=capture_binding.checks)
        bindings["locate_face"] = bind_device_capability(face)
    return bindings


def detection_binding(detector):
    def drain(now, board):
        return (Observation(timestamp) for timestamp in detector.drain_alert_times())

    return Binding("Watch for a person facing the camera.", fields({}), {CAMERA_RGB: Access.READ},
                   start=lambda arguments, start_at: detector.start(), active=lambda state: detector.active(),
                   cancel=detector.close, observations={"face_alert": drain})
