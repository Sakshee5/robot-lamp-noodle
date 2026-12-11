"""Detect frontal-face encounters in timestamped camera frames."""

import logging
from collections import deque
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import cv2

from contracts.errors import BehaviorFailure

logger = logging.getLogger(__name__)


def _debug_faces(targets, present, check_profile, weights):
    profile = "skipped" if targets or not check_profile else "detected" if present else "absent"
    scores = ", ".join(f"{w:.2f}" for w in weights) or "none"
    return f"frontal={len(targets)} profile={profile} cascade weights=[{scores}]"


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

    def debug_state(self):
        if self.latched:
            if self.absent_since is None:
                return "already alerted"
            return f"absent {self.last_sample - self.absent_since:.1f}/{self.absence_s:g}s to re-arm"
        if self.frontal_since is not None:
            return f"frontal dwell {self.last_sample - self.frontal_since:.1f}/{self.dwell_s:g}s"
        return "waiting for frontal face"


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
    def _boxes(cascade, image, weights):
        options = dict(scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
        if weights is None:
            return cascade.detectMultiScale(image, **options)
        boxes, _, level_weights = cascade.detectMultiScale3(image, outputRejectLevels=True, **options)
        weights.extend(level_weights)
        return boxes

    def face_target(self, frame):
        weights = [] if logger.isEnabledFor(logging.DEBUG) else None
        targets, present = self.classify(frame, check_profile=False, weights=weights)
        if weights is not None:
            logger.debug("locate_face | %s", _debug_faces(targets, present, False, weights))
        if len(targets) != 1:
            return BehaviorFailure(f"Expected one frontal face, detected {len(targets)}")
        return targets[0]

    def classify(self, frame, check_profile, weights=None):
        gray = self._gray(frame)
        aspect = frame.shape[1] / frame.shape[0]
        targets = [{"x": float(x + w / 2) / gray.shape[1], "y": float(y + h / 2) / gray.shape[0],
                    "aspect": aspect} for x, y, w, h in self._boxes(self.frontal, gray, weights)]
        present = bool(targets) or (check_profile and (len(self._boxes(self.profile, gray, weights)) > 0
                                    or len(self._boxes(self.profile, cv2.flip(gray, 1), weights)) > 0))
        return targets, present


class FaceDetector:
    sample_interval_s = 0.2

    def __init__(self, read_frame):
        self.read_frame = read_frame
        # Keep recent encounters if the host pauses between refreshes.
        self.pending_alerts = deque(maxlen=256)
        self.face_sample = None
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
        next_debug_at = float("-inf")
        try:
            while not self.stop.is_set():
                timestamp, frame = self.read_frame()
                if encounter.last_sample is None or timestamp > encounter.last_sample:
                    was_latched = encounter.latched
                    weights = [] if timestamp >= next_debug_at and logger.isEnabledFor(logging.DEBUG) else None
                    targets, present = classifier.classify(frame, was_latched, weights=weights)
                    self.face_sample = (timestamp, targets[0]) if len(targets) == 1 else None
                    if encounter.observe(timestamp, bool(targets), present):
                        self.pending_alerts.append(timestamp)
                        logger.debug("detect_person | face_alert emitted")
                    elif was_latched and not encounter.latched:
                        logger.debug("detect_person | ready for a new encounter")
                    if weights is not None:
                        logger.debug("detect_person | %s | %s", _debug_faces(targets, present, was_latched, weights),
                                     encounter.debug_state())
                        next_debug_at = timestamp + 1.
                self.stop.wait(self.sample_interval_s)
        except Exception as exc:
            self.face_sample = None
            self.error = exc

    def latest_target(self, max_age_s):
        sample = self.face_sample
        if sample is not None and monotonic() - sample[0] <= max_age_s:
            return sample[1].copy()
        return None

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
        self.face_sample = None
