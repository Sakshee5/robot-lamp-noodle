# Lamp behaviors

Open the [interactive behavior explorer](../scripts/index.html) to select a behavior, choose an enabled start mode, and trace a request or run ending. Each step includes its implementation source. The diagrams use the lamp profile with camera, microphone, speaker and object model configured. Edit the interface in `scripts/index.html`. Refresh its embedded behavior data with `python -m scripts.render_behavior_diagram`.

Use this reference to look up a behavior’s claims, gesture timing, or soundtrack. For the difference between a behavior, an SDK capability, and a resource, see [How behaviors work](behavior-model.md#four-terms-for-one-greeting).

## Behavior resource inventory

The default lamp profile selects behaviors from the configured body, camera, audio devices, and optional object model. Each row groups behaviors with the same resource claims. A read can share the camera with other readers. A write gives one run control of that resource at a time.

| Resources claimed | Behaviors |
|---|---|
| No device claims | `scheduler` |
| `lamp.motion` (write) | `acknowledge`, `aim_light_at`, `curious`, `droop`, `excited`, `idle_motion`, `move_joints`, `neutral`, `nod`, `spin`, `stand` |
| `lamp.led` (write) | `blink`, `pulse`, `set_light` |
| `lamp.motion`, `lamp.led` (write both) | `greet_person`, `shy` |
| `lamp.motion`, `lamp.led`, `audio.output` (write all three) | `dance_gangnam`, `dance_stayin_alive`, `dance_uptown_funk` |
| `camera.rgb` (read) | `capture_frame`, `detect_objects`, `detect_person`, `locate_face`, `locate_object`, `preview_camera` |
| `camera.rgb` (read), `lamp.motion` (lendable write) | `follow_object` |
| `audio.input` (write) | `record_audio` |
| `audio.output` (write) | `speak` |
| `audio.input`, `audio.output` (write both) | `voice_session` |

The dances require motion and light. They also claim the speaker when configured for soundtrack playback. Voice can lend its speaker to a dance and continue listening on the microphone. `idle_motion` claims the joints only during movement and yields them to foreground work. For the exact claims on a particular robot, inspect `run_behavior.behaviors` in `GET /api/v1/actions`. [Behavior definitions](../runtime/behaviors/catalog.py) · [Lamp profile](../robot_profiles/lamp.py)

## Interrupting an active behavior

The incoming behavior declares its allowed peers in the [behavior catalog](../runtime/behaviors/catalog.py). The runtime checks the live owners of all required resources before it interrupts them. These defaults apply to explicit HTTP, dashboard, and user-directed voice requests.

| Incoming request | Interaction with an active run |
|---|---|
| Musical dance | Borrows motion from a follower and the configured speaker from voice. Replaces an earlier dance or greeting. Asking for the same song again restarts it. The final dance returns each loan to its surviving lender. |
| Nod, acknowledgment, spin, expressive gesture, or greeting | Can borrow motion from a follower. A gesture that needs the LED must also obtain it. An automatic face alert or volunteered gesture leaves the follower in control. |
| Aim, follow, joint movement, stand, droop, or neutral | Supersedes an earlier pointing task, posture, dance, or gesture on the same joints. A follow request resolves its target first. A missing or ambiguous target leaves the current task running. Asking for the same track continues the existing run and ends an interrupting dance. |
| Color or brightness change | Replaces a standalone blink or pulse. A dance or greeting using the LED keeps control. LED-only work can run alongside tracking. |
| Camera, recording, speech, or voice session | Camera readers can share across bindings. A second invocation of an occupied sensor or audio binding reports busy. Recording and speech retain their device claims until they finish or are canceled. |

At launch, the lamp starts the `scheduler` behavior. Each `idle_motion_due` event supplies a duration for a new one-shot `idle_motion` run. An admitted foreground action can end that movement by taking the joints. Once it releases motion, the scheduler waits for 60 seconds of free motion before requesting another movement. The SDK reports its underlying movement as `idle_shift`. By default an event, schedule, or volunteered voice gesture can use free resources and yielding idle motion. Unlisted foreground conflicts return `RESOURCE_BUSY`. Replacing a run ends its whole operation, including any soundtrack. If hardware fails after the old operation has stopped, the receipt reports failure and any surviving lenders regain their resources.

## Directed light

Call `aim_light_at` with `{"x":0.75,"y":0.35,"aspect":1.333333}` to aim at a normalized point in the unmirrored webcam image. Aspect is frame width divided by height. The base shares the sideways turn with the neck. The shoulder and elbow bend toward lower targets and open toward higher ones. From that posture the shade aims through the selected point. All five joints ease together from the current pose under their speed limits. Each click starts a one-shot run. It releases the motion claim on arrival and leaves the lamp in that pose. A new explicit aim redirects a moving lamp and supersedes a dance or an earlier follow. The LED can be adjusted independently. The viewer’s glow marks the actual simulated beam center and the small white outline marks the requested point. The model’s joint limits can leave them separated.

Use `{"direction":"left"}` for a horizontal nudge or `{"direction":"up-right"}` to move on both axes in one run. The eight directions are left, right, up, down, up-left, up-right, down-left and down-right. With a valid webcam selection, each requested axis moves 5% of the image dimension, stopping at the image edge. At startup or after a gesture such as droop clears the selection, each requested axis moves the shade 5° from its current joint angles, within its stops. These pose-relative moves preserve the arm posture and work with the webcam off.

The laptop profile supplies a fixed camera pose, a 62° horizontal field of view and a working plane 60 cm in front of the lens. At that depth the image spans about 72 cm horizontally. The adapter maps the image point onto this plane and passes an XYZ point to the lamp SDK. Absolute SDK targets take meters in the URDF `base_link` frame, for example `lamp.execute("aim_light_at", {"x": -0.72, "y": 0.18, "z": 0.77})`. The same analytic pointing solver serves aiming and targeted greetings.

`locate_face` returns an aim point for a single frontal face in a fresh frame. If it finds zero or multiple frontal faces, the run returns `FAILED` with code `BEHAVIOR_FAILED` and the detected count. The HTTP action returns this receipt with status 200. A voice session that requested the lookup receives the reason in its tool output and can continue the conversation. Opening the webcam preview shares one `preview_camera` read claim across viewers and releases it when the last viewer disconnects.

`detect_objects` starts at launch with a webcam and the installed YOLO26n model. It keeps local, timestamped tracks for supported tabletop objects. The detector runs in the background. Object sightings update the tracks without triggering a voice response. `locate_object` with `{"object":"book"}` returns a fresh normalized aim point and a `track_id`. With several objects of the requested type, supply `"side":"left"` or `"side":"right"` to select one.

`follow_object` takes the same selector or an object name and a previously located `track_id`. It starts aiming immediately, skips small changes in the detected center, and lends motion to dances while the detector keeps watching. A brief occlusion holds the pose. More than a second without a sighting, or an ambiguous association that retires the selected track, ends the run with `reason: target_lost`. A dance retains motion if the target disappears during playback. Cancel the follow run to release its claim explicitly. [Interactive follow walkthrough](../scripts/index.html#follow_object) · [Model setup and demo](../README.md#follow-a-tabletop-object)

When `detect_person` has seen exactly one frontal face in its latest sample (up to one second old), `greet_person` aims at the center of that face in the webcam view. It takes the position once at the start of the greeting, blinks after the turn, then returns to neutral. The detector supplies the position even with the webcam panel closed. If the detector is unavailable or its latest sample has expired, contains no frontal face, or contains several, the run fails with `PRECONDITION_FAILED` before claiming motion or light.

## Gesture repertoire

| Name | What the lamp does | Seconds from rest | Outputs |
|---|---|---:|---|
| `nod` | Dip the shade 22° and return | 0.95 | Motion |
| `acknowledge` | Play three SDK nods back to back, holding motion for the whole runtime behavior | 2.85 | Motion |
| `spin` | Move all joints to neutral, sweep the base to −100° and +100°, then return to neutral | 6.98 | Motion |
| `neutral` | Return all joints to the startup pose and hold it | 0.00 | Motion |
| `pulse` | Fade to dark, full, and back three times | 5.70 | LED |
| `blink` | Blink three times, then restore the starting brightness | 1.08 | LED |
| `dance_gangnam` | Wind up on the vocal pickup, ride eight kicks with alternating side steps and bright landings, freeze, then release | 5.19 + playback latency | Motion + LED + configured speaker |
| `dance_uptown_funk` | Wind left, turn in six locked horn hits, then rewind with pink, gold and ice-blue accents | 6.30 + playback latency | Motion + LED + configured speaker |
| `dance_stayin_alive` | Coil into a broad disco turn under mint and violet pulses, lock high, then slash low and point again | 7.17 + playback latency | Motion + LED + configured speaker |
| `excited` | Tuck, spring up twice with alternating glances, then lift the shade one last time | 3.05 | Motion |
| `curious` | Glance sideways, hesitate, then turn the body to get a closer look | 3.60 | Motion |
| `shy` | Fold away and dim, then peek back over the arm as the light returns | 3.60 | Motion + LED |
| `greet_person` | Turn toward the face, hold for one blink, then return to neutral | 2.80 or longer with joint speed limits | Motion + LED |
| `stand` / `droop` | Straighten up / settle into a slouch and hold the resulting pose | 1.27 / 1.40 | Motion |

Call `lamp.execute("neutral", {})` in the SDK or send `{"name":"neutral"}` to `run_behavior` through the API. The return takes as long as the joint speed limits require and finishes immediately when already neutral. State reports `is_neutral: true` whenever motion is idle and all joints are at their startup angles, including while a light effect plays.

The dances and emotional reactions return to the pose they started in. Motion-only gestures can run alongside a separate LED effect. With `{"cycles":1}` in the behavior arguments, `pulse` fades to dark, up to full, then back to the previous brightness in 1.90 s. `blink` snaps off for 0.18 s and on for 0.18 s, then restores the previous brightness.

## Reading capture and spin traces

`capture_frame` checks the latest frame after acquiring the camera. The request trace shows its age, the 200 ms limit, and whether it passed. A frame exactly 200 ms old passes. A stale or missing frame fails the run immediately. On success the SDK encodes the frame it checked. Face detection keeps its own sampling policy.

`spin` holds the joints throughout its `neutral` and `sweep` phases. The trace records when each phase begins on the motion timeline. From neutral both begin immediately. From another pose the sweep waits for the joints to reach neutral at their configured speeds. Canceling during preparation freezes the current pose.

## Try the musical dances

Start the [simulator](../README.md#run-the-simulator), then send any of the three dance names from a second terminal. Sound plays on the runtime host.

```sh
curl -sS http://127.0.0.1:8765/api/v1/actions/run_behavior \
  -H 'Content-Type: application/json' -d '{"name":"dance_gangnam"}'
```

All three dances start their visual score from the speaker’s reported playback position. The run owns motion, LED and speaker until the tracks finish. Canceling it stops the speaker and freezes the lamp. With `--speaker none`, the same command previews the motion and LED.

The demo clips live in `assets/audio/` and are excluded from Git. A dance with a configured speaker needs its matching WAV on disk. To reproduce the cuts on another machine, start at the beginning of each linked source MP3.

| Excerpt | Output WAV | Cut length (s) | Fade starts (s) | Fade length (s) |
|---|---|---:|---:|---:|
| [Gangnam Style](https://www.myinstants.com/en/instant/gangnam-style/) | `gangnam-hook.wav` | 5.18636 | 5.095 | 0.09136 |
| [Uptown Funk](https://www.myinstants.com/en/instant/uptown-funk/) | `uptown-funk.wav` | 6.30 | 6.19 | 0.11 |
| [Stayin’ Alive](https://www.myinstants.com/en/instant/staying-alive-77100/) | `stayin-alive.wav` | 7.17 | 7.05 | 0.12 |

For example, to prepare the Uptown Funk excerpt from your local copy, run

```sh
mkdir -p assets/audio
ffmpeg -i uptown-source.mp3 -t 6.30 -af 'afade=t=out:st=6.19:d=0.11' \
  -ar 44100 -ac 1 -c:a pcm_s16le assets/audio/uptown-funk.wav
```
