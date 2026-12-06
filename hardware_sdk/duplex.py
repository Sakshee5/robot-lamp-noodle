"""One live conversation on the robot's existing PortAudio streams."""

from collections import deque

import numpy as np


class Resampler:
    """Interpolate mono PCM on a continuous sample clock across network chunks."""

    def __init__(self, source_rate, target_rate):
        self.source_rate = source_rate
        self.target_rate = target_rate
        self.previous = None
        self.phase = 0

    def convert(self, samples):
        if self.previous is not None:
            samples = np.concatenate(([self.previous], samples))
        self.previous = samples[-1]
        limit = (len(samples) - 1) * self.target_rate
        positions = np.arange(self.phase, limit, self.source_rate)
        self.phase += len(positions) * self.source_rate - limit
        return np.interp(positions / self.target_rate, np.arange(len(samples)), samples)


class DuplexAudio:
    sample_rate = 24000

    def __init__(self, microphone, speaker):
        self.microphone = microphone
        self.speaker = speaker
        # Keep the most recent half-second if the connection stalls.
        self.input = deque(maxlen=25)
        self.output = deque()
        self.queued_samples = 0
        self.to_live = Resampler(microphone.sample_rate, self.sample_rate)
        self.to_speaker = Resampler(self.sample_rate, speaker.sample_rate)

    def check(self):
        self.microphone.check()
        self.speaker.check()

    def open(self):
        self.check()
        with self.microphone.lock:
            if self.microphone.operation is not None:
                raise RuntimeError("Microphone already in use")
            self.microphone.operation = self
        self.set_playback(True)

    def set_playback(self, enabled):
        with self.speaker.lock:
            self.output.clear()
            self.queued_samples = 0
            self.to_speaker = Resampler(self.sample_rate, self.speaker.sample_rate)
            if enabled:
                if self.speaker.operation not in (None, self):
                    raise RuntimeError("Speaker already in use")
                self.speaker.operation = self
            elif self.speaker.operation is self:
                self.speaker.operation = None

    def close(self):
        self.microphone.cancel(self)
        self.set_playback(False)

    def receive(self, data):
        # Called with the microphone lock on the PortAudio callback thread.
        self.input.append(data)
        return False

    def take_input(self):
        with self.microphone.lock:
            data = b"".join(self.input)
            self.input.clear()
        if data:
            return self.to_live.convert(np.frombuffer(data, dtype="<i2")).astype("<i2").tobytes()
        return b""

    def play(self, pcm):
        if not pcm or len(pcm) % 2:
            raise ValueError("Incomplete GPT-Live PCM16 output")
        with self.speaker.lock:
            if self.speaker.operation is not self:
                return
            chunk = self.to_speaker.convert(np.frombuffer(pcm, dtype="<i2")).astype(np.float32) / 32768
            if self.queued_samples + len(chunk) > self.speaker.sample_rate * 4:
                raise RuntimeError("Speaker fell behind GPT-Live output")
            if len(chunk):
                self.output.append(chunk)
                self.queued_samples += len(chunk)

    def render(self, output, frames, timing):
        offset = 0
        while self.output and offset < frames:
            chunk = self.output[0]
            count = min(len(chunk), frames - offset)
            output[offset:offset + count, 0] = chunk[:count]
            offset += count
            self.queued_samples -= count
            if count == len(chunk):
                self.output.popleft()
            else:
                self.output[0] = chunk[count:]
