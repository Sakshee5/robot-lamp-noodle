"""Refresh the behavior data embedded in the interactive lamp explorer."""

import argparse
import ast
import inspect
import json
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import dedent

from adapters.object_follow import ObjectFollower, object_bindings
from api.camera_preview import CameraPreview
from contracts.resource_names import AUDIO_OUTPUT
from hardware_sdk.audio import Playback, Recording
from hardware_sdk.camera import Camera
from hardware_sdk.media import MediaDevices
from hardware_sdk.speech import synthesize
from perception import object_tracks
from perception.face_detection import Encounter, FaceClassifier, FaceDetector
from perception.object_detection import DEFAULT_MODEL, ObjectDetector
from perception.object_tracks import FRESH_S, LOST_S, Scene
from robot_profiles.lamp import lamp_profile
from robot_sdk.capabilities.compositions import GESTURES, LIGHT_EFFECTS
from robot_sdk.lamp import Lamp
from runtime.behaviors.catalog import DANCES
from runtime.behaviors.definition import Behavior
from runtime.behaviors.scheduler import IdleMotionRule
from runtime.controller import Runtime
from runtime.resources import ResourceBoard
from runtime.run import Run
from runtime.triggers import policy_for
from voice_harness.session import FACE_ALERT_MAX_AGE_S


ROOT = Path(__file__).resolve().parents[1]
EXPLORER = Path(__file__).with_name("index.html")
# These stock lamp bindings finish within the serialized call. Others can remain active.
SYNCHRONOUS = {"capture_frame", "locate_face", "locate_object", "set_light"}
SERVICE = {"detect_objects", "detect_person", "preview_camera", "scheduler"}


class Sources:
    """Embed source snippets once, including when the explorer opens directly from disk."""

    def __init__(self):
        self.items = {}

    def refs(self, *functions):
        refs = []
        for fn in functions:
            if isinstance(fn, partial):
                fn = fn.func
            fn = inspect.unwrap(fn)
            path = Path(inspect.getsourcefile(fn)).resolve().relative_to(ROOT).as_posix()
            lines, number = inspect.getsourcelines(fn)
            ref = f"{path}:{number}"
            self.items[ref] = {"symbol": fn.__qualname__.replace(".<locals>.", "."),
                               "code": dedent("".join(lines)).rstrip(), "file": path, "line": number}
            if ref not in refs:
                refs.append(ref)
        return refs

    def constant(self, module, name):
        path = Path(inspect.getsourcefile(module)).resolve()
        source = path.read_text(encoding="utf-8")
        assignment = next(node for node in ast.parse(source).body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == name for target in node.targets))
        file = path.relative_to(ROOT).as_posix()
        ref = f"{file}:{assignment.lineno}"
        self.items[ref] = {"symbol": name, "code": ast.get_source_segment(source, assignment),
                           "file": file, "line": assignment.lineno}
        return ref


def argument_summary(schema):
    alternatives = []
    for variant in schema.get("anyOf", [schema]):
        props = {**schema.get("properties", {}), **variant.get("properties", {})}
        required = list(dict.fromkeys([*schema.get("required", []), *variant.get("required", [])]))
        optional = []
        for key, prop in props.items():
            if key not in required:
                choices = prop.get("enum", ())
                optional.append(f"{key} ({' or '.join(choices)})" if 0 < len(choices) <= 4 else key)
        if variant.get("minProperties") and not required:
            alternatives.append(f"At least {variant['minProperties']} of " + ", ".join(props))
        elif required:
            alternatives.append(" + ".join(required) + (" with optional " + ", ".join(optional) if optional else ""))
        else:
            alternatives.append("Optional " + ", ".join(optional) if optional else "No caller arguments")
    return " OR ".join(alternatives)


def start_detail(mode, config):
    if mode == "explicit":
        return "A caller invokes run_behavior with the behavior name and its arguments."
    if mode == "launch":
        return "At launch the runtime submits " + json.dumps(config) + " once, if this behavior is idle."
    if mode == "event":
        rules = [f"{event} forwards the observation payload" if values is None else
                 f"{event} supplies {json.dumps(values)}" for event, values in config.items()]
        return ". ".join(rules) + ". An active run of this behavior suppresses an event start."
    return f"Every {config['every_s']:g} s, submit {json.dumps(config['arguments'])} if this behavior is idle."


def interactions_for(name, entries, immediate):
    if immediate:
        return {}
    owner = entries[name]
    cards = {}
    for action in ("borrow", "replace"):
        by_resource = {}
        for peer, entry in sorted(entries.items()):
            if not set(entry["enabled_starts"]).intersection(entry["interrupt_on"]):
                continue
            for resource, owners in entry[action].items():
                if name in owners:
                    by_resource.setdefault(resource, []).append(peer)
        for resource, peers in by_resource.items():
            is_loan = action == "borrow"
            cards[f"{action}_{resource.replace('.', '_')}"] = {
                "kind": "loan" if is_loan else "replace", "peers": peers,
                "title": ("Lend " if is_loan else "Replaced on ") + resource,
                "detail": ("The lender stays active while the borrower uses this resource. It regains control on return if still active."
                           if is_loan else "An admitted request for one of these behaviors cancels the entire current run."),
            }
    if owner["cancel_existing"] and set(owner["enabled_starts"]).intersection(owner["interrupt_on"]):
        cards["restart"] = {"kind": "replace", "peers": [name],
                            "title": "Follow a different target" if owner["capability"] == "follow_object" else "Restart",
                            "detail": "An admitted replacement cancels the previous run and starts a new run ID."}
    for resource in owner["yields"]:
        peers = sorted(peer for peer, entry in entries.items()
                       if resource in entry["claims"] and resource not in entry["yields"])
        if peers:
            cards["yield"] = {"kind": "yield", "peers": peers, "title": "Yield " + resource,
                              "detail": "On any start route, an incoming request that passes admission cancels this owner and takes the resource."}
    return cards


def running_notes(cap, entry, binding):
    notes = []
    code = [binding.start, binding.active, Run.refresh]
    if cap in GESTURES or cap in LIGHT_EFFECTS:
        composition = (GESTURES | LIGHT_EFFECTS)[cap]
        code.extend(composition.tracks.values())
        if composition.motion_phases:
            notes.append("Motion phases · " + ", ".join(name for _, name in composition.motion_phases) + ".")
    operation = {
        "follow_object": [ObjectFollower.active, ObjectFollower.steer], "locate_object": [Scene.select],
        "locate_face": [FaceClassifier.face_target], "capture_frame": [Camera.capture],
        "greet_person": [Lamp._greet_person, FaceDetector.latest_target], "aim_light_at": [Lamp._aim_light_at],
        "move_joints": [Lamp._move_joints], "set_light": [Lamp._set_light],
        "idle_motion": [Lamp.play_idle_window], "detect_objects": [ObjectDetector._sample, ObjectDetector.active],
        "detect_person": [FaceDetector._sample, Encounter.observe, FaceDetector.active],
        "preview_camera": [Camera.latest_frame, CameraPreview.subscribe, CameraPreview.jpeg],
        "scheduler": [IdleMotionRule.poll], "record_audio": [MediaDevices.record_audio, Recording.active],
        "speak": [MediaDevices.speak, synthesize, Playback.active],
    }
    code.extend(operation.get(cap, []))
    if cap in SYNCHRONOUS:
        notes.append("This binding finishes within the request and releases its claims before returning.")
    if cap == "locate_object":
        notes.append(f"During execution the object selector requires a scene at most {FRESH_S:g} s old and one resolvable visible track.")
    if cap == "locate_face":
        notes.append("The classifier must find exactly one frontal face in the checked frame.")
    if cap == "follow_object":
        notes.append(f"Aim while the selected track is visible and fresh. Hold during a brief occlusion. A missing track or a last sighting older than {LOST_S:g} s ends the run.")
    if cap == "detect_person":
        notes.append(f"A frontal encounter must last at least {Encounter.dwell_s:g} s to emit a face alert. A cached aim target requires exactly one frontal face.")
    if cap == "preview_camera":
        notes.append("The preview binding reads the latest frame on start. Camera.latest_frame raises if it has no frame or its frame is older than 3 s. The preview handler checks freshness separately for each JPEG.")
    if cap == "speak":
        notes.append("Synthesize a WAV with the host Flite libraries, then play it through the speaker. Loading a missing library fails during execution.")
    if cap in DANCES and AUDIO_OUTPUT in binding.claims:
        notes.append("The soundtrack and visual tracks must both finish.")
    if entry["emits"]:
        notes.append("Emits " + ", ".join(entry["emits"]) + ".")
    if entry["handles"]:
        notes.append("Handles " + ", ".join(entry["handles"]) + " during the run.")
    if cap == "scheduler":
        notes.append("idle_motion_due fires once per uninterrupted free-motion period. The first delay is 60 s, or 30–60 s after idle motion. The payload requests 5–10 s of movement.")
    if cap == "voice_session":
        notes.append(f"The session can lend the speaker while it keeps listening. Once connected, a pending face alert is handled only if its age is ≤ {FACE_ALERT_MAX_AGE_S:g} s. A normal worker exit completes the run.")
    return notes, code


def behavior_journey(name, profile, entries, sources):
    entry = entries[name]
    behavior = profile.behaviors[name]
    cap = behavior.capability
    binding = profile.bindings[cap]
    follow = cap == "follow_object"
    immediate = cap in SYNCHRONOUS
    starts = entry["enabled_starts"]
    stages, outcomes, routes = {}, {}, {}

    def stage(key, title, summary, detail, *code):
        stages[key] = dict(title=title, summary=summary, detail=detail, sources=sources.refs(*code))

    def outcome(key, title, origin, status, detail, group="Request results", modes=None):
        outcomes[key] = dict(title=title, stage=origin, status=status, detail=detail, group=group,
                             modes=list(starts) if modes is None else modes)

    stage("arguments", "Caller arguments", argument_summary(entry["parameters"]),
          "The resolver validates the selected behavior's schema and the arguments passed to its binding." +
          (f" Preset binding arguments · {json.dumps(behavior.arguments)}." if behavior.arguments is not None else ""),
          Behavior.resolve, Behavior.parameters)
    if binding.prepare:
        if follow:
            stage("prepare", "Binding check · target selection",
                  f"Detection scene ≤ {FRESH_S:g} s old and one resolvable visible track.",
                  f"ObjectFollower.prepare calls Scene.select before reuse or resource admission. Scene age is measured from its timestamp on the monotonic clock. A scene exactly {FRESH_S:g} s old passes the age check.",
                  binding.prepare, Scene.select, Runtime._start)
        else:
            stage("prepare", "Binding preparation", "Resolve the requested aim.",
                  "With a previous selection, a direction becomes an image nudge. Otherwise the binding uses a pose-relative nudge.", binding.prepare)
    if entry["preconditions"]:
        limits = entry["preconditions"]
        checks = []
        for key, limit in limits.items():
            text = {"max_frame_age_ms": f"Latest frame ≤ {limit:g} ms old.",
                    "max_face_age_s": f"One frontal face seen within {limit:g} s."}.get(key, f"{key} = {limit}")
            checks.append(text)
        stage("checks", "Declared precondition", " ".join(checks),
              "The catalog declares " + json.dumps(limits) + ". The binding check supplies verified inputs on success.",
              Run.check_preconditions, *(binding.checks[key] for key in limits))
    claim_text = ", ".join(f"{resource} ({access.value})" for resource, access in binding.claims.items())
    stage("claims", "Resource check", claim_text or "Binding must be idle.",
          "All claims are checked before owners give up resources. Readers can share across bindings. Each reader binding has one operation slot."
          if claim_text else "A second active run of this unclaimed binding is rejected.",
          Run.admit, Run.acquire, ResourceBoard.acquire)
    running, code = running_notes(cap, entry, binding)
    if behavior.adjustable_cycles or behavior.cycles != 1:
        running.append(f"Default {behavior.cycles} cycles." + (" The caller can set cycles from 1 to 1000." if behavior.adjustable_cycles else ""))
    stage("running", "Running", entry["description"], " ".join(running) or
          "The binding starts its operation. The runtime polls it until the operation ends or a request cancels the run.", *code)
    if cap == "locate_object":
        stage("lookup", "Binding check · during lookup", f"Detection scene ≤ {FRESH_S:g} s old and one resolvable visible track.",
              "The binding selects the track while executing the one-shot lookup, after acquiring the camera. Its result contains the track ID, normalized image coordinates and aspect ratio.",
              Scene.select, object_bindings, Run.refresh)
    elif cap == "locate_face":
        stage("lookup", "Binding check · during lookup", "Exactly one frontal face in the checked frame.",
              "The classifier returns a target or a BehaviorFailure as the result of the operation.", FaceClassifier.face_target, Run.refresh)
    if follow or cap == "locate_object":
        stages["prepare" if follow else "lookup"]["sources"].append(sources.constant(object_tracks, "FRESH_S"))
    if follow:
        stages["running"]["sources"].append(sources.constant(object_tracks, "LOST_S"))

    cards = interactions_for(name, entries, immediate)
    interaction_modes = [mode for mode in starts if mode in behavior.interrupt_on]
    start_code = {"explicit": Runtime._execute, "event": Runtime._dispatch_observations,
                  "launch": Runtime.launch, "schedule": Runtime._run_schedules}
    for mode, config in starts.items():
        order = ["arguments"]
        if binding.prepare:
            order.append("prepare")
        early = binding.check_before_admission or (mode in interaction_modes and (behavior.replace or behavior.cancel_existing))
        checks = ["checks"] if behavior.preconditions else []
        order.extend([*checks, "claims"] if early else ["claims", *checks])
        order.append("running")
        if "lookup" in stages:
            order.append("lookup")
        detail = start_detail(mode, config)
        if follow and mode == "explicit":
            detail += " The API, dashboard and voice tool use this route. A volunteered voice call can use free or yielding motion. Reuse and replacement require a user-directed request."
        admission = []
        if mode in interaction_modes:
            for rule in ("borrow", "replace"):
                for resource, peers in entry[rule].items():
                    admission.append(f"May {rule} on {resource} · " + ", ".join(peers) + ".")
            if behavior.cancel_existing:
                admission.append("Can replace an active run of this behavior.")
        yielding = [peer for peer, other in entries.items()
                    if (set(other["yields"]) & binding.claims.keys()) - set(behavior.yields)]
        if yielding:
            admission.append("Can take a yielding claim from " + ", ".join(yielding) + ".")
        routes[mode] = {"order": order, "detail": detail, "admission": admission, "sources": sources.refs(policy_for, start_code[mode])}

    if "explicit" in starts:
        outcome("invalid", "Invalid arguments", "arguments", "Request rejected",
                "Invalid explicit arguments raise a validation error before a run is created.", modes=["explicit"])
    if "event" in starts and any(values is None for values in starts["event"].values()):
        outcome("invalid_event", "Invalid event arguments", "arguments", "INVALID_EVENT_ARGUMENTS",
                "A forwarded payload that fails the behavior schema produces a failed event run.", modes=["event"])
    if follow:
        outcome("rejected", "Target unavailable", "prepare", "BEHAVIOR_FAILED",
                "A stale scene or unresolved target fails preparation before any resource changes hands.")
        if binding.matches_active and behavior.cancel_existing and interaction_modes:
            outcome("reuse", "Same track · keep existing run", "prepare", "RUNNING · reused",
                    "The same active track reuses its run ID if all borrowers can be replaced. Those borrowers are retired.",
                    modes=interaction_modes)
    if behavior.preconditions:
        outcome("unmet", "Declared precondition failed", "checks", "PRECONDITION_FAILED",
                "The binding returns a failed check. The run ends before the operation plays.")
    if binding.prepare:
        outcome("prepare_error", "Preparation raised an exception", "prepare", "EXECUTION_FAILED",
                "An unexpected exception during preparation or reuse is recorded before admission.")
    handoff_modes = [mode for mode, route in routes.items() if route["admission"]]
    if handoff_modes:
        outcome("handoff_error", "Resource handoff failed", "claims", "EXECUTION_FAILED",
                "An exception during admission, such as a driver's failure to yield or pause, fails the incoming request.", modes=handoff_modes)
    camera_snapshot = immediate and all(access.value == "read" for access in binding.claims.values())
    competing_writer = any(any(resource in binding.claims and access.value == "write"
                               for resource, access in other["claims"].items()) for other in entries.values())
    if not camera_snapshot or competing_writer:
        outcome("busy", "Admission conflict · runtime guard", "claims", "RESOURCE_BUSY" if claim_text else "ALREADY_RUNNING",
                "Runtime guard if an incompatible owner survives admission planning." if claim_text else "This binding already has an active run.")
    if follow:
        outcome("lost", "Target lost", "running", "SUCCESS · target_lost",
                f"The track disappeared or its last sighting was more than {LOST_S:g} s ago.", "Run endings")
    elif cap not in SERVICE:
        complete = "The worker exits normally." if cap == "voice_session" else "The final operation finishes and the runtime releases its claims."
        outcome("complete", "Work complete", "lookup" if "lookup" in stages else "running", "SUCCESS", complete, "Run endings")
    if not immediate:
        outcome("cancel", "Canceled or stopped", "running", "CANCELED", "Cancel this run by ID or stop all active runs.", "Run endings")
    if any(card["kind"] in ("replace", "yield") for card in cards.values()):
        outcome("replace", "Superseded or yielded", "running", "CANCELED",
                "The admitted successor cancels this run before taking the resource.", "Run endings")
    if cap in ("locate_object", "locate_face"):
        outcome("no_target", "Target unavailable", "lookup", "BEHAVIOR_FAILED",
                "Target selection returns a BehaviorFailure as the operation result, after camera admission.", "Run endings")
    outcome("failure", "Operation error", "running", "EXECUTION_FAILED",
            "An exception while starting or polling the operation fails the run.", "Run endings")
    return_modes = list(starts) if any(card["kind"] == "loan" for card in cards.values()) else interaction_modes if entry["borrow"] else []
    if return_modes:
        outcome("return_error", "Loan return failed", "running", "RESOURCE_RETURN_FAILED",
                "Failure to restore a loan can fail the borrower and the surviving lender during cleanup.", "Run endings", modes=return_modes)
    inactive = []
    if immediate:
        inactive.append("Cancel after start")
    if cap in SERVICE or follow:
        inactive.append("Timed completion")
    return {"name": name, "capability": cap, "entry": entry, "routes": routes, "stages": stages, "outcomes": outcomes,
            "interactions": cards, "inactive": inactive, "sources": sources.refs(Runtime._start, Run.refresh, ResourceBoard.release),
            "default": "lost" if follow else "complete" if "complete" in outcomes else "cancel"}


def build_atlas(profile):
    sources = Sources()
    entries = profile.action_catalog()["run_behavior"]["behaviors"]
    diagrams = {name: behavior_journey(name, profile, entries, sources) for name in sorted(entries)}
    return {"behaviors": diagrams, "sources": sources.items}


def refresh_explorer(page, atlas):
    html = page.read_text(encoding="utf-8")
    atlas_tag = '<script type="application/json" id="atlas">'
    start = html.index(atlas_tag) + len(atlas_tag)
    end = html.index("</script>", start)
    data = json.dumps(atlas, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    if html[start:end] == data:
        return
    updated = html[:start] + data + html[end:]
    with NamedTemporaryFile(dir=page.parent, delete=False) as temp:
        replacement = Path(temp.name)
    try:
        replacement.write_text(updated, encoding="utf-8")
        replacement.replace(page)
    finally:
        replacement.unlink(missing_ok=True)


def main():
    profile = lamp_profile(object_model=DEFAULT_MODEL)
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true")
    group.add_argument("name", nargs="?", choices=sorted(profile.behaviors))
    parser.parse_args()
    refresh_explorer(EXPLORER, build_atlas(profile))


if __name__ == "__main__":
    main()
