"""Keep a webcam open and serve its most recent frame."""

from base64 import b64encode
from contextlib import contextmanager
from dataclasses import dataclass
import sys
from threading import Event, Lock, Thread
from time import monotonic

import cv2

from contracts.preconditions import CAPTURE_MAX_FRAME_AGE_MS, CheckResult


DEFAULT_CAMERA = "0" if sys.platform == "win32" else "/dev/video0"


@dataclass
class Snapshot:
    result: dict
    duration_s: float = 0.0

    def active(self):
        return False

    def cancel(self):
        pass  # Completed synchronously.


class Camera:
    def __init__(self, device):
        self.device = device
        self.lock = Lock()
        self.latest = None
        self.error = "camera is not open"
        self.opened = False

    @contextmanager
    def open(self):
        if self.opened:
            raise ValueError("camera already has a session owner")
        device = self.device
        if isinstance(device, str) and device.isdecimal():
            device = int(device)
        windows = sys.platform == "win32"
        capture = cv2.VideoCapture(device, cv2.CAP_DSHOW if windows else cv2.CAP_V4L2)
        self.opened = True
        stop, first_frame = Event(), Event()

        def read_frames():
            try:
                while not stop.is_set():
                    if windows:
                        ok, frame = capture.read()
                    else:
                        ready, _ = cv2.VideoCapture.waitAny([capture], timeoutNs=250_000_000)
                        if not ready:
                            continue
                        ok, frame = capture.retrieve()
                    if not ok:
                        raise RuntimeError("camera stopped delivering frames")
                    with self.lock:
                        self.latest = (monotonic(), frame)
                    first_frame.set()
            except Exception as exc:
                with self.lock:
                    self.latest = None
                    self.error = str(exc)
                first_frame.set()

        worker = Thread(target=read_frames, name="webcam")
        try:
            if not capture.isOpened():
                raise RuntimeError(f"cannot open webcam {self.device}")
            worker.start()
            if not first_frame.wait(5):
                raise RuntimeError(f"no frame from webcam {self.device}")
            if self.latest is None:
                raise RuntimeError(self.error)
            yield
        finally:
            stop.set()
            if worker.ident is not None:
                worker.join()
            capture.release()
            self.opened = False
            with self.lock:
                self.latest = None
                self.error = f"webcam {self.device} is unavailable"

    def latest_frame(self):
        """Return the capture time and shared BGR frame. Consumers must treat it as read-only."""
        with self.lock:
            if self.latest is None:
                raise RuntimeError(self.error)
            timestamp, frame = self.latest
        if monotonic() - timestamp > 3:
            raise RuntimeError("no recent webcam frame")
        return timestamp, frame

    def check_frame_age(self, limit_ms):
        with self.lock:
            if self.latest is None:
                return CheckResult(False, {"frame_age_ms": None}, reason=self.error)
            timestamp, frame = self.latest
            now = monotonic()
        age_ms = (now - timestamp) * 1000
        evidence = {"frame_age_ms": age_ms}
        if now > timestamp + limit_ms / 1000:
            return CheckResult(False, evidence, reason=f"Webcam frame exceeds {limit_ms} ms")
        return CheckResult(True, evidence, arguments={"frame": frame})

    def capture(self, frame=None):
        if frame is None:
            check = self.check_frame_age(CAPTURE_MAX_FRAME_AGE_MS)
            if not check.passed:
                raise RuntimeError(check.reason)
            frame = check.arguments["frame"]
        height, width = frame.shape[:2]
        scale = min(320 / width, 240 / height)
        image = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))))
        ok, png = cv2.imencode(".png", image)
        if not ok:
            raise RuntimeError("could not encode webcam frame")
        return Snapshot({"aspect": width / height, "mime_type": "image/png", "data_base64": b64encode(png).decode("ascii")})
