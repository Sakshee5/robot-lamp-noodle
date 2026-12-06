# Lamp runtime architecture

`.venv/bin/python -m runtime --profile lamp` starts one Python process. The launcher selects the lamp profile, constructs the runtime, and passes it to the loopback HTTP server. The browser renders the simulated body. The camera, microphone, and speaker belong to the runtime host. [Launcher](../runtime/__main__.py) · [Lamp profile](../robot_profiles/lamp.py) · [HTTP server](../api/server.py)

```mermaid
flowchart LR
    client[Command client] -->|HTTP action| api
    subgraph host[Runtime process]
        api[HTTP server] --> controller[Runtime controller]
        controller -->|Resolve action| profile[Lamp profile]
        controller --> run[Run state machine]
        run -->|Acquire and release claims| board[Resource board]
        run -->|Start, poll, cancel| binding[Capability binding]
        binding --> body[Lamp SDK motion and LED timelines]
        binding --> media[Hardware SDK device sessions]
        media -->|Timestamped camera frames| detector[Face detector]
        detector -->|face_alert| controller
        controller -->|Observation| voice
        binding --> voice[Voice conversation]
        voice -->|PCM capture and playback| media
        voice -->|Queued tool calls| controller
        controller -->|Run receipts and outcomes| voice
    end
    voice <-->|Audio, tool calls, outcomes| live[GPT-Live]
    media --> devices[Webcam, microphone, speaker]
    api -->|Model, state and run activity| viewer[Browser viewer]
```

## Startup and shutdown

1. The profile binds the lamp SDK and the configured peripherals. It builds the public action list, resource inventory, and list of device sessions. Passing `--camera none`, for example, omits `camera.rgb`, `capture_frame`, and `detect_person`.
2. The runtime validates the catalog, creates its resource board, and opens the sessions. Capabilities that share a session open it once. If a configured camera or audio endpoint fails to open, the runtime logs the resource name and continues. It still advertises the configured capability; an attempt to use that unavailable device fails with `EXECUTION_FAILED`.
3. The CLI submits each `(action, arguments)` pair in the profile’s `startup_behaviors` in order and prints its run ID. The lamp profile starts `idle_motion` on every configuration, `voice_session` when both audio endpoints are configured, and `detect_person` when a webcam is configured. `--no-voice` skips the voice entry. The WebSocket worker logs `GPT-Live connected` after the handshake. An audio or connection failure is recorded on the voice run.
4. The HTTP server accepts commands and refreshes runs even while the viewer is closed. Ctrl+C or SIGTERM exits the server, cancels active runs, and closes the device sessions. An embedded application that creates its own runtime drives it from its update loop and calls `close()` on exit. [Runtime lifecycle](../runtime/controller.py) · [Embedding example](runtime-guide.md#control-the-lamp-from-python)

## Capabilities, resources, and behaviors

Every behavior has one entry in `RobotProfile.behaviors` and one invocation form, `run_behavior(name, arguments)`. A `Behavior` selects its capability and Python statechart. Most use the shared `Run` lifecycle. The lamp’s idle motion specializes it to acquire and yield motion between bouts. Voice uses the same outer run and a conversation chart for speaker handoffs. [Behavior definition](../runtime/behaviors.py) · [Idle motion](../robot_profiles/idle_motion.py) · [Conversation](../voice_harness/session.py)

The profile gets its resource inventory from the configured SDKs. A binding declares how to use those resources, including read and write claims, lending permissions, and which observations it produces or consumes. The catalog publishes these under each behavior’s name. A startup entry asks the CLI to invoke that behavior. An observation goes to interested runs that are already active. For example, `detect_person` emits `face_alert`, which `voice_session` can handle while staying in its current conversation mode.

| Concept | Example | Defined in |
|---|---|---|
| SDK capability | `move_joints` takes joint targets. `greet_person` turns the shade face-on to the screen and blinks after arrival. Both accept arguments through `Lamp.execute`. | [Primitive controls](../robot_sdk/capabilities/primitives.py) · [Compositions](../robot_sdk/capabilities/compositions.py) |
| Runtime resource | `lamp.motion` covers all five joints. `lamp.led` covers color and brightness. The lamp binding translates motion and light outputs into claims. The board grants all claims for a run together. | [Lamp binding](../runtime/bindings/lamp.py) · [Resource board and access modes](../runtime/resources.py) |
| Runtime behavior | Each invocation gets a statechart and run ID. The running state can play one SDK capability, as in `curious`, or coordinate several calls, as in `acknowledge`. | [Run statechart](../runtime/run.py) · [Shared behaviors](../runtime/behaviors.py) |

To decide which robot can run a behavior, look up the capability its running state calls in the robot's profile. That binding supplies the concrete device claims. For example, a state that calls `capture_frame` requires a profile with a webcam capture binding. On the lamp it claims `camera.rgb`. Removing the camera from the configuration removes the binding and the resource. The action catalog describes what the profile supports, while the resource board tracks which configured devices are currently in use.

A shared behavior can supply fixed capability arguments. For example, registering `Behavior("speak", arguments={"text": "Hello!"})` in the shared repertoire would expose that behavior on profiles that bind `speak`. Its running state would inherit the speaker claim from that profile. The profile validates the arguments when building its catalog.

The hardware SDK defines each peripheral's capability name, resource, arguments, and launch function. The lamp profile composes its motion and LED capabilities with the attached peripherals. For a different Linux webcam, change the camera endpoint. For a camera with another driver, pass its `capture_frame` capability alongside the existing microphone and speaker using `hardware=[*MediaDevices(camera=None), replacement_capture]`. This capability-list example exposes the individual audio actions. The built-in `voice_session` also needs the shared duplex streams supplied by passing a `MediaDevices` instance directly. Behaviors that use `capture_frame` keep the same name, arguments, and result format. An additional sensor can supply its own capability and resource through the same interface. [Device contract](../hardware_sdk/capability.py) · [Lamp profile](../robot_profiles/lamp.py)

## Device sessions and run claims

A session keeps the physical device ready between commands. A claim grants one run access to the resource while its action executes. An empty owner map in `GET /api/v1/resources` means the resource is idle. [Device bindings](../runtime/bindings/hardware.py) · [Resource board](../runtime/resources.py)

| Resource | Between commands | During an action |
|---|---|---|
| `camera.rgb` | An OpenCV worker reads V4L2 frames and retains the latest frame and its timestamp. | `capture_frame` checks freshness, scales and encodes the frame as PNG, and completes synchronously. [Camera driver](../hardware_sdk/camera.py) |
| `audio.input` | A mono PortAudio input stream is open. Its callback discards idle samples. | `record_audio` returns a 16 kHz PCM WAV. A voice run streams microphone samples even while a dance owns the speaker. [Audio driver](../hardware_sdk/audio.py) |
| `audio.output` | One PortAudio output stream supplies silence while idle. | `speak` synthesizes a local WAV with Flite. Speech, dance clips, and GPT-Live playback use the same output callback. [Speech synthesis](../hardware_sdk/speech.py) · [Audio driver](../hardware_sdk/audio.py) |

The `idle_motion` run waits for five seconds of free motion, then takes a yieldable write claim. Each movement window and each rest gets an independent integer draw from 1 through 30 seconds. The SDK fits motion to the window and settles at its starting pose. The runtime releases the claim for the rest. A foreground release starts a fresh five-second eligibility wait. The activity stream records acquisition, rest, and interruption under the same run ID.

Successful frame and recording payloads are attached to their run as `result.mime_type` and `result.data_base64`. The viewer's state stream carries pose, light, and active visual tracks. [Run snapshots](../runtime/run.py) · [Viewer](../sim/viewer/main.js)

## How a greeting runs

A client posts `{"name":"greet_person"}` to `/api/v1/actions/run_behavior`. The runtime resolves the SDK capability and requests write access to both resources. Idle motion yields when both claims can be granted. If a foreground run owns either one, the greeting fails with HTTP 409 before either output starts.

```mermaid
stateDiagram-v2
    [*] --> Acquiring
    Acquiring --> Running: All claims acquired
    Acquiring --> Failed: Resource conflict
    Running --> Success: Capability finished
    Running --> Canceled: Cancel or stop
    Running --> Failed: Execution error
```

The SDK validates both tracks before starting them together. The runtime holds the claims until the longer track finishes. Canceling freezes the greeting at its current pose and brightness. Every transition out of the running state releases its claims. A viewer joining midway receives the current pose and brightness on its first event. [Lamp execution](../robot_sdk/lamp.py) · [HTTP and event stream](../api/server.py)

## How acknowledgement runs

Post `{"name":"acknowledge"}` to `/api/v1/actions/run_behavior`. The statechart acquires the `nod` capability's `lamp.motion` write claim once. Inside `running`, each internal `next_cycle` transition calls the SDK's `nod` capability. The next cycle starts on the timeline where the preceding cycle ended. The server refreshes runs even with no viewer connected, and late refreshes sample the corresponding point in the sequence. The physical state reports `motion: "nod"` while the run record identifies `acknowledge`.

All three cycles share the same run ID and claim. A concurrent pulse or blink owns `lamp.led` independently. Completion, cancellation, or an SDK failure releases motion. Canceling midway freezes the head at its current pitch and discards the remaining repetitions. [Run statechart](../runtime/run.py)

## How a musical dance runs

With a speaker configured, the profile binds each of the three musical dances to a local WAV via the SDK's internal `play_clip` capability. Clients select a dance by name. The runtime admits motion, LED, and speaker claims together. The speaker callback reports when the first samples become audible, and the binding anchors the visual score to that time. The run releases all three claims when both playback and the visual tracks finish. A missing clip fails the run. Omitting the speaker gives the same dance a motion-and-LED binding. [Soundtrack binding and clip names](../robot_profiles/lamp.py) · [Clip preparation](behaviors.md#try-the-musical-dances)

## How a face alert reaches the trace and voice

With a configured webcam, `detect_person` runs as a separately cancelable action. Its worker samples the camera's timestamped frame roughly five times per second. A sustained frontal detection latches the encounter. Profile detections can keep it latched when someone turns aside. Fresh empty samples re-arm it, and gaps in the stream reset the dwell and absence timers. [Detector and encounter timing](../hardware_sdk/face_detection.py)

On refresh the controller drains the detector's pending observations once. It records each `face_alert` under the emitting run ID with the frame's observation time, then passes it to active bindings that handle the event. The activity stream retains the latest 256 events across runs. The viewer orders run cards by latest activity and shows the detector's latest retained alert time even when its card is collapsed. [Controller](../runtime/controller.py) · [Activity history](../runtime/activity.py) · [Request trace](../sim/viewer/activity.js)

The voice binding keeps the latest observation from its own session lifetime. After the Live handshake, a fresh alert enters the conversation through an internal `face_alert` event in either the duplex or listening substate. The worker sends a `session.commentary.append` with the observation, lamp activity and speaker availability. GPT-Live can speak, delegate a gesture, or keep listening. Voice drops alerts older than two seconds. The trace still shows when the camera observed them. [Conversation](../voice_harness/session.py) · [Live transport](../voice_harness/live.py)

## How voice requests a behavior

A `voice_session` run owns the microphone and speaker. Its conversation statechart receives the internal `start`, `face_alert`, `lend_speaker`, `return_speaker`, and `finish` events. The two active substates distinguish full-duplex conversation from listening during a soundtrack. The outer run stays `RUNNING` in both. The resource board checks all of a dance’s claims before asking the conversation to yield audio output. On dance exit it restores ownership if that conversation is still alive. [Conversation statechart](../voice_harness/session.py) · [Resource board](../runtime/resources.py)

The WebSocket worker moves PCM and GPT-Live messages. Completed tool calls enter a bounded queue. On its next refresh the controller validates and admits each command under the same lock it uses for HTTP callers. The tool bridge correlates the immediate receipt and any later terminal outcome with the call ID and run ID. A disconnected voice session drops its own pending requests. Previously admitted lamp runs keep their own lifetimes. [Tool bridge](../voice_harness/tools.py) · [GPT-Live connection](../voice_harness/live.py)

## Adding another robot

1. Build a profile for the new SDK. Each binding gives a semantic capability name, its argument schema and claims, and three lifecycle callbacks. `start(arguments, start_at)` starts one cycle and returns its planned duration in seconds, or `None` when device timing is unknown. `active(snapshot)` reports whether that cycle is in progress. `cancel()` stops work on its claimed devices. An optional `result()` returns data on success. The profile supplies snapshots and a monotonic clock. The lamp simulator can backdate a cycle to sample its timeline after a late refresh. A physical adapter can use its device's playback and completion signals. [Binding contract](../runtime/bindings/__init__.py)
2. Map the robot's SDK methods to the behaviors they support. For example, bind an antenna dip under `nod` and claim `antenna`. Calling `supported_behaviors(bindings)` then exposes `acknowledge` as three antenna dips. Pass single-cycle gestures such as `curious` as the second argument. Shared `spin` plays once, while `pulse` and `blink` each play three cycles when their bindings exist. For one LED cycle, pass `{"cycles":1}` as the arguments to `blink` or `pulse`.
3. Pass the profile to `Runtime(profile)`. Each instance owns its own run history and resource board. The same profile definitions drive action discovery and admission. To expose a new profile through the CLI, add its factory to the launcher’s `PROFILES` mapping. The current HTTP server serves the lamp model and viewer; a different body also needs its own model mapping and renderer.

[Profile contract](../runtime/profile.py) · [Lamp profile](../robot_profiles/lamp.py) · [Second SDK binding example](../tests/test_runtime_profile.py)

The host drives run progression. Reading a run or snapshot advances all active runs under the runtime lock. In an embedded application, call one of these methods from the host's update loop. The HTTP server already does this in its service loop. [Python embedding example](runtime-guide.md#control-the-lamp-from-python)

## Extending the action catalog

To add a lamp gesture or light effect, register a timed `Composition` in `GESTURES` or `LIGHT_EFFECTS`. At lamp construction, the SDK publishes each composition in its flat `capabilities` catalog. Direct SDK callers execute a capability by name. The lamp binding derives claims from the capability’s outputs. The profile binds the resulting SDK capabilities and adds repetition counts from the shared repertoire. For example, the SDK plays one `pulse` and the runtime's `run_behavior` plays three. [SDK catalog](../robot_sdk/capabilities/catalog.py) · [Compositions](../robot_sdk/capabilities/compositions.py) · [Behavior definitions](../runtime/behaviors.py)

Use `fields(...)` to declare a closed argument object and `number(low, high)` for a bounded numeric field. Strings support an `enum` and a whole-string `pattern`. Boolean fields accept JSON `true` and `false`. Catalog construction checks nested parameter schemas and reports unsupported types or keywords with the field path. [Action schemas](../contracts/action_schema.py)

## Repository layout

Start with the [lamp profile](../robot_profiles/lamp.py) to see what runs on this robot. The [built-in resource names](../contracts/resource_names.py) identify its motion, LED, camera, microphone, and speaker. `lamp_profile().resources` gives the inventory for the configured lamp. Each [SDK binding](../runtime/bindings/) declares which resources its capability claims, and the [resource board](../runtime/resources.py) tracks their current owners.

| Directory | Responsibility |
|---|---|
| [`docs/`](./) | Architecture diagrams and design notes |
| [`robot_sdk/models/lamp/`](../robot_sdk/models/lamp/) | Supplied URDF, lampshade mesh, and reference image |
| `contracts/` | Action argument schemas and resource names shared by the SDKs and runtime |
| `robot_sdk/` | Primitive and composed lamp capabilities, URDF-derived limits, and motion and light timelines |
| `hardware_sdk/` | Host webcam capture and face detection, microphone recording, and speaker output |
| `runtime/` | Robot-independent behavior statecharts, admission, and run ownership |
| [`voice_harness/`](../voice_harness/) | Conversation statechart, GPT-Live transport, and lamp tool dispatch |
| `robot_profiles/` | Assemble each robot's configured SDK bindings, resource inventory, and supported actions |
| `api/` | HTTP commands, state and activity streams, and local file serving |
| `sim/` | 3D lamp viewer, resource ownership dashboard, and request trace |
| `tests/` | SDK, runtime, and HTTP integration tests |
