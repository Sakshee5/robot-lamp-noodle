"""Public URL mounts for the simulator viewer, its dependencies, and the selected model."""

from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1] / "sim"
URDF_LOADER_DIR = SIM_DIR / "node_modules" / "urdf-loader" / "src"


def viewer_mounts(model_directory: Path):
    return {
        "/sim/": SIM_DIR / "viewer",
        "/robot/": model_directory.resolve(),
        "/vendor/three/": SIM_DIR / "node_modules" / "three",
        "/vendor/urdf-loader/": URDF_LOADER_DIR,
    }


def resolve_static_file(path: str, mounts: dict[str, Path]) -> Path | None:
    if path == "/":
        path = "/sim/index.html"
    for prefix, directory in mounts.items():
        if path.startswith(prefix):
            file = (directory / path.removeprefix(prefix)).resolve()
            if file.is_relative_to(directory.resolve()) and file.is_file():
                return file
    return None
