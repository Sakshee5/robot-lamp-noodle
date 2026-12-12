# How behaviors work

Imagine asking four machines to greet someone. A robot with an arm can wave. A laptop can show “Hello!” on its screen. The caller may care about the greeting and leave the choice of movement or display to the machine. The same caller might specifically ask for a *silent* greeting in a quiet room. That difference tells us what belongs in the behavior’s name and what the robot profile can decide.

## Four terms for one greeting

| Term | Question it answers | Example on the lamp |
|---|---|---|
| **Behavior** | What interaction can a caller request? | `greet_person` turns the lit shade toward the detected face, blinks, and returns to rest. |
| **Capability** | Which operation can an SDK perform? | The lamp SDK exposes a coordinated motion-and-light operation, also named `greet_person`. A behavior can also repeat an operation, as `acknowledge` does with three calls to `nod`. |
| **Resource** | What needs coordinated access while the operation runs? | The greeting claims `lamp.motion` for the joints and `lamp.led` for the light. |
| **Profile** | What can this configured machine run, and how may those behaviors start? | The lamp profile connects behavior definitions to SDK operations through adapters, checks their resource requirements, and selects start rules. |

An **adapter** is the translation between the SDK and the runtime. For example, it maps the lamp SDK’s motion output to the physical resource `lamp.motion`. A vendor SDK can keep its own method names. [Lamp adapter](../adapters/lamp.py) · [Lamp profile](../robot_profiles/lamp.py)

## One greeting across four form factors

Suppose a caller could ask for `greet_in_place`. The table sketches how four profiles could implement it. The shipped profile is the five-joint lamp, whose public greeting is `greet_person`. The other rows are design examples, and their operation names are illustrative.

| Example machine and resource inventory | Possible trigger | Operation for the greeting | Resources the greeting writes |
|---|---|---|---|
| Unitree Go2 with `camera.rgb`, `lidar.scan`, `base.motion` | A camera detector reports a visitor | Lift a paw | `base.motion` |
| Dexmate Vega with `camera.rgb`, `camera.depth`, `base.motion`, `arm.left`, `arm.right`, `torso.motion` | A camera detector reports a visitor | Wave the right arm | `arm.right` |
| Five-joint lamp with `camera.rgb`, `lamp.motion`, `lamp.led` | A camera detector reports a visitor | Turn toward the detected face and blink | `lamp.motion`, `lamp.led` |
| Laptop with `camera.rgb`, `audio.input`, `audio.output`, `display` | A speech behavior recognizes “hi” | Render “Hello!” | `display` |

On the laptop, recognizing “hi” uses the microphone. Once that event has been emitted, drawing text only needs the display. Likewise, the Go2 detector can read the camera while the greeting uses the base. If the greeting itself needed to track the person throughout the paw lift, its requirements would include camera access too.

Give a variation its own public name when the caller needs to choose it. For example, `move_and_greet` promises an approach, while `greet_in_place` promises to stay put. A profile can bind the in-place greeting to a wave or a screen message. In the current runtime each configured behavior name resolves to one binding. [Behavior definitions](../runtime/behaviors/catalog.py) · [Profile resolution](../runtime/profile.py)

## Why behaviors run independently

A detector can answer “Did someone arrive?” even on a machine with no way to speak. It emits `face_alert` and continues watching. The default lamp profile uses the alert to start `greet_person`, even with voice off. An active `voice_session` also receives the alert and can greet the visitor aloud. The detector needs no knowledge of the response.

A profile can enable an explicit backend call, a launch rule, a schedule, or a start rule for an event another behavior emits. For every start method, the lamp checks that its detector has exactly one fresh frontal face before greeting. **Starting a run and handling an event inside an existing run are separate choices.** For example, a profile can opt into starting voice on a face alert. When a voice session is already running, it handles the observation in that session. [Configuring behavior starts](runtime-guide.md#configuring-behavior-starts)

## What happens during one run?

A **run** is one invocation of a behavior. It has its own ID and lifetime. A **state** describes the run’s current condition. Its **statechart** defines which transitions it can take. A greeting starts in `acquiring`, enters `running` when it gets its claims, and ends in `success`, `canceled`, or `failed`. A resource conflict can take it straight from `acquiring` to `failed`. If a voice session requests a greeting and then disconnects, the admitted greeting can still finish. [Run statechart](../runtime/run.py)

A behavior’s duration is independent of its trigger. A launch rule can start a continuous detector that watches through many encounters. An event can start a greeting that finishes after one gesture. The runtime applies the same resource rules to either run.

- **Read.** `detect_person` and `capture_frame` can read the camera concurrently. An exclusive writer needs the readers to release their claims first.
- **Write.** A nod can overlap a blink because the first writes the joints and the second writes the LED. A greeting needs both, so it acquires both together and holds them until the run exits.
- **Lend and borrow.** A conversation can lend its speaker to a dance and keep listening on its microphone. When the dance exits, the still-active conversation regains the speaker.
- **Replace.** A user can switch dances or redirect a pointing task. The outgoing run ends. A successor dance can inherit the motion and speaker loans directly. The catalog declares which named peers a behavior can borrow from or replace on each resource. [Lamp interactions](behaviors.md#interrupting-an-active-behavior)
- **Yield.** Each idle movement has its own run and yields the joints to admitted foreground work. The scheduler stays active and can request another movement later.

For the current lamp, the behavior inventory lists the resources each run can claim. The runtime guide shows how to inspect the owners while the robot is running. [Lamp behavior inventory](behaviors.md#behavior-resource-inventory) · [Inspecting the dashboard](runtime-guide.md#read-the-dashboard)
