"""Synchronize a visual behavior with an optional speaker operation."""

from dataclasses import replace

from ..resources import Access


def with_soundtrack(visual, player, clip, clock):
    operation = None

    def start(arguments, start_at):
        nonlocal operation
        operation = player.launch(path=str(clip))
        # A driver can report the audio already submitted during speaker startup.
        cue = clock() - getattr(operation, "playback_elapsed_s", 0.0)
        visual_duration = visual.start(arguments, cue)
        if operation.duration_s is None:
            return None
        return cue - start_at + max(visual_duration, operation.duration_s)

    def active(state):
        nonlocal operation
        # Poll audio even during the bounce so a device failure stops every track.
        if operation is not None and not operation.active():
            operation = None
        return operation is not None or visual.active(state)

    def cancel():
        nonlocal operation
        try:
            if operation is not None:
                operation.cancel()
        finally:
            operation = None
            visual.cancel()

    return replace(visual, claims={**visual.claims, player.resource: Access.WRITE},
                   borrow=frozenset({player.resource}), start=start, active=active, cancel=cancel)
