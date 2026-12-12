# Refactor the behavior lifecycle contract

**Implementation handoff.** Give a new chat this instruction: “Implement `docs/behavior-contract-refactor.md` end to end. Use the migration order and acceptance criteria in the file.” This is a design for the next change. The repository currently implements the baseline described below.

## Problem and intended result

The lamp already has one behavior catalog, four start modes, a resource board, and a run statechart. The missing piece is one authoritative description of what can happen during each run. Today a reader has to combine a behavior definition, profile overrides, Python binding callbacks, controller branches, and a second interpretation in the diagram generator. Changing a callback can change a run while its diagram continues to tell the old story.

For example, the catalog declares no preconditions for `follow_object`. Its adapter nevertheless rejects a stale detection scene or ambiguous target before acquiring motion. During execution it can hold, resume steering, lend motion, or end on target loss. The run currently reports that last case as `SUCCESS`. The generator recognizes the capability by name and re-creates these branches. It also maintains its own lists of synchronous operations and services, duplicates some timing descriptions, and selects source functions by capability name. [Behavior definition](../runtime/behaviors/definition.py) · [Follower](../adapters/object_follow.py) · [Generator](../scripts/render_behavior_diagram.py)

**Deliver one resolved lifecycle contract per available behavior and profile.** The runtime must execute its rules. The action catalog must publish their serializable description. The interactive explorer must display that description. A new behavior using existing lifecycle concepts should need only its declaration, binding, and profile configuration. Keep the self-contained [interactive explorer](../scripts/index.html) and its existing regeneration command.

## Contract and ownership

Extend the existing `Behavior`, `Binding`, and profile resolver. Keep the resource board responsible for ownership and the SDK responsible for movement, perception, and device I/O. The portable declaration expresses intent. A binding implements named checks and operations and supplies device-specific facts. A profile resolves logical resources, installed capabilities, trigger configuration, and optional hardware into the executable contract. Resolve this once per profile and use that same result for execution and inspection. [Current profile resolver](../runtime/profile.py) · [Binding interface](../runtime/bindings/__init__.py) · [Lamp configuration](../robot_profiles/lamp.py)

| Contract field | Meaning and execution rule |
|---|---|
| Identity and arguments | Public behavior name, capability, description, caller schema, preset SDK arguments, cycle defaults and limits. An alias can share a binding and supply its own settings. Preserve validation of caller and resolved SDK arguments. |
| Starts | Supported and profile-enabled subsets of `explicit`, `launch`, `event`, `schedule`; include arguments, event payload forwarding, and schedule interval. Track caller intent separately. A volunteered voice call follows the explicit request path with different permission to interrupt. |
| Resources and interactions | Logical requirements and resolved physical read/write claims. Declare borrow, lend, replace, yield, same-behavior restart or reuse, and which origins allow each. Resolve peer lists against installed bindings. A loan temporarily transfers control of a resource while the lender stays active. Replacement ends the displaced run. Keep shared reads across bindings, one operation slot per binding, and conflict reporting with owner IDs. |
| Preconditions and preparation | Ordered, named start checks or pure input transformations. Each specifies an evaluator, inputs, parameters with units, evaluation point, outputs, and failure reason. An evaluator receives the invocation arguments and a consistent observation and can return evidence and verified SDK inputs. Aim-coordinate preparation can transform inputs without inventing a pass/fail sensor requirement. |
| Execution | Describe the actual binding as immediate, finite playback/worker, or ongoing. Include optional cycles, named phases, composite completion criteria, result shape and normal completion if applicable. An ongoing voice worker can exit normally; a normally persistent scheduler has no timed completion. Duration alone cannot describe these differences. |
| Run conditions | Optional ordered rules evaluated on a specified signal such as a poll, observation, or change of resource ownership. Each identifies a predicate, its parameters, and an effect such as hold, resume, continue or finish with a reason. Track which effect is active so repeated polls do not repeatedly stop or restart a device. An empty list is valid for a simple gesture. |
| Events | Describe emitted and handled observations, payload, timing/freshness, and delivery policy. An observation can trigger another run or be handled by an already active run. Include scheduler timing or detector dwell policy at its owning rule. |
| Outcomes | A stable machine-readable reason, terminal status, origin stage, applicable routes, optional result schema, and evidence. Compose common outcomes from runtime primitives and add domain-specific outcomes at the owning binding or behavior. Every terminal path, including cleanup failure, must resolve to a declared outcome. |
| Inspection | Provide a human label, explanation, units, applicable parameters and implementation-source references for each rule, stage, effect, and outcome. Bind references to the actual implementation or defining constant during resolution. Rich operation details such as motion phases can be contributed by the SDK composition or adapter that defines them. |

Use ordinary typed Python declarations and evaluator callables internally. Publish only JSON-safe descriptors, stable rule IDs and source references to consumers. A lifecycle rule owns its parameters once. For example, changing the detector freshness limit must change the evaluated value, exported contract, and displayed limit together. Keep perception algorithms and actuator instructions in their existing implementations.

### Ordering and validation

1. Resolve the start mode, origin and arguments. Build an ordered route from shared lifecycle steps. For a configured event, preserve the existing tracked failure for an invalid forwarded payload. An invalid explicit request can be rejected before there is a run.
2. Evaluate any pure preparation and checks needed **before reuse or displacement**. Pass verified outputs to the rest of this invocation. Same-target reuse returns the existing run ID. A failed target selection leaves all current owners alone.
3. Plan admission and apply the existing resource board rules under the runtime lock. Preserve all-claims admission, protected foreground owners, yield, loan chains, and rollback on handoff failure. Express check placement in the resolved route. For example, a scheduled request allowed to replace an owner must pass its applicable check first. With interruption disabled, an occupied resource can reject the request first. Keep this distinction covered by the profile tests. [Admission and matching](../runtime/controller.py) · [Resource board](../runtime/resources.py) · [Schedule and replacement tests](../tests/test_runtime_profile.py)
4. Run checks requiring an acquired device before using it. Pass the same verified frame or target to execution. Observe progress, run conditions, phases and operation results. Evaluate terminal conditions before nonterminal effects on the same sample. Serialize terminal decisions with cancel, handoff and cleanup so each run archives once.
5. Release claims and restore eligible lenders before reporting the terminal snapshot. A cleanup or resource-return failure can override an otherwise successful completion or cancellation. Preserve the initiating reason and secondary errors in evidence.

At profile resolution, validate check, effect, outcome, and source references; required inputs and outputs; supported starts; resource compatibility; and reachable terminal mappings. Reuse existing hardware-based filtering for unavailable behaviors. Surface malformed declarations in the configured profile. A custom statechart or binding that introduces a public transition must expose it through the same description.

### Example contract for Follow object

This is a worked projection of the proposed rule data. Names below are proposed stable IDs. Use the existing constants and selectors in the implementation.

| When | Rule and observable result |
|---|---|
| Before reuse or motion admission | Evaluate `select_visible_track` on one detection scene. Scene age must be ≤ `FRESH_S` (currently 0.5 s). Resolve the object, optional side or known ID to one visible track. Return the track ID and aim point. Report distinct reasons for stale detections, no match and ambiguity. A fresh raw camera frame alone is insufficient. |
| Same target already active | If this origin can interrupt and the current borrowers can be displaced, continue the existing ID and report reuse. Otherwise apply normal admission. A different valid target may supersede the old run after admission succeeds. |
| Poll while tracking | Evaluate one observation and clock sample. If the ID is absent or the last sighting is older than `LOST_S` (1 s), end with `FAILED / target_lost`. This also applies while motion is lent. An ambiguous association may retire the old ID immediately. |
| Track still retained | If visible in the current scene and sighting age ≤ 0.5 s, steer when the run controls motion. With a retained but occluded or stale sighting, hold and keep the run active. At exactly 1 s a retained stale track holds; beyond 1 s it ends. Preserve the steering deadband in the adapter. |
| Motion lent or returned | Stop issuing motion while lent. Continue monitoring the target. Resume eligible steering after return if the run is alive. If the target is lost during the loan, preserve the borrower's ownership. |

These rules reuse the current selector and follower. Factor out the observation and reason returned by them so the runtime can act on a typed result without rechecking a changing scene or parsing exception text. [Selection and thresholds](../perception/object_tracks.py) · [Steering and loans](../adapters/object_follow.py) · [Follow regression tests](../tests/test_object_follow.py)

For example, the resolved description of one running rule could look like this. The resolver obtains the numeric limit from the same parameter passed to the evaluator. The stage and outcome IDs also appear in the run trace.

```json
{
  "id": "selected_track_lost",
  "stage": "running",
  "on": "poll",
  "evaluate": "selected_track_absent_or_expired",
  "inputs": ["selected_track_id", "detection_scene", "now"],
  "parameters": {"max_unseen_s": 1.0},
  "description": "The selected track is absent or its last sighting exceeds the limit.",
  "effect": {"kind": "finish", "outcome": "target_lost"},
  "sources": ["adapters/object_follow.py#ObjectFollower.active", "perception/object_tracks.py#LOST_S"]
}
```

The binding supplies the evaluator for that ID. Its result carries the matched rule and evidence (for example, the age of the last sighting). A common runtime handler applies the declared effect; the outcome definition supplies `FAILED`. The exporter serializes the same rule and outcome, so a generic diagram node can display either the possible transition offline or its recorded evidence in an activity view.

## Receipts, reasons, and HTTP

Keep a run ID and distinguish active progress from a terminal outcome. Preserve `RUNNING` and any existing nonterminal states exposed to callers. The two terminal statuses are **SUCCESS** and **FAILED**. Define `reason` as a stable top-level field on terminal receipts, shared by POST, GET, activity, simulator and voice tools. Keep result payloads, error detail, blocker IDs, parent/call IDs and user-readable messages where applicable. Example terminal fragment: `{"status":"FAILED","reason":"target_lost","run_id":"…"}`.

| Event | Proposed public result |
|---|---|
| Gesture completes, lookup returns a target, or voice worker exits normally | `SUCCESS / completed`, with typed result when applicable. |
| A request cannot acquire resources or a binding is already occupied | Tracked `FAILED / resource_busy` or `FAILED / already_running`. Include blockers when known. |
| A check fails or a lookup finds no usable target | Tracked `FAILED` with the declared reason, such as `stale_frame`, `stale_detections`, `target_unavailable` or `ambiguous_target`. Keep the stage and evidence so a start rejection is distinguishable from an execution result. |
| Cancel by ID or global stop ends an active run | Affected run gets `FAILED / cancelled`; record the initiator. A successfully executed stop command has its own receipt. |
| Admitted successor replaces an owner, or takes its yielding claim | Outgoing run gets `FAILED / superseded` or `FAILED / yielded` and identifies its successor. Reserve `interrupted` for a distinct implemented terminal interruption. A temporary loan or hold is a nonterminal activity event. |
| Device execution, worker or ownership restoration fails | Tracked `FAILED / execution_failed` or `FAILED / resource_return_failed`; preserve causal information. Repeated reads of the run return the same ending. |

**HTTP policy.** Return HTTP 200 for a valid tracked receipt, including immediate failure, asynchronous failure on subsequent GET, or reuse. A malformed request, unsupported media type, unknown endpoint/run ID or server failure that prevents producing a receipt keeps its existing transport-level error handling. Today the start endpoint returns 409 for several tracked failures and 500 for some others. Update it together with clients that currently treat HTTP success as behavior success. A client must inspect `status` and `reason`. Preserve existing structured `error.code` and `result` details where compatible during migration; emit a single canonical terminal status. When reading an older snapshot, normalize legacy `CANCELED` or `SUCCESS` with `result.reason == "target_lost"` at the consumer boundary if such snapshots can reach that consumer. [API](../api/server.py) · [Run snapshots](../runtime/run.py) · [Activity](../runtime/activity.py) · [Simulator requests](../sim/viewer/behaviors.js)

## Migration inventory for the full lamp profile

Apply the shared terminal reasons, admission rules, event tracing and source inspection to every row. Preserve the profile's argument schemas, configured starts, peer lists and optional hardware. This table specifies the additional facts that each group must contribute.

| Behaviors | Migration and parity requirements |
|---|---|
| `nod`, `acknowledge`, `curious`, `excited`, `spin`, `shy` | Use the SDK composition for tracks, completion and phases. Preserve `acknowledge` as three nod cycles, spin's neutral/sweep phases, and both motion and light for shy. Resolve loan eligibility from the catalog. |
| `stand`, `droop`, `neutral`, `move_joints` | Describe finite motion, exclusive joint access, restart/replacement policy and completion on arrival. A pose already reached can complete immediately. |
| `blink`, `pulse`, `set_light` | Preserve repeated adjustable light effects, cycle bounds and restoration of brightness. Declare immediate execution for the stock set-light binding. Only configured peers may be displaced. |
| `dance_gangnam`, `dance_stayin_alive`, `dance_uptown_funk` | Resolve visual tracks from the composition. Let the soundtrack decorator contribute optional speaker claim, source and all-tracks-complete rule. Exercise profiles both with and without the player. Preserve transfer of eligible loans when switching dances. |
| `aim_light_at` | Declare a pure target transformation before motion handoff. Include absolute, image-relative and pose-relative inputs and finite motion completion. Keep coordinate math with the adapter. |
| `greet_person` | Declare one fresh frontal face as a pre-admission check returning the checked point. Preserve motion/light claims, event and explicit routes, and origin-specific loan permissions. |
| `capture_frame`, `locate_face` | Declare the post-claim frame check with the shared 200 ms limit. Consume the very frame checked. Capture returns an image; face lookup produces a point or a domain failure for zero/multiple faces. Both stock operations complete within the request. |
| `detect_person`, `detect_objects` | Describe ongoing, shareable camera readers. Person detection publishes debounced face alerts; object detection maintains a timestamped scene. Export the owning sampling/dwell rules and worker failure behavior. |
| `locate_object` | Use the shared object selector after camera admission for this immediate lookup. Export freshness, visibility, disambiguation and result fields (ID, coordinates and aspect). Preserve execution-stage failure here and pre-admission failure for follow. |
| `follow_object` | Implement the worked example above, including reuse, rejection without displacement, nonterminal hold, and terminal loss while lent. |
| `preview_camera` | Describe the ongoing camera claim, startup frame read and shared viewer subscription. Expose delivery freshness as a per-JPEG check owned by the preview service. A skipped/stale delivery and last-viewer cancellation have different scopes. |
| `scheduler`, `idle_motion` | Scheduler owns no device and emits an event once per qualifying free-motion period. Source its delay ranges and event duration from the rule that uses them. Idle motion is a distinct finite run with the event's duration and a yieldable motion claim. |
| `record_audio`, `speak` | Describe device-driven completion and results, input/output claims, cancellation and device failures. Source speech synthesis and playback details from the speech binding. |
| `voice_session` | Describe the worker, normal exit, failure, explicit cancellation, microphone ownership, speaker loans, handled face alerts and freshness. Preserve parent/call correlation, intent on tool starts and independent lifetime of admitted child runs. |

Migration sources: [built-in catalog](../runtime/behaviors/catalog.py), [compositions](../robot_sdk/capabilities/compositions.py), [soundtracks](../runtime/bindings/soundtrack.py), [webcam aiming](../adapters/webcam_aim.py), [media bindings](../adapters/media.py), [preview](../api/camera_preview.py), [scheduler](../runtime/behaviors/scheduler.py), and [voice](../voice_harness/session.py).

## How to render the whole flow

Have the resolver expose the ordered stages and allowed transitions for each enabled route, including conditional branches, reuse, nonterminal effects, interactions and terminal reasons. The runtime uses the same ordered rules to decide its next action and records their IDs in activity. Export serializable rule parameters, result schemas, evidence descriptions, origin restrictions, effective peers, thresholds, source references and optional execution details. Export the shared lifecycle and common outcomes once where possible.

Reduce `python -m scripts.render_behavior_diagram` to resolving the selected profile, collecting its exported descriptions and source snippets, safely embedding JSON into `scripts/index.html`, and preserving the hand-edited interface. Remove `SYNCHRONOUS`, `SERVICE`, capability-specific lookups, hand-built outcome logic and the source-function map from the generator. Remove assumptions in the HTML about stage IDs, scenario names and edge endpoints too. It should iterate the exported nodes, transitions, routes and outcomes. Presentation logic may distinguish a check from a resource handoff or a terminal node. Adding a domain-specific reason, threshold, phase or behavior must require no change to the generator or HTML.

Show the start mode and origin, inputs, stage order, branch predicates and effects, applicable and inactive options, resource peers, operation details, output/status/reason and corresponding source. Provide an expandable structured view for extra declared fields. Keep the page usable offline, with the first listed behavior selected by default and valid hash links selecting their behavior. Handle profiles with no available behaviors or no enabled route. Removing a behavior must remove its option, resolved peer references and unreachable branches on regeneration. Retain HTML-safe embedding and text rendering for source snippets and caller-controlled strings.

## Implementation sequence and acceptance

1. **Characterize the baseline.** Read the current [controller](../runtime/controller.py), [run statechart](../runtime/run.py), [behavior guide](behaviors.md) and [diagram tests](../tests/test_behavior_diagram.py). Capture representative run traces and the explorer's current information before deleting the duplicate logic. Work with the current tree, including local edits. Preserve hardware behavior except for the explicitly changed terminal/HTTP semantics.
2. **Build the contract and vertical slice.** Extend the existing model, resolve/export the rules and execute them for an ordinary gesture and `follow_object`. Validate unsupported references and test both start-check placements. Make the executor and exporter consume the same objects before migrating the rest.
3. **Migrate the inventory and consumers.** Complete every row above. Update snapshots, activity, API, simulator, preview, and voice/tool responses together. Audit all consumers of `CANCELED`, `error.code`, `result.reason`, and HTTP error status. Update behavior/runtime docs with examples of synchronous success, active runs, and tracked failure.
4. **Switch the explorer.** Delete duplicated lifecycle rules from the generator and HTML once the contract exports equivalent detail. Regenerate the page and inspect actual navigation, connections, source details and outcomes in a browser.
5. **Verify through normal entry points.** Run `python -m unittest discover -s tests` with the project environment, the simulator tests (`node --test test/behaviors.test.js test/beam.test.js` from `sim/` with dependencies installed), and `python -m scripts.render_behavior_diagram`. A second regeneration from identical inputs must leave the page identical.

The refactor is complete when these checks pass:

- All 30 current built-ins resolve with the full lamp configuration. Reduced profiles show only supported behaviors and peers. A test-only behavior with an unfamiliar name, a custom check and a new reason can execute and render, including its reason, threshold and source, with zero edits to either rendering file. Removing it removes its diagram. An alias still displays its own public contract.
- For explicit, launch, event and scheduled starts, actual runtime traces follow transitions in the exported contract. Cover user-directed and volunteered calls, forwarded event arguments, immediate success, same-ID reuse, pre-admission rejection, post-claim failure, active cycles, and completion after cleanup.
- Follow tests use a controlled clock at, below and above 0.5 s and 1 s; cover no match, multiple matches, same-ID reuse, brief occlusion, reappearance, absent/retired ID and loss while lent. A rejected successor cannot disturb the incumbent. Held or borrowed motion never masquerades as a terminal failure.
- Resource tests cover simultaneous starts, shared readers, replacement, yield, conditional borrowing, handoff and rollback, return to surviving lenders, cleanup failure and repeated cancel/status reads. Every tracked run has at most one terminal transition. A failed device cleanup remains observable.
- POST/GET receipts, activity, simulator and voice agree on the status and reason. Test 200 for tracked success and failure, including preconditions and resource conflicts; test transport errors independently. Successful cancellation of someone else's work reports the affected run accurately.
- For each migration group, verify route order, thresholds, reasons, event details, phases, peer lists and source references against the resolved binding. Open the regenerated page offline, test the first selection and `#follow_object`, and exercise a hold/loan/return path and a failed outcome. Keep the existing interactive HTML as the only diagram artifact.
