"""Local YOLO26n detections from the timestamped, fixed webcam stream."""

from pathlib import Path
from threading import Event, Thread

import cv2
import numpy as np

from .object_tracks import Box, ObjectTracks


DEFAULT_MODEL = Path(__file__).resolve().parents[1] / "assets" / "models" / "yolo26n.onnx"
# Zero-based YOLO class indices. The lamp calls COCO's cup class "mug".
COCO_LABELS = {
    39: "bottle", 40: "wine glass", 41: "mug", 42: "fork", 43: "knife", 44: "spoon", 45: "bowl",
    46: "banana", 47: "apple", 48: "sandwich", 49: "orange",
    58: "potted plant", 63: "laptop", 64: "mouse", 65: "remote", 66: "keyboard", 67: "cell phone",
    73: "book", 74: "clock", 75: "vase", 76: "scissors",
}


class Yolo26n:
    """Read the ONNX Community export with normalized center boxes and COCO logits."""

    def __init__(self, path):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

    def detect(self, frame):
        blob = cv2.dnn.blobFromImage(frame, 1 / 255, (640, 640), swapRB=True)
        logits, boxes = self.session.run(["logits", "pred_boxes"], {"pixel_values": blob})
        labels = logits[0].argmax(axis=1)
        detections = []
        for i, label in enumerate(labels):
            # A zero logit corresponds to 50% confidence.
            if label in COCO_LABELS and logits[0, i, label] >= 0:
                x, y, width, height = boxes[0, i]
                detections.append(Box(COCO_LABELS[label], float(np.clip(x, 0, 1)), float(np.clip(y, 0, 1)),
                                      float(width), float(height)))
        return detections


class ObjectDetector:
    sample_interval_s = .2

    def __init__(self, read_frame, model_path):
        self.read_frame = read_frame
        self.model_path = model_path
        self.tracks = ObjectTracks()
        self.stop = Event()
        self.thread = None
        self.error = None

    def start(self):
        model = Yolo26n(self.model_path)
        self.stop.clear()
        self.error = None
        self.thread = Thread(target=self._sample, args=(model,), name="object-detector")
        self.thread.start()

    def _sample(self, model):
        try:
            while not self.stop.is_set():
                timestamp, frame = self.read_frame()
                if timestamp > self.tracks.scene.timestamp:
                    height, width = frame.shape[:2]
                    self.tracks.update(timestamp, width / height, model.detect(frame))
                self.stop.wait(self.sample_interval_s)
        except Exception as exc:
            self.error = exc
            self.tracks.clear()

    def active(self):
        if self.error is not None:
            raise self.error
        return True

    def close(self):
        self.stop.set()
        if self.thread is not None and self.thread.ident is not None:
            self.thread.join()
        self.thread = None
        self.tracks.clear()
