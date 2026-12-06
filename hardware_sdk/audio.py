"""Host microphone and speaker streams shared by all audio actions."""

from base64 import b64encode
from contextlib import contextmanager
from io import BytesIO
from threading import Event, Lock
from time import monotonic
import wave

import numpy as np


def portaudio_device(name):
    if name == "default":
        return None
    if name.startswith("plughw:"):
        return name.removeprefix("plug")
    return int(name) if name.isdecimal() else name


class AudioEndpoint:
    def __init__(self, device):
        self.device = device
        self.stream = None
        self.operation = None
        self.lock = Lock()

    @contextmanager
    def open(self):
        import sounddevice as sd

        if self.stream is not None:
            raise ValueError("audio endpoint already has a session owner")
        try:
            try:
                self.stream = self.create_stream(sd, portaudio_device(self.device))
                self.stream.start()
            except (sd.PortAudioError, ValueError) as exc:
                raise RuntimeError(f"cannot open {type(self).__name__} {self.device}: {exc}") from exc
            yield
        finally:
            if self.stream is not None:
                self.stream.close()
                self.stream = None
            self.operation = None

    def check(self):
        if self.stream is None or not self.stream.active:
            raise RuntimeError(f"{type(self).__name__} {self.device} is unavailable")

    def cancel(self, operation):
        with self.lock:
            if self.operation is operation:
                self.operation = None


class Microphone(AudioEndpoint):
    sample_rate = 16000

    def create_stream(self, sd, device):
        return sd.RawInputStream(device=device, channels=1, dtype="int16", samplerate=self.sample_rate,
                                 blocksize=320, callback=self._receive)

    def _receive(self, data, frames, timing, status):
        with self.lock:
            if self.operation is not None and self.operation.receive(bytes(data)):
                self.operation = None

    def record(self, duration_s):
        self.check()
        with self.lock:
            if self.operation is not None:
                raise RuntimeError("microphone already recording")
            self.operation = Recording(self, duration_s)
            return self.operation


class Recording:
    def __init__(self, microphone, duration):
        self.microphone = microphone
        self.duration_s = duration
        self.size = round(duration * microphone.sample_rate) * 2
        self.samples = bytearray()
        self.done = Event()
        self.result = None
        self.deadline = monotonic() + duration + 3

    def receive(self, data):
        remaining = self.size - len(self.samples)
        self.samples.extend(data[:remaining])
        if len(self.samples) == self.size:
            self.done.set()
            return True
        return False

    def active(self):
        if not self.done.is_set():
            self.microphone.check()
            if monotonic() >= self.deadline:
                self.cancel()
                raise RuntimeError("timed out waiting for microphone samples")
            return True
        if self.samples:
            output = BytesIO()
            with wave.open(output, "wb") as clip:
                clip.setparams((1, 2, self.microphone.sample_rate, 0, "NONE", "NONE"))
                clip.writeframes(self.samples)
            self.result = {"mime_type": "audio/wav", "data_base64": b64encode(output.getvalue()).decode("ascii")}
            self.samples.clear()
        return False

    def cancel(self):
        self.microphone.cancel(self)
        self.samples.clear()
        self.done.set()


def read_clip(path, rate):
    with wave.open(str(path), "rb") as clip:
        width = clip.getsampwidth()
        samples = clip.readframes(clip.getnframes())
        if width == 3:
            triples = np.frombuffer(samples, dtype=np.uint8).reshape(-1, 3)
            samples = np.column_stack((np.zeros(len(triples), dtype=np.uint8), triples)).tobytes()
            width = 4
        dtype = {1: "u1", 2: "<i2", 4: "<i4"}[width]
        audio = np.frombuffer(samples, dtype=dtype).astype(np.float32)
        if width == 1:
            audio -= 128
        audio /= float(1 << (8 * width - 1))
        audio = audio.reshape(-1, clip.getnchannels()).mean(axis=1)
        if len(audio) and clip.getframerate() != rate:
            count = round(len(audio) * rate / clip.getframerate())
            audio = np.interp(np.arange(count) * clip.getframerate() / rate, np.arange(len(audio)), audio)
        return audio.astype(np.float32, copy=False)


class Speaker(AudioEndpoint):
    sample_rate = 44100

    def create_stream(self, sd, device):
        return sd.OutputStream(device=device, channels=1, dtype="float32", samplerate=self.sample_rate,
                               blocksize=441, callback=self._render)

    def _render(self, output, frames, timing, status):
        output.fill(0)
        with self.lock:
            if self.operation is not None:
                self.operation.render(output, frames, timing)

    def play(self, path):
        self.check()
        samples = read_clip(path, self.sample_rate)
        if not len(samples):
            raise ValueError("audio clip is empty")
        play = Playback(self, samples)
        with self.lock:
            if self.operation is not None:
                raise RuntimeError("speaker already playing")
            self.operation = play
        if not play.started.wait(2):
            play.cancel()
            raise RuntimeError("timed out starting speaker playback")
        # A negative offset schedules the choreography for the first audible sample.
        play.playback_elapsed_s = monotonic() - play.started_at
        return play


class Playback:
    result = None

    def __init__(self, speaker, samples):
        self.speaker = speaker
        self.samples = samples
        self.offset = 0
        self.duration_s = len(samples) / speaker.sample_rate
        self.started = Event()
        self.started_at = None
        self.audible_until = 0.0

    def render(self, output, frames, timing):
        chunk = self.samples[self.offset:self.offset + frames]
        if not len(chunk):
            return
        output[:len(chunk), 0] = chunk
        self.offset += len(chunk)
        dac_time = monotonic() + timing.outputBufferDacTime - timing.currentTime
        self.audible_until = dac_time + len(chunk) / self.speaker.sample_rate
        if self.started_at is None:
            self.started_at = dac_time
            self.started.set()

    def active(self):
        self.speaker.check()
        with self.speaker.lock:
            if self.speaker.operation is not self:
                return False
            if self.offset == len(self.samples) and monotonic() >= self.audible_until:
                self.speaker.operation = None
                return False
            if monotonic() > self.started_at + self.duration_s + 3:
                raise RuntimeError("speaker stopped consuming audio")
            return True

    def cancel(self):
        self.speaker.cancel(self)
