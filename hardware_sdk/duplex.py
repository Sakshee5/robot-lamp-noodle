"""One live conversation on the robot's existing PortAudio streams."""

from collections import deque
from time import monotonic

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
        self.output_only = False
        self.rendered_samples = 0
        self.last_farewell_sample = 0
        self.farewell_audible_until = None
        self.to_live = Resampler(microphone.sample_rate, self.sample_rate)
        self.to_speaker = Resampler(self.sample_rate, speaker.sample_rate)

    def check(self):
        if not self.output_only:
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

    def stop_input(self):
        with self.microphone.lock:
            self.output_only = True
            self.input.clear()
            if self.microphone.operation is self:
                self.microphone.operation = None

    def farewell_quiet(self, quiet_s):
        with self.speaker.lock:
            return (self.farewell_audible_until is not None
                    and self.rendered_samples >= self.last_farewell_sample
                    and monotonic() >= self.farewell_audible_until + quiet_s)

    def close(self):
        self.microphone.cancel(self)
        self.set_playback(False)

    def receive(self, data):
        # Called with the microphone lock on the PortAudio callback thread.
        self.input.append(data)
        return False

    def take_input(self):
        with self.microphone.lock:
            if self.output_only:
                # GPT-Live advances on an audio clock. Supply 10 ms of synthetic silence.
                return bytes(self.sample_rate // 100 * 2)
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
                # Live sends silence between words and after the turn. Locate the
                # last audible sample in the output timeline, including queued PCM.
                if self.output_only:
                    voiced = np.flatnonzero(np.abs(chunk) > .002)
                    if len(voiced):
                        self.last_farewell_sample = (self.rendered_samples + self.queued_samples
                                                     - len(chunk) + int(voiced[-1]) + 1)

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
        end = self.rendered_samples + offset
        if self.rendered_samples < self.last_farewell_sample <= end:
            delay = timing.outputBufferDacTime - timing.currentTime if timing is not None else 0.0
            count = self.last_farewell_sample - self.rendered_samples
            self.farewell_audible_until = monotonic() + delay + count / self.speaker.sample_rate
        self.rendered_samples = end
