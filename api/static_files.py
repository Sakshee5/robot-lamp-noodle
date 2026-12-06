"""Public URL mounts for the simulator viewer, its dependencies, and the lamp model."""

from pathlib import Path

from robot_sdk.lamp_model import LAMP_URDF

SIM_DIR = Path(__file__).resolve().parents[1] / "sim"
URDF_LOADER_DIR = SIM_DIR / "node_modules" / "urdf-loader" / "src"
STATIC_MOUNTS = {
    "/sim/": SIM_DIR / "viewer",
    "/robot/": LAMP_URDF.parent,
    "/vendor/three/": SIM_DIR / "node_modules" / "three",
    "/vendor/urdf-loader/": URDF_LOADER_DIR,
}


def resolve_static_file(path: str) -> Path | None:
    if path == "/":
        path = "/sim/index.html"
    for prefix, directory in STATIC_MOUNTS.items():
        if path.startswith(prefix):
            file = (directory / path.removeprefix(prefix)).resolve()
            if file.is_relative_to(directory.resolve()) and file.is_file():
                return file
    return None
