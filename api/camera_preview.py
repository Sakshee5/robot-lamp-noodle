"""Share a camera read claim among viewers of the same local webcam feed."""

from contextlib import contextmanager
from threading import Lock
from time import monotonic

import cv2

from contracts.preconditions import CAPTURE_MAX_FRAME_AGE_MS


class CameraPreview:
    def __init__(self, runtime, latest_frame):
        self.runtime = runtime
        self.latest_frame = latest_frame
        self.lock = Lock()
        self.viewers = 0
        self.run_id = None

    @contextmanager
    def subscribe(self):
        with self.lock:
            if not self.viewers:
                run = self.runtime.run_behavior("preview_camera")
                if run["status"] != "RUNNING":
                    raise RuntimeError(run["message"])
                self.run_id = run["run_id"]
            self.viewers += 1
            run_id = self.run_id
        try:
            yield run_id
        finally:
            with self.lock:
                self.viewers -= 1
                if not self.viewers:
                    self.runtime.cancel(run_id)
                    self.run_id = None

    def jpeg(self, run_id):
        if self.runtime.get(run_id)["status"] != "RUNNING":
            raise RuntimeError("Webcam preview ended")
        timestamp, frame = self.latest_frame()
        if monotonic() - timestamp > CAPTURE_MAX_FRAME_AGE_MS / 1000:
            raise RuntimeError("Waiting for a fresh webcam frame")
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not ok:
            raise RuntimeError("Could not encode webcam preview")
        return encoded.tobytes()
