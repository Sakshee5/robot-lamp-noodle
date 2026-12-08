# Lamp runtime architecture

`.venv/bin/python -m runtime --profile lamp` starts one Python process. The launcher selects the lamp profile and passes its runtime and viewer model to the loopback HTTP server. The server uses that model for the viewer’s camera settings, joint names, URDF, and mesh directory. The browser renders the simulated body. The camera, microphone, and speaker belong to the runtime host. [Launcher](../runtime/__main__.py) · [Lamp profile](../robot_profiles/lamp.py) · [HTTP server](../api/server.py)

The greeting walkthrough explains the vocabulary and design rationale used below. [How behaviors work](behavior-model.md)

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
        media -->|Timestamped camera frames| detector[Perception face detector]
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
3. The CLI calls `runtime.launch()` to submit each configured launch entry in profile order and prints its run ID. The lamp profile starts `scheduler` at launch, `voice_session` when both audio endpoints are configured, and `detect_person` when a webcam is configured. `--no-voice` disables automatic voice starts. The WebSocket worker logs `GPT-Live connected` after the handshake. An audio or connection failure is recorded on the voice run.
4. The HTTP server accepts commands and refreshes runs even while the viewer is closed. Ctrl+C or SIGTERM exits the server, cancels active runs, and closes the device sessions. An embedded application that creates its own runtime drives it from its update loop and calls `close()` on exit. [Runtime lifecycle](../runtime/controller.py) · [Embedding example](runtime-guide.md#control-the-lamp-from-python)

## Capabilities, resources, and behaviors

Each entry in `RobotProfile.behaviors` names a capability and a run statechart. During profile construction, the adapter maps portable resource roles such as `body.motion` to physical resources such as `lamp.motion`. The runtime resolves the behavior against the binding that supplies its SDK callbacks. The scheduler and its one-shot idle movements use the shared `Run` chart. The catalog declares which claims a behavior yields to other runs. [Behavior catalog](../runtime/behaviors/catalog.py) · [Definition and selection](../runtime/behaviors/definition.py) · [Lamp adapter](../adapters/lamp.py) · [Scheduler rules](../runtime/behaviors/scheduler.py)

The profile exposes a behavior only when its operation is bound, its concrete resources exist, and the binding implements the declared access, event and handoff requirements. HTTP discovery, invocation, voice tool selection and startup all use that selection. In the action catalog, `requires` shows the minimum resources mapped to this robot, and `claims` shows the resources the configured implementation actually uses. A visual dance can also borrow a configured speaker. The resource board checks current ownership when each run starts.

| Configured hardware | Available audio behaviors |
|---|---|
| Microphone and speaker with duplex streaming | `record_audio`, `speak`, `voice_session` |
| Microphone alone | `record_audio` |
| Speaker alone | `speak`. Dances can play a soundtrack when the adapter provides `play_clip`. |
| Neither audio endpoint | Body behaviors and visual dances remain available. |

The [media adapter](../adapters/media.py) accepts individual device operations or a `MediaDevices` instance. A third-party adapter can provide a `HardwareAdapter` with its operations and stream callbacks. `voice_audio()` opens access to a [duplex audio interface](../hardware_sdk/duplex.py), and `latest_frame()` supplies a monotonic timestamp and a BGR frame for face detection. Direct recording and playback operations alone enable the corresponding one-shot behaviors. SDK callers can continue using native commands independently of the runtime.

## Device sessions and run claims

A session keeps the physical device ready between commands. A claim grants one run access to the resource while its action executes. An empty owner map in `GET /api/v1/resources` means the resource is idle. [Device bindings](../adapters/media.py) · [Resource board](../runtime/resources.py)

| Resource | Between commands | During an action |
|---|---|---|
| `camera.rgb` | An OpenCV worker reads V4L2 frames and retains the latest frame and its timestamp. | `capture_frame` checks freshness, scales and encodes the frame as PNG, and completes synchronously. [Camera driver](../hardware_sdk/camera.py) |
| `audio.input` | A mono PortAudio input stream is open. Its callback discards idle samples. | `record_audio` returns a 16 kHz PCM WAV. A voice run streams microphone samples even while a dance owns the speaker. [Audio driver](../hardware_sdk/audio.py) |
| `audio.output` | One PortAudio output stream supplies silence while idle. | `speak` synthesizes a local WAV with Flite. Speech, dance clips, and GPT-Live playback use the same output callback. [Speech synthesis](../hardware_sdk/speech.py) · [Audio driver](../hardware_sdk/audio.py) |

The launch-started `scheduler` owns no physical resources. Its idle rule watches the resource board for a continuous free period and emits `idle_motion_due` with a randomly drawn `duration_s` of 5–10 seconds. The lamp profile routes that payload into a new `idle_motion` run with a yieldable motion claim. Foreground movement ends that run and its eventual release starts a fresh 60-second wait. An idle release starts a random 30–60 second rest. The scheduler trace records the payload and each child run identifies its source and trigger event.

To add a timing rule, declare its event in the scheduler catalog entry and register its rule factory in the profile's scheduler binding. Each scheduler run creates its own rule instances. A rule's `poll(now, board)` emits observations, and the profile routes those observations to supported behaviors. Existing fixed-interval `StartPolicy.schedule` entries continue to directly start their configured behavior. [Scheduler binding](../runtime/behaviors/scheduler.py)

Successful frame and recording payloads are attached to their run as `result.mime_type` and `result.data_base64`. The viewer's state stream carries pose, light, and active visual tracks. [Run snapshots](../runtime/run.py) · [Viewer](../sim/viewer/main.js)

## How a webcam target becomes a joint pose

A click supplies an image point with `x` and `y` measured from 0 to 1 starting at the top left. The accompanying `aspect` is the frame width divided by its height. A targeted greeting uses the center of the detected face box in those same coordinates. The lamp profile supplies the fixed webcam position, field of view, and working distance. The adapter uses them to project the image point onto the working plane and passes the resulting position to the lamp SDK in meters relative to the lamp base. [Lamp profile](../robot_profiles/lamp.py) · [Webcam adapter](../adapters/webcam_aim.py)

The SDK chooses a base, shoulder, and elbow pose, then uses the arm geometry to calculate the neck and head angles that point the shade at the target. A future RGB-D adapter could use the measured depth at the selected pixel and the calibrated camera pose to supply the same base-relative target. For a head-mounted camera, that pose depends on the joint angles when the frame was captured. [Pointing solver](../robot_sdk/aiming.py) · [Aiming behavior](behaviors.md)

## How a greeting runs

A client posts `{"name":"greet_person"}` to `/api/v1/actions/run_behavior`. The runtime checks the latest face observation before requesting motion and LED access. A missing, stale, or ambiguous face fails the run with HTTP 409. A successful check supplies the SDK with that face’s position in lamp-base coordinates. Idle motion yields when both claims can be granted. If a foreground run owns either one, the greeting fails with HTTP 409 before either output starts.

```mermaid
stateDiagram-v2
    [*] --> Acquiring
    Acquiring --> Running: All claims acquired
    Acquiring --> Failed: Face unavailable or resource conflict
    Running --> Success: Capability finished
    Running --> Canceled: Cancel or stop
    Running --> Failed: Execution error
```

The SDK validates both tracks before starting them together. The runtime holds the claims until the longer track finishes. Canceling freezes the greeting at its current pose and brightness. Every transition out of the running state releases its claims. A viewer joining midway receives the current pose and brightness on its first event. [Lamp execution](../robot_sdk/lamp.py) · [HTTP and event stream](../api/server.py)

## How acknowledgement runs

Post `{"name":"acknowledge"}` to `/api/v1/actions/run_behavior`. The statechart acquires the `nod` capability's `lamp.motion` write claim once. Inside `running`, each internal `next_cycle` transition calls the SDK's `nod` capability. The next cycle starts on the timeline where the preceding cycle ended. The server refreshes runs even with no viewer connected, and late refreshes sample the corresponding point in the sequence. The physical state reports `motion: "nod"` while the run record identifies `acknowledge`.

All three cycles share the same run ID and claim. A concurrent pulse or blink owns `lamp.led` independently. Completion, cancellation, or an SDK failure releases motion. Canceling midway freezes the head at its current pitch and discards the remaining repetitions. [Run statechart](../runtime/run.py)

## How a musical dance runs

With a speaker configured, the profile binds each of the three musical dances to a local WAV via the SDK's internal `play_clip` capability. Clients select a dance by name. The runtime admits motion, LED, and speaker claims together. The speaker callback reports when the first samples become audible, and the binding anchors the visual score to that time. The run releases all three claims when both playback and the visual tracks finish. A missing clip fails the run. Omitting the speaker gives the same dance a motion-and-LED binding. [Clip selection](../robot_profiles/lamp.py) · [Soundtrack binding](../runtime/bindings/soundtrack.py) · [Clip preparation](behaviors.md#try-the-musical-dances)

## How a face alert reaches the trace and voice

The behavior catalog declares `detect_person` as a continuous camera reader that emits `face_alert`. The media binding starts and cancels the perception worker and exposes its queued timestamps to the runtime under that event name. The worker samples the camera's timestamped frame roughly five times per second. A sustained frontal detection latches the encounter. Profile detections can keep it latched when someone turns aside. Fresh empty samples re-arm it, and gaps in the stream reset the dwell and absence timers. [Behavior declaration](../runtime/behaviors/catalog.py) · [Detector binding](../adapters/media.py) · [Detector and encounter timing](../perception/face_detection.py)

On refresh the controller drains the detector's pending observations once. It records each `face_alert` under the emitting run ID with the frame's observation time, then delivers it to active handlers. If the profile enables a `face_alert` start for an inactive behavior, the runtime admits it with the configured arguments and delivers the triggering observation to its handler. The activity stream retains the latest 256 events across runs. The viewer orders run cards by latest activity and shows the detector's latest retained alert time even when its card is collapsed. [Controller](../runtime/controller.py) · [Activity history](../runtime/activity.py) · [Request trace](../sim/viewer/activity.js)

The default lamp profile starts voice at launch or by explicit call. A face alert reaches an active voice session. The same alert triggers `greet_person` independently of voice, subject to motion and LED availability. After the Live handshake, a fresh alert enters the conversation through an internal `face_alert` event in either the duplex or listening substate. The worker sends a `session.commentary.append` with the observation, lamp activity and speaker availability. For this event, GPT-Live is prompted to say hello after the person finishes speaking and to stay silent when the speaker is unavailable. Voice drops alerts older than two seconds. The trace still shows when the camera observed them. [Conversation](../voice_harness/session.py) · [Live transport](../voice_harness/live.py)

## How voice requests a behavior

A `voice_session` run owns the microphone and speaker. Its conversation statechart receives the internal `start`, `face_alert`, `lend_speaker`, `return_speaker`, and `finish` events. The two active substates distinguish full-duplex conversation from listening during a soundtrack. The outer run stays `RUNNING` in both. The resource board checks all of a dance’s claims before asking the conversation to yield audio output. On dance exit it restores ownership if that conversation is still alive. [Conversation statechart](../voice_harness/session.py) · [Resource board](../runtime/resources.py)

GPT-Live decides when to delegate a physical request or a social intent, such as a silent acknowledgment. With managed Responses delegation, the Live service supplies the conversation context. Sol chooses a behavior using the descriptions and repetition defaults in the `run_behavior` schema, which the profile builds from its available body behaviors. [Interaction prompt](../voice_harness/prompts/interaction.md) · [Delegation prompt](../voice_harness/prompts/delegation.md)

The WebSocket worker moves PCM and GPT-Live messages. Completed tool calls enter a bounded queue. On its next refresh the controller validates and admits each command under the same lock it uses for HTTP callers. The tool bridge correlates the immediate receipt and any later terminal outcome with the call ID and run ID. A disconnected voice session drops its own pending requests. Previously admitted lamp runs keep their own lifetimes. [Tool bridge](../voice_harness/tools.py) · [GPT-Live connection](../voice_harness/live.py)

## Adding another robot

1. Write an adapter alongside the [lamp](../adapters/lamp.py) and [media](../adapters/media.py) adapters. Wrap native SDK calls in a named `Binding` that declares the physical resources it controls and implements `start(arguments, start_at)`, `active(snapshot)`, and `cancel()`. An optional `result()` returns data on success. The vendor library keeps its own names, types and lifecycle.
2. In the robot profile, select entries from `BUILTIN_BEHAVIORS` and any custom definitions. Supply the adapter's inventory and map portable roles to its physical resource names. For example, a robot with an antenna can offer a three-dip acknowledgement using the existing definition.

   ```python
   repertoire = {"acknowledge": BUILTIN_BEHAVIORS["acknowledge"]}
   behaviors = supported_behaviors(repertoire, bindings, resources=("antenna",),
                                   resource_map={BODY_MOTION: "antenna"})
   ```

   This requires the adapter to bind a `nod` operation that writes the antenna. Two roles that map to the same physical resource share one ownership record.
3. Pass the selected behaviors, bindings, resources, clock and snapshot function to `RobotProfile`. Select [launch, event, scheduled and explicit starts](runtime-guide.md#configuring-behavior-starts) from the supported repertoire. `Runtime(profile)` validates the catalog and controls admission. For the lamp, pass a `repertoire` mapping to `lamp_profile` to choose a subset or add a custom behavior. For the CLI, register the profile factory and its viewer model factory together in the launcher's `PROFILES` mapping. The viewer model supplies the path to the URDF, camera position and target, and a joint-name mapping. The server mounts the URDF’s directory at `/robot/` so relative mesh URLs resolve.

[Profile contract](../runtime/profile.py) · [Lamp profile](../robot_profiles/lamp.py) · [Second SDK binding example](../tests/test_runtime_profile.py)

The host drives run progression. Reading a run or snapshot advances all active runs under the runtime lock. In an embedded application, call one of these methods from the host's update loop. The HTTP server already does this in its service loop. [Python embedding example](runtime-guide.md#control-the-lamp-from-python)

## Extending the action catalog

To add a lamp gesture or light effect, register a timed `Composition` in `GESTURES` or `LIGHT_EFFECTS`. The SDK publishes that operation in its `capabilities` catalog. To offer it through the behavior API, add a `Behavior` to the profile's repertoire with its operation name and resource requirements. A custom behavior can also reuse an existing operation with preset arguments or a repetition count. For example, the SDK plays one `pulse` and the built-in behavior plays three. [SDK catalog](../robot_sdk/capabilities/catalog.py) · [Compositions](../robot_sdk/capabilities/compositions.py) · [Behavior contracts](../runtime/behaviors/catalog.py)

Use `fields(...)` to declare a closed argument object and `number(low, high)` for a bounded numeric field. Strings support an `enum` and a whole-string `pattern`. Boolean fields accept JSON `true` and `false`. Catalog construction checks nested parameter schemas and reports unsupported types or keywords with the field path. [Action schemas](../contracts/action_schema.py)

## Repository layout

Start with the [lamp profile](../robot_profiles/lamp.py) to see what runs on this robot. The [built-in resource names](../contracts/resource_names.py) identify its motion, LED, camera, microphone, and speaker. `lamp_profile().resources` gives the inventory for the configured lamp. Each [SDK adapter](../adapters/) declares which resources its capability claims, and the [resource board](../runtime/resources.py) tracks their current owners.

| Directory | Responsibility |
|---|---|
| [`docs/`](./) | Architecture diagrams and design notes |
| [`robot_sdk/models/lamp/`](../robot_sdk/models/lamp/) | Supplied URDF, lampshade mesh, and reference image |
| `contracts/` | Action argument schemas and resource names shared by the SDKs and runtime |
| `robot_sdk/` | Primitive and composed lamp capabilities, URDF-derived limits, and motion and light timelines |
| `hardware_sdk/` | Host webcam capture, microphone recording, and speaker output |
| [`perception/`](../perception/) | Face classification and encounter timing from timestamped frames |
| `runtime/` | Robot-independent behavior statecharts, admission, and run ownership |
| [`voice_harness/`](../voice_harness/) | Conversation statechart, GPT-Live transport, and lamp tool dispatch |
| [`adapters/`](../adapters/) | Translate native SDK operations, resources and streams into runtime bindings |
| [`runtime/behaviors/`](../runtime/behaviors/) | Define the behavior contracts and their statecharts |
| `robot_profiles/` | Assemble each robot's configured SDK bindings, resource inventory, and supported actions |
| `api/` | HTTP commands, state and activity streams, and local file serving |
| `sim/` | 3D lamp viewer, resource ownership dashboard, and request trace |
| `tests/` | SDK, runtime, and HTTP integration tests |
