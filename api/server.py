from base64 import b64encode
import json
import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from runtime import Runtime
from .camera_preview import CameraPreview
from .static_files import resolve_static_file, viewer_mounts
from .viewer_model import ViewerModel

API_PREFIX = "/api/v1"


class RuntimeServer(ThreadingHTTPServer):
    """Own the supplied runtime for the lifetime of the HTTP server."""

    def __init__(self, address, runtime: Runtime, viewer_model: ViewerModel, *, latest_frame=None):
        self.runtime = runtime
        try:
            self.model = viewer_model.manifest()
            self.preview = CameraPreview(runtime, latest_frame) if latest_frame is not None else None
            self.mounts = viewer_mounts(viewer_model.urdf.parent)
            super().__init__(address, RuntimeRequestHandler)
        except BaseException:
            self.runtime.close()
            raise

    def service_actions(self):
        # Reconcile finished runs even when no viewer is connected.
        self.runtime.state()

    def server_close(self):
        try:
            self.runtime.close()
        finally:
            super().server_close()


class RuntimeRequestHandler(BaseHTTPRequestHandler):
    def json(self, code, data):
        body = json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        runtime = self.server.runtime
        if path == f"{API_PREFIX}/actions":
            return self.json(200, list(runtime.actions.values()))
        if path == f"{API_PREFIX}/state":
            return self.json(200, runtime.state())
        if path == f"{API_PREFIX}/resources":
            return self.json(200, runtime.resources())
        if path.startswith(f"{API_PREFIX}/runs/"):
            try:
                return self.json(200, runtime.get(path.removeprefix(f"{API_PREFIX}/runs/")))
            except KeyError:
                return self.json(404, {"error": "Unknown run"})
        if path == f"{API_PREFIX}/camera/preview":
            return self.camera_preview()
        if path == f"{API_PREFIX}/model":
            return self.json(200, self.server.model)
        if path == f"{API_PREFIX}/events":
            return self.events()
        if path == f"{API_PREFIX}/activity":
            return self.activity()
        file = resolve_static_file(path, self.server.mounts)
        if file is not None:
            data = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.json(404, {"error": "Unknown resource"})

    def do_POST(self):
        prefix = f"{API_PREFIX}/actions/"
        path = urlsplit(self.path).path
        action = path.removeprefix(prefix)
        wake = path == f"{API_PREFIX}/wake" and hasattr(self.server.runtime, "wake")
        if not wake and (not path.startswith(prefix) or action not in self.server.runtime.actions):
            return self.json(404, {"error": "Unknown action"})
        if self.headers.get_content_type() != "application/json":
            return self.json(415, {"error": "Send application/json"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16384:
                raise ValueError("Send a JSON object of 1 to 16384 bytes")
            arguments = json.loads(self.rfile.read(size))
            if wake:
                if arguments != {}:
                    raise ValueError("Wake up takes an empty object")
                return self.json(200, self.server.runtime.wake())
            result = self.server.runtime.execute(action, arguments)
        except KeyError:
            return self.json(404, {"error": "Unknown run"})
        except (ValueError, RecursionError) as exc:
            return self.json(400, {"error": str(exc)})
        code = 200
        if result["status"] == "FAILED" and action != "cancel_run":
            code = 409 if result["error"]["code"] in ("RESOURCE_BUSY", "PRECONDITION_FAILED") else 500
        self.json(code, result)

    def camera_preview(self):
        preview = self.server.preview
        if preview is None:
            return self.json(404, {"error": "No webcam configured"})
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.json(403, {"error": "Open the preview in the local simulator"})
        started = False
        try:
            with preview.subscribe() as run_id:
                while True:
                    frame = preview.jpeg(run_id)
                    if not started:
                        self.start_stream()
                        started = True
                    self.write_event({"jpeg": b64encode(frame).decode("ascii")})
                    time.sleep(0.1)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (RuntimeError, ValueError, KeyError) as exc:
            if not started:
                return self.json(503, {"error": str(exc)})
            self.write_event({"error": str(exc)})

    def start_stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

    def write_event(self, data):
        self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
        self.wfile.flush()

    def activity(self):
        self.start_stream()
        cursor = None
        last_write = time.monotonic()
        try:
            while True:
                update = self.server.runtime.activity(cursor)
                if update is not None:
                    self.write_event(update)
                    cursor = update["sequence"]
                    last_write = time.monotonic()
                elif time.monotonic() - last_write >= 5:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_write = time.monotonic()
                time.sleep(0.2)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def events(self):
        self.start_stream()
        previous, last_write = None, 0
        try:
            while True:
                state = self.server.runtime.state()
                now = time.monotonic()
                if state != previous or now - last_write >= 5:
                    self.write_event(state)
                    previous, last_write = state, now
                time.sleep(1 / 30)
        except (BrokenPipeError, ConnectionResetError):
            pass
