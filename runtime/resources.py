"""Atomic claims. The runtime serializes board access with run and device updates."""

from dataclasses import dataclass, field
from enum import Enum
from time import monotonic

from contracts.errors import exception_reason


class Access(str, Enum):
    READ = "read"
    WRITE = "write"


class HandoffRollbackError(RuntimeError):
    def __init__(self, cause, failed_returns):
        self.failed_returns = failed_returns
        details = [reason for reasons in failed_returns.values() for reason in reasons]
        super().__init__(". ".join([exception_reason(cause), *details]))


@dataclass
class HandoffPlan:
    conflicts: dict = field(default_factory=dict)
    transfers: dict = field(default_factory=dict)
    inherited: dict = field(default_factory=dict)
    idle: dict = field(default_factory=dict)


class ResourceBoard:
    def __init__(self, resources, on_handoff=None, *, clock=monotonic, on_idle=None):
        self._owners = {resource: {} for resource in resources}
        self._lenders = {}
        self._on_handoff = on_handoff
        self._clock = clock
        self._free_since = dict.fromkeys(self._owners, clock())
        self._idle_owners = {}
        self._on_idle = on_idle

    def claim_idle(self, run_id, resource, delay, pause):
        """Hold a free output until a foreground reader or writer needs it."""
        owners = self._owners[resource]
        if owners:
            return run_id in owners
        if self._clock() - self._free_since[resource] < delay:
            return False
        owners[run_id] = Access.WRITE
        self._idle_owners[resource] = (run_id, pause)
        if self._on_idle:
            self._on_idle(run_id, "idle_acquired", resource=resource)
        return True

    def owns(self, run_id, resource):
        return run_id in self._owners[resource]

    def rest_idle(self, run_id, resource):
        # Only foreground releases restart the idle eligibility wait.
        del self._owners[resource][run_id]
        del self._idle_owners[resource]
        if self._on_idle:
            self._on_idle(run_id, "idle_resting", resource=resource)

    def borrowers_of(self, lender_id):
        return {resource: owner for resource, (lender, _) in self._lenders.items() if lender == lender_id
                for owner in self._owners[resource] if owner != lender_id}

    def replacement_ids(self, claims, rules, names):
        victims = set()
        for resource, peers in rules.items():
            if resource not in claims or resource in self._idle_owners:
                continue
            candidates = set(self._owners[resource])
            if resource in self._lenders:
                # A new target can supersede both a gesture and its suspended follower.
                candidates.add(self._lenders[resource][0])
            victims.update(owner for owner in candidates if names[owner] in peers)
        return victims

    def _plan(self, claims, borrow, replacements):
        plan = HandoffPlan()
        for resource, mode in claims.items():
            if resource in self._idle_owners:
                plan.idle[resource] = self._idle_owners[resource]
                continue
            owners = self._owners[resource]
            blockers = [owner for owner, held in owners.items() if owner not in replacements
                        and (mode == Access.WRITE or held == Access.WRITE)]
            lender = self._lenders.get(resource)
            if lender and lender[0] not in replacements and (not blockers or blockers == [lender[0]]):
                owner, switch = lender
                if owner not in borrow.get(resource, ()):
                    blockers = [owner]
                elif owner in owners:
                    plan.transfers[resource] = (owner, switch)
                    continue
                else:
                    plan.inherited[resource] = owner
                    continue
            if blockers:
                plan.conflicts[resource] = blockers
        return plan

    def acquire(self, run_id, claims, lend=None, borrow=None, replacements=(), retire=None):
        plan = self._plan(claims, borrow or {}, replacements)
        if plan.conflicts:
            return plan.conflicts
        # Finish all conflict checks and pause new lenders before retiring a live run.
        paused_lenders = []
        try:
            for resource, (_, switch) in plan.transfers.items():
                switch(False)
                paused_lenders.append(resource)
            for resource, (owner, pause) in plan.idle.items():
                pause()
                del self._owners[resource][owner]
                del self._idle_owners[resource]
                if self._on_idle:
                    self._on_idle(owner, "idle_yielded", resource=resource)
            for victim in replacements:
                # Transfer existing loans directly. Releasing the outgoing borrower must
                # not briefly reactivate a voice session's speaker or a follower's joints.
                for resource in plan.inherited:
                    owners = self._owners[resource]
                    if victim in owners:
                        del owners[victim]
                        owners[run_id] = Access.WRITE
                retire(victim)
        except Exception as exc:
            failed_returns = self.release(run_id)
            for resource in reversed(paused_lenders):
                # A failed return on another output can already have retired this lender.
                if resource in self._lenders:
                    self._resume_lender(resource, failed_returns)
            if failed_returns:
                raise HandoffRollbackError(exc, failed_returns) from exc
            raise
        for resource, (owner, _) in plan.transfers.items():
            del self._owners[resource][owner]
        for resource, mode in claims.items():
            self._owners[resource][run_id] = mode
        for resource, switch in (lend or {}).items():
            self._lenders[resource] = (run_id, switch)
        if self._on_handoff:
            for resource, (owner, _) in plan.transfers.items():
                self._on_handoff("lent", resource, run_id, owner)
            for resource, owner in plan.inherited.items():
                self._on_handoff("inherited", resource, run_id, owner)
        return {}

    def _resume_lender(self, resource, failed_returns):
        owner, switch = self._lenders[resource]
        try:
            switch(True)
        except Exception as exc:
            del self._lenders[resource]
            reason = f"Could not return {resource}: {exception_reason(exc)}"
            failed_returns.setdefault(owner, []).append(reason)
            return False
        return True

    def release(self, run_id):
        failed_returns = {}
        for resource, owners in self._owners.items():
            lender = self._lenders.get(resource)
            if lender and lender[0] == run_id:
                del self._lenders[resource]
            elif lender and run_id in owners and self._resume_lender(resource, failed_returns):
                owner = lender[0]
                owners[owner] = Access.WRITE
                if self._on_handoff:
                    self._on_handoff("returned", resource, run_id, owner)
            if run_id in owners:
                del owners[run_id]
                if not owners:
                    self._free_since[resource] = self._clock()
                    self._idle_owners.pop(resource, None)
        return failed_returns

    def snapshot(self):
        return {resource: dict(owners) for resource, owners in self._owners.items()}
