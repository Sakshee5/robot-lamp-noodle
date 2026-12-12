"""Configured media endpoints shared by the profile's device capabilities."""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from contracts.action_schema import fields, number, validate
from contracts.resource_names import AUDIO_INPUT, AUDIO_OUTPUT, CAMERA_RGB
from .capability import DeviceCapability, device_sessions
from .audio import Microphone, Speaker
from .camera import DEFAULT_CAMERA, Camera
from .speech import synthesize
from .duplex import DuplexAudio


FRAME_PARAMETERS = fields({})
RECORD_PARAMETERS = fields({"duration_s": {**number(0.1, 5), "title": "Duration (seconds)", "examples": [1]}}, required=["duration_s"])
SPEAK_PARAMETERS = fields({"text": {"type": "string", "examples": ["Hello!"], "pattern": r"^(?=[\s\S]*\S)[^\x00]{1,500}$"}},
                          required=["text"])


@dataclass
class MediaDevices:
    camera: str | int | None = DEFAULT_CAMERA
    microphone: str | None = "default"
    speaker: str | None = "default"

    def __post_init__(self):
        self._camera = Camera(self.camera)
        self._microphone = Microphone(self.microphone)
        self._speaker = Speaker(self.speaker)

    def __iter__(self) -> Iterator[DeviceCapability]:
        if self.camera is not None:
            yield DeviceCapability("capture_frame", CAMERA_RGB,
                                   "Return one RGB webcam image as PNG and its aspect (frame width / height). "
                                   "Use only for an explicit visual request.",
                                   FRAME_PARAMETERS, self.capture_frame, self._camera.open, shared_read=True,
                                   checks={"max_frame_age_ms": self._camera.check_frame_age})
        if self.microphone is not None:
            yield DeviceCapability("record_audio", AUDIO_INPUT, "Record mono microphone audio as WAV.",
                                   RECORD_PARAMETERS, self.record_audio, self._microphone.open)
        if self.speaker is not None:
            yield DeviceCapability("speak", AUDIO_OUTPUT, "Speak text through the speaker.",
                                   SPEAK_PARAMETERS, self.speak, self._speaker.open)
            yield DeviceCapability("play_clip", AUDIO_OUTPUT, "Play a local PCM WAV through the speaker.",
                                   fields({"path": {"type": "string"}}, required=["path"]),
                                   self.play_clip, self._speaker.open)

    @contextmanager
    def open(self):
        """Own the configured sessions when using the hardware SDK directly."""
        with ExitStack() as stack:
            for _, session in device_sessions(self):
                stack.enter_context(session())
            yield self

    def voice_audio(self):
        return DuplexAudio(self._microphone, self._speaker)

    def capture_frame(self, *, frame=None):
        return self._camera.capture(frame)

    def latest_camera_frame(self):
        return self._camera.latest_frame()

    def record_audio(self, duration_s):
        validate({"duration_s": duration_s}, RECORD_PARAMETERS)
        return self._microphone.record(duration_s)

    def speak(self, text):
        validate({"text": text}, SPEAK_PARAMETERS)
        self._speaker.check()
        with TemporaryDirectory(prefix="lamp-speech-") as directory:
            path = Path(directory) / "speech.wav"
            synthesize(text, path)
            return self._speaker.play(path)

    def play_clip(self, path):
        return self._speaker.play(path)
