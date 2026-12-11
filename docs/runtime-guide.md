# Runtime guide

Start Noodle with the [README quickstart](../README.md#run-the-simulator). Run the shell examples from the project root. To use a different port, add `--port 8766` to the launch command and adjust the URLs below.

## Read the dashboard

Open **Behaviors** and select **Nod** to try a gesture with voice off. **Greet person** requires a single fresh face from `detect_person`. The panel shows behaviors the active profile allows you to start explicitly and hides those it starts at launch, including the default scheduler. Use the **…** beside a behavior such as **Blink** to adjust its optional arguments. Behaviors that need input open a form with editable starting values. For example, **Aim light at** starts at the center of a 4∶3 image. Adjust the values or select **Nudge in a direction**, then choose **Run behavior**. The panel shows the runtime’s reply, and **Request trace** shows how the run ends.

In **Request trace**, look for **detect_person**. Its **Face detected at** field shows the latest encounter in local time. Expand it to see each retained `camera.rgb · face_alert` entry. Look for a separate `greet_person` run to see whether the gesture started or a resource was busy. Both entries are visible with `--no-voice`.

**Resources** shows which runs own each endpoint. Expand a dance in **Request trace** to follow the GPT-Live tool call, speaker loan, and outcome. Reconnecting restores the latest 256 activity events across all runs. The trace contains run metadata and camera observation times. Camera frames, audio and transcripts stay out of the activity stream.

## Try two actions together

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

To start a behavior that has explicit calls enabled, use `POST /api/v1/actions/run_behavior`. Supply its `name` and, when needed, an `arguments` object. For example, `{"name":"set_light","arguments":{"brightness":0.4}}` sets the bulb brightness. Python callers use `runtime.run_behavior("set_light", {"brightness": 0.4})`. The two operator controls are `stop` and `cancel_run`.

| Method | Route | Result |
|---|---|---|
| GET | `/api/v1/actions` | The `run_behavior.behaviors` map lists each configured behavior’s arguments, claims, lending permissions, supported and enabled start modes, and observations |
| POST | `/api/v1/actions/{name}` | Submit JSON arguments. Returns a run ID, status, message, requested claims, and planned duration in seconds. For `cancel_run`, returns the targeted run |
| GET | `/api/v1/runs/{run_id}` | Inspect a run and its outcome or error |
| GET | `/api/v1/resources` | Configured resource inventory with current owners and access modes |
| GET | `/api/v1/model` | URDF asset URL and mapping from public joint names to URDF joint names |
| GET | `/api/v1/state` | Joint angles in degrees, neutral pose status (`is_neutral`), LED color and brightness, and active motion and light effect |
| GET | `/api/v1/events` | Server-sent events with an immediate full snapshot, changes at up to 30 Hz, and a snapshot every five seconds while idle |
| GET | `/api/v1/activity` | Server-sent events with resource owners and run activity, including `kind: "face_alert"` on the detector run. Its `timestamp` is the observation time in Unix seconds. Each connection receives the retained window, then new events in sequence order |

- `move_joints` accepts any subset of `base.yaw`, `shoulder.pitch`, `elbow.pitch`, `neck.yaw`, and `head.pitch`. Targets are absolute degrees. Optional `duration_s` is a requested duration. Movement automatically takes longer when the URDF velocity limit requires it.
- `run_behavior` starts a named behavior from the [gesture repertoire](behaviors.md). For example, send `{"name":"acknowledge"}` to nod three times under one run ID. Send `{"name":"blink","arguments":{"cycles":1}}` to blink once during the nod. The receipt's `duration_s` includes any extra time needed to respect the joint speed limits from the current pose.
- The CLI starts `scheduler` at launch, including with `--no-voice`. After a minute of free motion it emits `idle_motion_due` with a 5–10 second duration. One `idle_motion` run moves the lamp and settles back. An idle release begins a 30–60 second rest. After a foreground release, the scheduler waits a full minute. Canceling a movement stops that fidget. Canceling the scheduler stops future due events. To disable automatic fidgets in the lamp profile independently of other rules, override `idle_motion` with `StartPolicy()`.
- `set_light` accepts brightness from 0 to 1 and/or a `#RRGGBB` color. The `blink` and `pulse` behaviors return to the starting brightness. Both default to three cycles and accept an integer `cycles` argument from 1 through 1000.
- Motion actions claim `lamp.motion`. LED actions claim `lamp.led`. The runtime acquires every requested claim together. Reads can coexist. A write requires exclusive access. A conflict returns HTTP 409 with a `FAILED` run and `error.owners` identifying the blocking run IDs per resource. The caller can retry when the owner finishes.
- `cancel_run` takes `{"run_id":"…"}` and freezes only that run's outputs. Canceling a terminal run returns the recorded outcome. `stop` with `{}` cancels all active runs, including voice.
- Each run finishes with `SUCCESS`, `CANCELED`, or `FAILED`. All three outcomes release ownership. History is in memory and keeps all active runs and the latest 256 terminal results. Unknown or expired IDs return HTTP 404.
- The run receipt and terminal activity event carry the reason. A cancellation identifies the individual request, stop command, or runtime shutdown. A failed run reports `RESOURCE_BUSY` with blocking owners, `PRECONDITION_FAILED` with the failed check's reason, or `EXECUTION_FAILED` with the runtime or driver detail. If cleanup also fails, the receipt keeps the original reason and adds the cleanup detail.
- A face or object lookup with no unique target returns HTTP 200 with status `FAILED` and code `BEHAVIOR_FAILED`. Starting or retargeting an object follow uses the same outcome when target selection fails. A duplicate operation rejected with `ALREADY_RUNNING` returns HTTP 409. Invalid arguments return HTTP 400. A device failure during submission returns HTTP 500 with a failed run. For a failure after submission, polling the run returns HTTP 200 with status `FAILED` and an error. The model starts in its resting pose when the process starts.

## Voice and speaker ownership

With a webcam configured, the CLI also starts `detect_person`. Look toward the camera for about half a second. The detector emits one `face_alert` for the encounter. The default profile uses the alert to start `greet_person`, which turns the lamp toward the visitor and blinks. An active voice session can say hello alongside the gesture once the person finishes speaking. It stays silent while the speaker is unavailable. Face detection runs locally. Starting with `--visual-grounding` also lets a voice request send a webcam snapshot to the model for object selection.

With the [local YOLO26n model installed](../README.md#follow-a-tabletop-object), the CLI also starts `detect_objects`. Voice can locate and follow a supported tabletop object without sending a camera snapshot.

Face detection treats the whole camera view as one encounter. It re-arms after three seconds of fresh samples with no detected frontal or profile face. Once re-armed, it raises a new alert as soon as it detects a frontal face for half a second. Detection runs independently of voice, so canceling the detector leaves the conversation running. To restart detection, POST `{"name":"detect_person"}` to `/api/v1/actions/run_behavior`. Use `--camera none` to start without camera behaviors.

The CLI calls `runtime.launch()` once after opening the server. By default, a lamp with duplex audio starts voice at launch. A running voice session receives fresh face alerts. The physical greeting also works when voice is stopped or absent. `--no-voice` makes voice explicit-call-only on the default lamp. To start or retry it directly:

```sh
curl -sS http://127.0.0.1:8765/api/v1/actions/run_behavior \
  -H 'Content-Type: application/json' -d '{"name":"voice_session"}'
```

The receipt includes a run ID. `RUNNING` acknowledges admission while the WebSocket connects. Poll `/api/v1/runs/{run_id}` for provider or device failures. Every run receipt has a human-readable `message` alongside its structured `error`. A second trigger during a conversation receives `RESOURCE_BUSY`.

Under `run_behavior.behaviors`, `lend` lists lendable resources. The incoming behavior’s `borrow` and `replace` maps list eligible peers per resource on this profile. For example, a soundtrack dance can publish `"borrow": {"audio.output": ["voice_session"]}`. Missing peers and unused outputs are omitted. `cancel_existing` controls same-behavior replacement and `interrupt_on` lists the triggers allowed to interrupt active work. Use `GET /api/v1/resources` to see who currently owns the speaker.

| While voice is running | Runtime behavior |
|---|---|
| A gesture, joint move, or LED effect is requested | The controller admits the run if its own claims are free. The model receives the receipt and a later terminal outcome for a running tool. |
| A soundtrack dance is requested over voice or HTTP | Once all its claims are available, the dance borrows the speaker. Voice keeps the microphone, discards playback during the song, and regains the speaker when the dance exits. |
| A dance encounters an unlisted owner of motion or the LED | The dance receives `RESOURCE_BUSY` and voice keeps the speaker. |
| Voice cannot resume speaker playback after a dance | Both runs end and release their claims. They report `RESOURCE_RETURN_FAILED` and the device reason. A dance that already failed keeps its original error code and includes the speaker error in its message. A new voice session can be started after the device recovers. |
| Another recording or speech request arrives | It receives `RESOURCE_BUSY` while its device is owned. |

The model calls `run_behavior` with a movement or light behavior name, including `move_joints` and `set_light`. A new run can finish even if voice disconnects. Reaffirming the same tracked object returns the existing run ID with `reused: true`. The existing operator controls `cancel_run` and `stop` remain available over HTTP. For acoustic echo control, use a headset or an echo-canceling host audio device.

## Configuring behavior starts

The [behavior model](behavior-model.md#why-behaviors-run-independently) explains how an event can start a run or reach an existing one.

A behavior's `start_modes` declares which of `explicit`, `launch`, `event`, and `schedule` it accepts. Built-in behaviors support all four. A profile chooses enabled starts per behavior. Unspecified lamp entries retain their defaults. Each override replaces the entire policy for that behavior. The following opt-in example changes the defaults so a face encounter starts voice and the runtime blinks once every 30 seconds.

```python
from robot_profiles.lamp import lamp_profile
from runtime.triggers import Schedule, StartPolicy

profile = lamp_profile(starts={
    "voice_session": StartPolicy(explicit=False, events={"face_alert": {}}),
    "blink": StartPolicy(schedule=Schedule(every_s=30, arguments={"cycles": 1})),
})
```

- `explicit` controls calls from Python, HTTP and voice tools. It defaults to true in a policy. The explicit call schema lists eligible behavior names.
- `launch={...}` supplies arguments on host launch. Embedded hosts call `runtime.launch()` to apply launch rules once.
- `events={"face_alert": {...}}` starts the named behavior with those arguments when the detector emits an alert. A running target receives the observation if it declares a matching handler. The lamp enables this rule on `greet_person` by default. Set `"greet_person": StartPolicy()` in the profile overrides for explicit greetings only.
- An event route with value `None` uses the event payload as the target’s arguments. The runtime validates those arguments against the target behavior. A dictionary supplies fixed arguments instead.
- `schedule=Schedule(every_s=..., arguments={...})` uses the profile's monotonic clock. The first interval begins at runtime construction. On refresh the runtime makes at most one attempt per due behavior, skips a target already running, and resumes its cadence after missed ticks. The HTTP server drives refreshes. Embedded hosts drive them by polling. A busy resource produces the usual failed admission in the trace.

Each catalog entry shows `start_modes` and `enabled_starts`. Each activity record includes the actual `trigger`. An event-started run also records `trigger_event` and the emitting run's `parent_run_id`. Canceling a run ends that invocation. Future enabled events and intervals can start another.

## Host webcam, microphone, and speaker

One runtime process starts the lamp SDK, opens the configured hardware sessions, and serves HTTP. OpenCV keeps the V4L2 camera running and caches its latest frame. The microphone supplies samples to the active recording or voice session and discards idle samples. One speaker stream plays GPT-Live audio, dance clips, or locally synthesized speech. Shutdown cancels active runs and releases the devices.

A startup warning identifies any configured endpoint that could not open. Other devices and lamp actions remain usable. The resource inventory reflects configuration; an action using an unavailable device returns `EXECUTION_FAILED`. Restart the runtime after reconnecting a missing device.

| Resource | Behavior name | Behavior arguments | On success |
|---|---|---|---|
| `camera.rgb` | `capture_frame` | `{}` | One RGB PNG from a frame at most 200 ms old, scaled to fit 320 × 240 |
| `camera.rgb` | `detect_person` | `{}` | Runs until canceled or the camera fails. Shares the camera with snapshots. |
| `audio.input` | `record_audio` | `{"duration_s": 1}` | Mono 16 kHz, 16-bit PCM WAV. Accepts 0.1–5 seconds |
| `audio.output` | `speak` | `{"text": "Hello!"}` | Finishes after local speech playback |

For example, POST `{"name":"record_audio","arguments":{"duration_s":1}}` to `/api/v1/actions/run_behavior`, then poll `GET /api/v1/runs/{run_id}` until it finishes. Successful captures include `result.mime_type` and `result.data_base64` on the run. A snapshot of the latest frame completes immediately with `duration_s: 0`. Recording and playback hold their exclusive claims for the duration of the action. With voice idle, a recording and a nod can run together. A second recording receives a conflict.

Defaults are `/dev/video0` and the PortAudio default input and output. List audio names and indices with `.venv/bin/python -m sounddevice`. Select other devices or omit individual endpoints when starting the server, for example `.venv/bin/python -m runtime --profile lamp --camera /dev/video2 --microphone 1 --speaker none`. Omitting a device removes its direct actions from discovery. Omitting the speaker also makes the dances visual-only. In Python, pass `hardware=MediaDevices(...)` to `lamp_profile`, using `None` for individual endpoints or `hardware=None` for a simulation-only lamp. Embedded callers should call `runtime.close()` when finished. For direct SDK access, use `with MediaDevices().open() as devices:`.

## Control the lamp from Python

For direct control, create a `Lamp` from `robot_sdk` and pass a measured face position in meters relative to the base, for example `lamp.execute("greet_person", {"target": {"x": -0.72, "y": 0.18, "z": 0.77}})`. Each SDK call plays one capability and can replace an in-progress motion or light effect on the same output. For shared control, route all callers through one `Runtime` per robot so resource claims, repetitions, and cancellation apply to every command.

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

The HTTP server drives its runtime even when no viewers are connected. Use HTTP to control the lamp in an already running simulator. [Architecture and extension guide](architecture.md)
