"""Detect frontal-face encounters in timestamped camera frames."""

from collections import deque
from pathlib import Path
from threading import Event, Thread

import cv2


class Encounter:
    dwell_s = 0.5
    absence_s = 3.0
    max_sample_gap_s = 1.0

    def __init__(self):
        self.last_sample = None
        self.frontal_since = None
        self.absent_since = None
        self.latched = False

    def observe(self, timestamp, frontal, present):
        if self.last_sample is not None:
            if timestamp <= self.last_sample:
                return False
            if timestamp - self.last_sample > self.max_sample_gap_s:
                # Missing camera time is evidence of neither attention nor departure.
                self.frontal_since = self.absent_since = None
        self.last_sample = timestamp
        if frontal or present:
            self.absent_since = None
        elif self.absent_since is None:
            self.absent_since = timestamp
        elif timestamp - self.absent_since >= self.absence_s:
            self.latched = False
        if not frontal:
            self.frontal_since = None
            return False
        if self.frontal_since is None:
            self.frontal_since = timestamp
        if self.latched or timestamp - self.frontal_since < self.dwell_s:
            return False
        self.latched = True
        return True


class FaceClassifier:
    def __init__(self):
        def load(name):
            path = Path(cv2.data.haarcascades) / f"haarcascade_{name}.xml"
            cascade = cv2.CascadeClassifier(str(path))
            if cascade.empty():
                raise RuntimeError(f"Could not load OpenCV face cascade: {path}")
            return cascade

        self.frontal = load("frontalface_default")
        self.profile = load("profileface")

    @staticmethod
    def _gray(frame):
        height, width = frame.shape[:2]
        scale = min(1, 320 / max(width, height))
        small = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))),
                           interpolation=cv2.INTER_AREA)
        return cv2.equalizeHist(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))

    @staticmethod
    def _boxes(cascade, image):
        return cascade.detectMultiScale(image, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))

    def face_target(self, frame):
        gray = self._gray(frame)
        boxes = self._boxes(self.frontal, gray)
        if len(boxes) != 1:
            raise ValueError("Show one frontal face or click the intended target in the preview")
        x, y, w, h = boxes[0]
        return {"x": (x + w / 2) / gray.shape[1], "y": (y + h / 2) / gray.shape[0],
                "aspect": frame.shape[1] / frame.shape[0]}

    def classify(self, frame, check_profile):
        gray = self._gray(frame)

        def found(cascade, image):
            return len(self._boxes(cascade, image)) > 0

        frontal = found(self.frontal, gray)
        present = frontal or (check_profile and (found(self.profile, gray) or found(self.profile, cv2.flip(gray, 1))))
        return frontal, present


class FaceDetector:
    sample_interval_s = 0.2

    def __init__(self, read_frame):
        self.read_frame = read_frame
        # Keep recent encounters if the host pauses between refreshes.
        self.pending_alerts = deque(maxlen=256)
        self.stop = Event()
        self.thread = None
        self.error = None

    def start(self):
        self.pending_alerts.clear()
        self.read_frame()  # Surface an unavailable camera in the run's admission receipt.
        classifier = FaceClassifier()
        self.error = None
        self.stop.clear()
        self.thread = Thread(target=self._sample, args=(classifier,), name="face-detector")
        self.thread.start()

    def _sample(self, classifier):
        encounter = Encounter()
        try:
            while not self.stop.is_set():
                timestamp, frame = self.read_frame()
                if timestamp != encounter.last_sample:
                    frontal, present = classifier.classify(frame, encounter.latched)
                    if encounter.observe(timestamp, frontal, present):
                        self.pending_alerts.append(timestamp)
                self.stop.wait(self.sample_interval_s)
        except Exception as exc:
            self.error = exc

    def active(self):
        if self.error is not None:
            raise self.error
        return True

    def drain_alert_times(self):
        while self.pending_alerts:
            yield self.pending_alerts.popleft()

    def close(self):
        self.stop.set()
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join()
        self.thread = None
