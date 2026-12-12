"""Built-in behavior contracts. Body roles are mapped to physical resources by each robot."""

from contracts.preconditions import CAPTURE_MAX_FRAME_AGE_MS
from contracts.resource_names import AUDIO_INPUT, AUDIO_OUTPUT, BODY_LIGHT, BODY_MOTION, CAMERA_RGB
from .definition import Behavior
from ..resources import Access


MOTION = {BODY_MOTION: Access.WRITE}
LIGHT = {BODY_LIGHT: Access.WRITE}
MOTION_AND_LIGHT = {**MOTION, **LIGHT}
CAMERA = {CAMERA_RGB: Access.READ}

DANCES = ("dance_gangnam", "dance_stayin_alive", "dance_uptown_funk")
GESTURES = ("acknowledge", "nod", "curious", "excited", "shy", "spin", "greet_person")
POINTING = ("aim_light_at", "follow_object")
POSES = ("move_joints", "neutral", "stand", "droop")
FOLLOW_LOAN = {BODY_MOTION: ("follow_object",)}
# A new pointing or posture command ends the old target, including a temporarily suspended follow.
DIRECT_MOTION = {BODY_MOTION: POINTING + POSES + DANCES + GESTURES}

BUILTIN_BEHAVIORS = {
    "aim_light_at": Behavior("aim_light_at", requires=MOTION, replace=DIRECT_MOTION, cancel_existing=True),
    "acknowledge": Behavior("nod", cycles=3, requires=MOTION, borrow=FOLLOW_LOAN),
    "blink": Behavior("blink", cycles=3, adjustable_cycles=True, requires=LIGHT),
    "capture_frame": Behavior("capture_frame", requires=CAMERA,
                              preconditions={"max_frame_age_ms": CAPTURE_MAX_FRAME_AGE_MS}),
    "curious": Behavior("curious", requires=MOTION, borrow=FOLLOW_LOAN),
    **{name: Behavior(name, requires=MOTION_AND_LIGHT, cancel_existing=True,
                      borrow={**FOLLOW_LOAN, AUDIO_OUTPUT: ("voice_session",)},
                      replace={BODY_MOTION: DANCES + ("greet_person",)})
       for name in DANCES},
    "detect_objects": Behavior("detect_objects", requires=CAMERA, continuous=True),
    "detect_person": Behavior("detect_person", requires=CAMERA, continuous=True, emits=("face_alert",)),
    "droop": Behavior("droop", requires=MOTION, replace=DIRECT_MOTION, cancel_existing=True),
    "excited": Behavior("excited", requires=MOTION, borrow=FOLLOW_LOAN),
    "follow_object": Behavior("follow_object", requires={**CAMERA, **MOTION}, continuous=True, lends=(BODY_MOTION,),
                              replace=DIRECT_MOTION, cancel_existing=True),
    "greet_person": Behavior("greet_person", requires=MOTION_AND_LIGHT, borrow=FOLLOW_LOAN,
                             preconditions={"max_face_age_s": 1.0}),
    "idle_motion": Behavior("idle_motion", requires=MOTION, yields=(BODY_MOTION,)),
    "locate_object": Behavior("locate_object", requires=CAMERA),
    "locate_face": Behavior("locate_face", requires=CAMERA,
                            preconditions={"max_frame_age_ms": CAPTURE_MAX_FRAME_AGE_MS}),
    "preview_camera": Behavior("preview_camera", requires=CAMERA, continuous=True),
    "move_joints": Behavior("move_joints", requires=MOTION, replace=DIRECT_MOTION, cancel_existing=True),
    "neutral": Behavior("neutral", requires=MOTION, replace=DIRECT_MOTION, cancel_existing=True),
    "nod": Behavior("nod", requires=MOTION, borrow=FOLLOW_LOAN),
    "pulse": Behavior("pulse", cycles=3, adjustable_cycles=True, requires=LIGHT),
    "record_audio": Behavior("record_audio", requires={AUDIO_INPUT: Access.WRITE}),
    "scheduler": Behavior("scheduler", requires={}, continuous=True, emits=("idle_motion_due",)),
    "set_light": Behavior("set_light", requires=LIGHT, replace={BODY_LIGHT: ("blink", "pulse")}),
    "shy": Behavior("shy", requires=MOTION_AND_LIGHT, borrow=FOLLOW_LOAN),
    "speak": Behavior("speak", requires={AUDIO_OUTPUT: Access.WRITE}),
    "spin": Behavior("spin", requires=MOTION, borrow=FOLLOW_LOAN),
    "stand": Behavior("stand", requires=MOTION, replace=DIRECT_MOTION, cancel_existing=True),
    "voice_session": Behavior("voice_session", requires={AUDIO_INPUT: Access.WRITE, AUDIO_OUTPUT: Access.WRITE},
                              continuous=True, lends=(AUDIO_OUTPUT,), handles=("face_alert",)),
}
