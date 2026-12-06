import argparse
import logging
import signal

from api.server import LampServer
from api.static_files import URDF_LOADER_DIR
from hardware_sdk import MediaDevices
from robot_profiles.lamp import lamp_profile
from runtime import Runtime

PROFILES = {"lamp": lamp_profile}


def main():
    parser = argparse.ArgumentParser(prog="python -m runtime", description="Start a robot runtime and its local HTTP API.")
    parser.add_argument("--profile", required=True, choices=PROFILES)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-voice", dest="skip_startup_behaviors", action="append_const",
                        const="voice_session", default=[], help="Wait for an explicit voice_session.")
    for name in ("camera", "microphone", "speaker"):
        default = getattr(MediaDevices, name)
        parser.add_argument(f"--{name}", default=default, metavar="DEVICE",
                            type=lambda value: None if value == "none" else value,
                            help=f"Host {name} device (default {default}). Use 'none' to omit it.")
    args = parser.parse_args()
    if not (URDF_LOADER_DIR / "URDFLoader.js").is_file():
        parser.exit(1, "Install the viewer dependencies with: npm --prefix sim ci\n")
    devices = MediaDevices(args.camera, args.microphone, args.speaker)

    logging.basicConfig()
    logging.getLogger("voice_harness.live").setLevel(logging.INFO)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        profile = PROFILES[args.profile](hardware=devices)
        with LampServer(("127.0.0.1", args.port), Runtime(profile)) as server:
            print(f"{args.profile} runtime and API at http://127.0.0.1:{server.server_port}", flush=True)
            for name, arguments in profile.startup_behaviors:
                if name in args.skip_startup_behaviors:
                    continue
                run = server.runtime.run_behavior(name, arguments)
                print(f"{name} run {run['run_id']} [{run['status']}] {run['message']}", flush=True)
            server.serve_forever(poll_interval=0.05)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
