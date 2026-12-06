# Noodle lamp simulator

Start one lamp runtime, send it JSON actions, and watch its simulated joints and light in a browser. The runtime also controls the webcam, microphone, and speaker on its host. A viewer joining midway through a gesture receives the current pose and light.

## Run locally

Requires Python 3.10+, Node.js with npm for the viewer libraries, and a WebGL 2 browser. Linux host audio uses PortAudio and local speech synthesis uses Flite (Debian/Ubuntu packages `libportaudio2` and `libflite1`). From the project root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix sim ci
.venv/bin/python -m runtime --profile lamp
```

With a microphone and speaker configured, this command starts Noodle’s GPT-Live voice session. It streams host microphone audio to OpenAI using the shell’s exported `OPENAI_API_KEY`. Wait for `GPT-Live connected`, then ask “What’s your name?” or try “Nod your head.” Use `--no-voice` to start the API with voice idle.

Open [the simulator](http://127.0.0.1:8765). Dependencies and robot assets are served locally. The server binds to loopback. Use `.venv/bin/python -m runtime --profile lamp --port 8766` to choose another port.

In **Request trace**, look for **detect_person**. Each new encounter brings that run to the top with **Face detected at** and the local time. Expand it to see each retained `camera.rgb · face_alert` entry. This works with `--no-voice` and when Noodle keeps listening. A spoken or gestured reply is optional.

**Resources** shows which runs own each endpoint. Expand a dance in **Request trace** to follow the GPT-Live tool call, speaker loan, and outcome. Reconnecting restores the latest 256 activity events across all runs. The trace contains run metadata and camera observation times. Camera frames, audio and transcripts stay out of the activity stream.

Paste this block in a second terminal while the lamp is idle. A nod lasts about one second, so run the commands together to exercise the conflict before it finishes.

```sh
api=http://127.0.0.1:8765/api/v1
action() {
  curl -sS "$api/actions/$1" -H 'Content-Type: application/json' -d "$2"
  echo
}
nod_id=$(action run_behavior '{"name":"nod"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
action run_behavior '{"name":"pulse","arguments":{"cycles":1}}'
action run_behavior '{"name":"curious"}'       # FAILED, motion belongs to nod_id
action cancel_run "{\"run_id\":\"$nod_id\"}"
action run_behavior '{"name":"curious"}'       # RUNNING alongside the pulse
curl -sS "$api/resources"
```

## Use the API

Every behavior starts through `POST /api/v1/actions/run_behavior`. Supply its `name` and, when needed, an `arguments` object. For example, `{"name":"set_light","arguments":{"brightness":0.4}}` sets the bulb brightness. Python callers use `runtime.run_behavior("set_light", {"brightness": 0.4})`. The two operator controls are `stop` and `cancel_run`.

| Method | Route | Result |
|---|---|---|
| GET | `/api/v1/actions` | The `run_behavior.behaviors` map lists each configured behavior’s arguments, claims, lending permissions, startup policy, and observations |
| POST | `/api/v1/actions/{name}` | Submit JSON arguments. Returns a run ID, status, message, requested claims, and planned duration in seconds. For `cancel_run`, returns the targeted run |
| GET | `/api/v1/runs/{run_id}` | Inspect a run and its outcome or error |
| GET | `/api/v1/resources` | Configured resource inventory with current owners and access modes |
| GET | `/api/v1/model` | URDF asset URL and mapping from public joint names to URDF joint names |
| GET | `/api/v1/state` | Joint angles in degrees, neutral pose status (`is_neutral`), LED color and brightness, and active motion and light effect |
| GET | `/api/v1/events` | Server-sent events with an immediate full snapshot, changes at up to 30 Hz, and a snapshot every five seconds while idle |
| GET | `/api/v1/activity` | Server-sent events with resource owners and run activity, including `kind: "face_alert"` on the detector run. Its `timestamp` is the observation time in Unix seconds. Each connection receives the retained window, then new events in sequence order |

- `move_joints` accepts any subset of `base.yaw`, `shoulder.pitch`, `elbow.pitch`, `neck.yaw`, and `head.pitch`. Targets are absolute degrees. Optional `duration_s` is a requested duration. Movement automatically takes longer when the URDF velocity limit requires it.
- `run_behavior` starts a named behavior from the repertoire below. For example, send `{"name":"acknowledge"}` to nod three times under one run ID. Send `{"name":"blink","arguments":{"cycles":1}}` to blink once during the nod. The receipt's `duration_s` includes any extra time needed to respect the joint speed limits from the current pose.
- The CLI starts `idle_motion` alongside the other startup actions, including with `--no-voice`. After five seconds of free motion, the lamp draws a movement duration from 1 to 30 seconds. It looks around, sways, fidgets, or stretches and settles back into its starting pose by the deadline. It then releases `lamp.motion` for a separately drawn 1–30 second rest and repeats. A foreground action can take over mid-gesture. After foreground motion ends, idle waits for five seconds of free motion and any outstanding rest. To disable it, cancel its run ID. To restart it, call `runtime.run_behavior("idle_motion")`.
- `set_light` accepts brightness from 0 to 1 and/or a `#RRGGBB` color. The `blink` and `pulse` behaviors return to the starting brightness. Both default to three cycles and accept an integer `cycles` argument from 1 through 1000.
- Motion actions claim `lamp.motion`. LED actions claim `lamp.led`. The runtime acquires every requested claim together. Reads can coexist. A write requires exclusive access. A conflict returns HTTP 409 with a `FAILED` run and `error.owners` identifying the blocking run IDs per resource. The caller can retry when the owner finishes.
- `cancel_run` takes `{"run_id":"…"}` and freezes only that run's outputs. Canceling a terminal run returns the recorded outcome. `stop` with `{}` cancels all active runs, including voice.
- Each run finishes with `SUCCESS`, `CANCELED`, or `FAILED`. All three outcomes release ownership. History is in memory and keeps all active runs and the latest 256 terminal results. Unknown or expired IDs return HTTP 404.
- Invalid arguments return HTTP 400. A device failure during submission returns HTTP 500 with a failed run. For a failure after submission, polling the run returns HTTP 200 with status `FAILED` and an error. The model starts in its resting pose when the process starts.

## Voice and speaker ownership

With a webcam configured, the CLI also starts `detect_person`. Look toward the camera for about half a second. The detector emits one `face_alert` for the encounter. An active voice session can use the fresh observation, current motion, light effect and speaker availability to decide whether to say hello, gesture, or keep listening. When greeting someone, Noodle can call `run_behavior` with `{"name":"greet_person"}` while speaking. The same gesture is available as `lamp.execute("greet_person", {})` in the SDK. Camera frames stay on the host.

Detection treats the whole camera view as one encounter. It re-arms after three seconds of fresh samples with no detected frontal or profile face, and applies a 30-second cooldown between alerts. An encounter that starts during cooldown stays suppressed until the next departure. Detection runs independently of voice, so canceling the detector leaves the conversation running. To restart detection, POST `{"name":"detect_person"}` to `/api/v1/actions/run_behavior`. Use `--camera none` to start without camera behaviors.

The CLI submits the profile’s `startup_behaviors` in order. The lamp profile includes `voice_session` when both audio endpoints are configured. Embedded runtimes and `--no-voice` wait for an explicit voice trigger. This request starts or retries a conversation on a configured lamp.

```sh
curl -sS http://127.0.0.1:8765/api/v1/actions/run_behavior \
  -H 'Content-Type: application/json' -d '{"name":"voice_session"}'
```

The receipt includes a run ID. `RUNNING` acknowledges admission while the WebSocket connects. Poll `/api/v1/runs/{run_id}` for provider or device failures. Every run receipt has a human-readable `message` alongside its structured `error`. A second trigger during a conversation receives `RESOURCE_BUSY`.

Under `run_behavior.behaviors`, `voice_session.lend` includes `audio.output`, and the soundtrack dances each list it under `borrow`. Empty lists mean the action has no permission to lend or borrow in that direction. Use `GET /api/v1/resources` to see who currently owns the speaker.

| While voice is running | Runtime behavior |
|---|---|
| A gesture, joint move, or LED effect is requested | The controller admits the run if its own claims are free. The model receives the receipt and a later terminal outcome for a running tool. |
| A soundtrack dance is requested over voice or HTTP | Once all its claims are available, the dance borrows the speaker. Voice keeps the microphone, discards playback during the song, and regains the speaker when the dance exits. |
| A dance encounters a busy motion or LED claim | The dance receives `RESOURCE_BUSY` and voice keeps the speaker. |
| Another recording or speech request arrives | It receives `RESOURCE_BUSY` while its device is owned. |

The model calls `run_behavior` with a movement or light behavior name, including `move_joints` and `set_light`. Each accepted command has its own run ID and can finish even if voice disconnects. The existing operator controls `cancel_run` and `stop` remain available over HTTP. For acoustic echo control, use a headset or an echo-canceling host audio device.

## Host webcam, microphone, and speaker

One runtime process starts the lamp SDK, opens the configured hardware sessions, and serves HTTP. OpenCV keeps the V4L2 camera running and caches its latest frame. The microphone supplies samples to the active recording or voice session and discards idle samples. One speaker stream plays GPT-Live audio, dance clips, or locally synthesized speech. Shutdown cancels active runs and releases the devices.

A startup warning identifies any configured endpoint that could not open. Other devices and lamp actions remain usable. The resource inventory reflects configuration; an action using an unavailable device returns `EXECUTION_FAILED`. Restart the runtime after reconnecting a missing device.

| Resource | Behavior name | Behavior arguments | On success |
|---|---|---|---|
| `camera.rgb` | `capture_frame` | `{}` | One RGB PNG scaled to fit 320 × 240 |
| `camera.rgb` | `detect_person` | `{}` | Runs until canceled or the camera fails. Shares the camera with snapshots. |
| `audio.input` | `record_audio` | `{"duration_s": 1}` | Mono 16 kHz, 16-bit PCM WAV. Accepts 0.1–5 seconds |
| `audio.output` | `speak` | `{"text": "Hello!"}` | Finishes after local speech playback |

For example, POST `{"name":"record_audio","arguments":{"duration_s":1}}` to `/api/v1/actions/run_behavior`, then poll `GET /api/v1/runs/{run_id}` until it finishes. Successful captures include `result.mime_type` and `result.data_base64` on the run. A snapshot of the latest frame completes immediately with `duration_s: 0`. Recording and playback hold their exclusive claims for the duration of the action. With voice idle, a recording and a nod can run together. A second recording receives a conflict.

Defaults are `/dev/video0` and the PortAudio default input and output. List audio names and indices with `.venv/bin/python -m sounddevice`. Select other devices or omit individual endpoints when starting the server, for example `.venv/bin/python -m runtime --profile lamp --camera /dev/video2 --microphone 1 --speaker none`. Omitting a device removes its direct actions from discovery. Omitting the speaker also makes the dances visual-only. In Python, pass `hardware=MediaDevices(...)` to `lamp_profile`, using `None` for individual endpoints or `hardware=None` for a simulation-only lamp. Embedded callers should call `runtime.close()` when finished. For direct SDK access, use `with MediaDevices().open() as devices:`.

## Gesture repertoire

| Name | What the lamp does | Seconds from rest | Outputs |
|---|---|---:|---|
| `nod` | Dip the shade 22° and return | 0.95 | Motion |
| `acknowledge` | Play three SDK nods back to back, holding motion for the whole runtime behavior | 2.85 | Motion |
| `spin` | Sweep the base to −100°, across to +100°, and back to its starting angle once | 6.98 | Motion |
| `neutral` | Return all joints to the startup pose and hold it | 0.00 | Motion |
| `pulse` | Fade to dark, full, and back three times | 5.70 | LED |
| `blink` | Blink three times, then restore the starting brightness | 1.08 | LED |
| `dance_gangnam` | Wind up on the vocal pickup, ride eight kicks with alternating side steps and bright landings, freeze, then release | 5.19 + playback latency | Motion + LED + configured speaker |
| `dance_uptown_funk` | Wind left, turn in six locked horn hits, then rewind with pink, gold and ice-blue accents | 6.30 + playback latency | Motion + LED + configured speaker |
| `dance_stayin_alive` | Coil into a broad disco turn under mint and violet pulses, lock high, then slash low and point again | 7.17 + playback latency | Motion + LED + configured speaker |
| `excited` | Tuck, spring up twice with alternating glances, then lift the shade one last time | 3.05 | Motion |
| `curious` | Glance sideways, hesitate, then turn the body to get a closer look | 3.60 | Motion |
| `shy` | Fold away and dim, then peek back over the arm as the light returns | 3.60 | Motion + LED |
| `greet_person` | Turn the lit face directly toward the person at the screen, hold it there for one blink, then return to neutral | 2.80 | Motion + LED |
| `idle_shift` | Play one look-around, sway, fidget, or stretch and settle back | Varies | Motion |
| `stand` / `droop` | Straighten up / settle into a slouch and hold the resulting pose | 1.27 / 1.40 | Motion |

Call `lamp.execute("neutral", {})` in the SDK or send `{"name":"neutral"}` to `run_behavior` through the API. The return takes as long as the joint speed limits require and finishes immediately when already neutral. State reports `is_neutral: true` whenever motion is idle and all joints are at their startup angles, including while a light effect plays.

The dances and emotional reactions return to the pose they started in. Motion-only gestures can run alongside a separate LED effect. With `{"cycles":1}` in the behavior arguments, `pulse` fades to dark, up to full, then back to the previous brightness in 1.90 s. `blink` snaps off for 0.18 s and on for 0.18 s, then restores the previous brightness.

### Try the musical dances

With the runtime running, open the simulator and send any of the three dance names. Sound plays on the runtime host.

```sh
curl -sS http://127.0.0.1:8765/api/v1/actions/run_behavior \
  -H 'Content-Type: application/json' -d '{"name":"dance_gangnam"}'
```

All three dances start their visual score from the speaker’s reported playback position. The run owns motion, LED and speaker until the tracks finish. Canceling it stops the speaker and freezes the lamp. With `--speaker none`, the same command previews the motion and LED.

The demo clips live in `robot_profiles/media/` and are excluded from Git. A dance with a configured speaker needs its matching WAV on disk. To reproduce the cuts on another machine, start at the beginning of each linked source MP3.

| Excerpt | Output WAV | Cut length (s) | Fade starts (s) | Fade length (s) |
|---|---|---:|---:|---:|
| [Gangnam Style](https://www.myinstants.com/en/instant/gangnam-style/) | `gangnam-hook.wav` | 5.18636 | 5.095 | 0.09136 |
| [Uptown Funk](https://www.myinstants.com/en/instant/uptown-funk/) | `uptown-funk.wav` | 6.30 | 6.19 | 0.11 |
| [Stayin’ Alive](https://www.myinstants.com/en/instant/staying-alive-77100/) | `stayin-alive.wav` | 7.17 | 7.05 | 0.12 |

For example, to prepare the Uptown Funk excerpt from your local copy, run

```sh
mkdir -p robot_profiles/media
ffmpeg -i uptown-source.mp3 -t 6.30 -af 'afade=t=out:st=6.19:d=0.11' \
  -ar 44100 -ac 1 -c:a pcm_s16le robot_profiles/media/uptown-funk.wav
```

## Repository layout

Start with the [lamp profile](robot_profiles/lamp.py) to see what runs on this robot. The [built-in resource names](contracts/resource_names.py) identify its motion, LED, camera, microphone, and speaker. `lamp_profile().resources` gives the inventory for the configured lamp. Each [SDK binding](runtime/bindings/) declares which resources its capability claims, and the [resource board](runtime/resources.py) tracks their current owners.

| Directory | Responsibility |
|---|---|
| [`docs/`](docs/architecture.md) | Architecture diagrams and design notes |
| [`robot_sdk/models/lamp/`](robot_sdk/models/lamp/) | Supplied URDF, lampshade mesh, and reference image |
| `contracts/` | Action argument schemas and resource names shared by the SDKs and runtime |
| `robot_sdk/` | Primitive and composed lamp capabilities, URDF-derived limits, and motion and light timelines |
| `hardware_sdk/` | Host webcam capture and face detection, microphone recording, and speaker output |
| `runtime/` | Robot-independent behavior statecharts, admission, and run ownership |
| [`voice_harness/`](voice_harness/) | Conversation statechart, GPT-Live transport, and lamp tool dispatch |
| `robot_profiles/` | Assemble each robot's configured SDK bindings, resource inventory, and supported actions |
| `api/` | HTTP commands, state and activity streams, and local file serving |
| `sim/` | 3D lamp viewer, resource ownership dashboard, and request trace |
| `tests/` | SDK, runtime, and HTTP integration tests |

## Control the lamp from Python

For direct control, create a `Lamp` from `robot_sdk` and call `lamp.execute("greet_person", {})`. Each SDK call plays one capability and can replace an in-progress motion or light effect on the same output. For shared control, route all callers through one `Runtime` per robot so resource claims, repetitions, and cancellation apply to every command.

When embedding the runtime, have the host poll `runtime.get(run_id)` or call `runtime.state()` in its update loop. Either call advances all active runs, starts any due repetitions, and releases claims for completed runs. This simulation-only example polls a three-nod acknowledgement until it finishes. Use `lamp_profile()` to include the default hardware.

```python
from contextlib import closing
from time import sleep

from robot_profiles.lamp import lamp_profile
from runtime import Runtime

with closing(Runtime(lamp_profile(hardware=None))) as runtime:
    run = runtime.run_behavior("acknowledge")
    while run["status"] == "RUNNING":
        sleep(1 / 30)
        run = runtime.get(run["run_id"])
    print(run["status"], run["error"])  # SUCCESS None on completion
```

The HTTP server drives its runtime even when no viewers are connected. Use HTTP to control the lamp in an already running simulator. [Architecture and extension guide](docs/architecture.md)

The browser animates kinematics and light. Media actions use devices on the machine running the API server.

## Verify

```sh
.venv/bin/python -m unittest discover -s tests -v
```
