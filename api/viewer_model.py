"""Robot model and camera settings supplied to the browser viewer."""

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote


@dataclass(frozen=True)
class ViewerModel:
    urdf: Path
    position: tuple[float, float, float]
    target: tuple[float, float, float]
    joints: dict[str, str]
    webcam: dict | None = None

    def manifest(self):
        return {"url": f"/robot/{quote(self.urdf.name)}",
                "view": {"position": self.position, "target": self.target}, "joints": self.joints,
                **({"webcam": self.webcam} if self.webcam else {})}
