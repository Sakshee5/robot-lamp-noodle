import argparse
import logging
import signal
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

from api.server import RuntimeServer
from api.static_files import URDF_LOADER_DIR
from hardware_sdk import MediaDevices
from perception.object_detection import DEFAULT_MODEL
from robot_profiles.lamp import lamp_profile, lamp_viewer_model
from runtime import Runtime
from runtime.triggers import StartPolicy

PROFILES = {"lamp": (lamp_profile, lamp_viewer_model)}


def main():
    parser = argparse.ArgumentParser(prog="python -m runtime", description="Start a robot runtime and its local HTTP API.")
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-voice", action="store_true", help="Wait for an explicit voice_session.")
    parser.add_argument("--visual-grounding", action="store_true",
                        help="Allow an explicit visual voice request to send a webcam snapshot to OpenAI.")
    parser.add_argument("--object-model", type=Path, default=DEFAULT_MODEL if DEFAULT_MODEL.is_file() else None,
                        help="Local YOLO26n ONNX Community export. Uses assets/models/yolo26n.onnx when installed.")
    parser.add_argument("--debug-yolo", action="store_true", help="Log YOLO labels and confidence scores to the terminal.")
    parser.add_argument("--debug-face", action="store_true", help="Log face detections and alert decisions to the terminal.")
    for name in ("camera", "microphone", "speaker"):
        default = getattr(MediaDevices, name)
        parser.add_argument(f"--{name}", default=default, metavar="DEVICE",
                            type=lambda value: None if value == "none" else value,
                            help=f"Host {name} device (default {default}). Use 'none' to omit it.")
    args = parser.parse_args()
    if args.object_model is not None and not args.object_model.is_file():
        parser.error(f"Object detection model does not exist: {args.object_model}")
    if not (URDF_LOADER_DIR / "URDFLoader.js").is_file():
        parser.exit(1, "Install the viewer dependencies with: npm --prefix sim ci\n")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", encoding="utf-8-sig")
    devices = MediaDevices(args.camera, args.microphone, args.speaker)

    logging.basicConfig()
    if args.debug_yolo:
        logging.getLogger("perception.object_detection").setLevel(logging.DEBUG)
    if args.debug_face:
        logging.getLogger("perception.face_detection").setLevel(logging.DEBUG)
    logging.getLogger("voice_harness.live").setLevel(logging.INFO)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        make_profile, make_viewer_model = PROFILES[args.profile]
        profile = make_profile(hardware=devices, visual_grounding=args.visual_grounding, object_model=args.object_model)
        viewer_model = make_viewer_model()
        if args.no_voice and "voice_session" in profile.behaviors:
            policy = StartPolicy(explicit=profile.start_policy("voice_session").explicit)
            profile = replace(profile, starts={**profile.starts, "voice_session": policy})
        with RuntimeServer(("127.0.0.1", args.port), Runtime(profile), viewer_model,
                           latest_frame=devices.latest_camera_frame if devices.camera else None) as server:
            print(f"{args.profile} runtime and API at http://127.0.0.1:{server.server_port}", flush=True)
            for run in server.runtime.launch():
                name = run["arguments"]["name"]
                print(f"{name} run {run['run_id']} [{run['status']}] {run['message']}", flush=True)
            server.serve_forever(poll_interval=0.05)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
