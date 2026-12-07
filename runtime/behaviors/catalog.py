"""Built-in behavior contracts. Body roles are mapped to physical resources by each robot."""

from contracts.preconditions import CAPTURE_MAX_FRAME_AGE_MS
from contracts.resource_names import AUDIO_INPUT, AUDIO_OUTPUT, BODY_LIGHT, BODY_MOTION, CAMERA_RGB
from .definition import Behavior
from .idle_motion import IdleMotion
from ..resources import Access


MOTION = {BODY_MOTION: Access.WRITE}
LIGHT = {BODY_LIGHT: Access.WRITE}
MOTION_AND_LIGHT = {**MOTION, **LIGHT}
CAMERA = {CAMERA_RGB: Access.READ}

BUILTIN_BEHAVIORS = {
    "aim_light_at": Behavior("aim_light_at", requires=MOTION),
    "acknowledge": Behavior("nod", cycles=3, requires=MOTION),
    "blink": Behavior("blink", cycles=3, adjustable_cycles=True, requires=LIGHT),
    "capture_frame": Behavior("capture_frame", requires=CAMERA,
                              preconditions={"max_frame_age_ms": CAPTURE_MAX_FRAME_AGE_MS}),
    "curious": Behavior("curious", requires=MOTION),
    "dance_gangnam": Behavior("dance_gangnam", requires=MOTION_AND_LIGHT, optional_borrow=(BODY_MOTION, AUDIO_OUTPUT)),
    "dance_stayin_alive": Behavior("dance_stayin_alive", requires=MOTION_AND_LIGHT, optional_borrow=(BODY_MOTION, AUDIO_OUTPUT)),
    "dance_uptown_funk": Behavior("dance_uptown_funk", requires=MOTION_AND_LIGHT, optional_borrow=(BODY_MOTION, AUDIO_OUTPUT)),
    "detect_objects": Behavior("detect_objects", requires=CAMERA, continuous=True),
    "detect_person": Behavior("detect_person", requires=CAMERA, continuous=True, emits=("face_alert",)),
    "dim": Behavior("dim", requires=LIGHT),
    "droop": Behavior("droop", requires=MOTION),
    "excited": Behavior("excited", requires=MOTION),
    "follow_object": Behavior("follow_object", requires={**CAMERA, **MOTION}, continuous=True, lends=(BODY_MOTION,)),
    "greet_person": Behavior("greet_person", requires=MOTION_AND_LIGHT),
    "idle_motion": Behavior("idle_motion", statechart=IdleMotion, requires=MOTION, continuous=True),
    "idle_shift": Behavior("idle_shift", requires=MOTION),
    "locate_object": Behavior("locate_object", requires=CAMERA),
    "locate_face": Behavior("locate_face", requires=CAMERA,
                            preconditions={"max_frame_age_ms": CAPTURE_MAX_FRAME_AGE_MS}),
    "preview_camera": Behavior("preview_camera", requires=CAMERA, continuous=True),
    "move_joints": Behavior("move_joints", requires=MOTION),
    "neutral": Behavior("neutral", requires=MOTION),
    "nod": Behavior("nod", requires=MOTION),
    "pulse": Behavior("pulse", cycles=3, adjustable_cycles=True, requires=LIGHT),
    "record_audio": Behavior("record_audio", requires={AUDIO_INPUT: Access.WRITE}),
    "set_light": Behavior("set_light", requires=LIGHT),
    "shy": Behavior("shy", requires=MOTION_AND_LIGHT),
    "speak": Behavior("speak", requires={AUDIO_OUTPUT: Access.WRITE}),
    "spin": Behavior("spin", requires=MOTION),
    "stand": Behavior("stand", requires=MOTION),
    "voice_session": Behavior("voice_session", requires={AUDIO_INPUT: Access.WRITE, AUDIO_OUTPUT: Access.WRITE},
                              continuous=True, lends=(AUDIO_OUTPUT,), handles=("face_alert",)),
}
