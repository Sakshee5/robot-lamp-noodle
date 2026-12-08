"""Idle movement yields the lamp's motion claim between bouts and to foreground runs."""

from random import randint

from runtime.run import Run


MOVEMENT_RANGE_S = (5, 10)
REST_RANGE_S = (30, 60)
FREE_MOTION_DELAY_S = 60.0


class IdleMotion(Run):
    def acquire(self, active_runs, behavior, retire):
        # Another idle run may be waiting without a claim on the board.
        peers = [run.run_id for run in active_runs if run.binding is self.binding]
        return {resource: peers for resource in self.claims if peers}

    def play(self, now):
        self.duration_s = None
        self.resume_at = now
        self.resource, = self.claims

    def refresh(self, profile, state):
        now = profile.clock()
        if self.board.owns(self.run_id, self.resource):
            if now < self.moving_until:
                return state
            self.board.rest_idle(self.run_id, self.resource)
            self.resume_at = self.moving_until + randint(*REST_RANGE_S)
        # The rest and the board's free-motion delay can overlap. A foreground release
        # restarts the delay; an idle release starts only the rest. Both must expire.
        if now >= self.resume_at and self.board.claim_idle(
            self.run_id, self.resource, FREE_MOTION_DELAY_S, self.binding.cancel
        ):
            duration = self.binding.start({"duration_s": randint(*MOVEMENT_RANGE_S)}, now)
            self.moving_until = now + duration
            return profile.state()
        return state

    def cancel_work(self):
        if self.board.owns(self.run_id, self.resource):
            self.binding.cancel()
