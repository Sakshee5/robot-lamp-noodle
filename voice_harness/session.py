"""A voice run keeps its microphone while a dance borrows its speaker."""

from queue import Full
from time import monotonic

from statemachine import State, StateChart

from contracts.action_schema import fields
from contracts.resource_names import AUDIO_INPUT, AUDIO_OUTPUT
from runtime.bindings import Binding
from runtime.resources import Access
from .live import LiveWorker
from .tools import LampTools


FACE_ALERT_MAX_AGE_S = 2.0


class Conversation(StateChart):
    catch_errors_as_events = False
    idle = State(initial=True)
    duplex = State()
    listening = State()
    ended = State(final=True)

    start = idle.to(duplex)
    face_alert = duplex.to.itself(internal=True) | listening.to.itself(internal=True)
    lend_speaker = duplex.to(listening)
    return_speaker = listening.to(duplex)
    finish = duplex.to(ended) | listening.to(ended)

    def __init__(self, audio, parameters):
        self.audio = audio
        self.tools = LampTools(parameters)
        self.worker = LiveWorker(audio, self.tools)
        self.started_at = monotonic()
        self.pending_face_alert = None
        super().__init__()

    def on_start(self):
        self.audio.open()
        self.worker.start()

    def on_lend_speaker(self):
        self.audio.set_playback(False)

    def on_return_speaker(self):
        self.audio.set_playback(True)

    def on_face_alert(self, lamp_state):
        try:
            self.tools.append_commentary({
                "event": "face_alert", "observation": "A person has been facing the camera for about half a second.",
                "speaker_available": self.duplex.is_active, "motion": lamp_state.get("motion"),
                "light_effect": lamp_state.get("light_effect"),
            })
        except Full:
            pass  # Tool receipts already waiting for transport take priority.

    def close(self):
        # Also clean up after a partially completed entry transition.
        try:
            self.worker.close()
        finally:
            self.audio.close()
        if self.duplex.is_active or self.listening.is_active:
            self.finish()


def voice_binding(devices, parameters):
    session = None

    def start(arguments, start_at):
        nonlocal session
        session = Conversation(devices.voice_audio(), parameters)
        session.send("start")

    def close():
        nonlocal session
        if session is not None:
            session.close()
            session = None

    def active(state):
        session.audio.check()
        if not session.worker.active():
            close()
            return False
        if session.pending_face_alert is not None and session.worker.connected.is_set():
            observed_at = session.pending_face_alert
            session.pending_face_alert = None
            if monotonic() - observed_at <= FACE_ALERT_MAX_AGE_S:
                session.send("face_alert", lamp_state=state)
        return True

    def notice_face(observed_at):
        if observed_at >= session.started_at:
            session.pending_face_alert = observed_at

    def switch(enabled):
        session.send("return_speaker" if enabled else "lend_speaker")

    return Binding("Start a GPT-Live voice conversation.", fields({}),
                   {AUDIO_INPUT: Access.WRITE, AUDIO_OUTPUT: Access.WRITE}, start, active, close,
                   lend={AUDIO_OUTPUT: switch}, service=lambda execute, lookup: session.tools.service(execute, lookup),
                   on_observation={"face_alert": notice_face})
