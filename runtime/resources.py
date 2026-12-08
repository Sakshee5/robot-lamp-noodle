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


@dataclass(frozen=True)
class FreePeriod:
    since: float
    previous_behavior: str | None = None


class ResourceBoard:
    def __init__(self, resources, on_handoff=None, *, clock=monotonic):
        self._owners = {resource: {} for resource in resources}
        self._lenders = {}
        self._on_handoff = on_handoff
        self._clock = clock
        self._free = dict.fromkeys(self._owners, FreePeriod(clock()))
        self._yieldable = {}

    def free_period(self, resource):
        return None if self._owners.get(resource) else self._free.get(resource)

    def owns(self, run_id, resource):
        return run_id in self._owners[resource]

    def borrowers_of(self, lender_id):
        return {resource: owner for resource, (lender, _) in self._lenders.items() if lender == lender_id
                for owner in self._owners[resource] if owner != lender_id}

    def replacement_ids(self, claims, rules, names):
        victims = set()
        for resource, peers in rules.items():
            if resource not in claims or resource in self._yieldable:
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

    def acquire(self, run_id, claims, lend=None, borrow=None, replacements=(), retire=None, *, yields=()):
        yielding = {self._yieldable[r] for r in claims if r in self._yieldable and r not in yields}
        victims = dict.fromkeys((*replacements, *yielding))
        plan = self._plan(claims, borrow or {}, victims)
        if plan.conflicts:
            return plan.conflicts
        # Finish all conflict checks and pause new lenders before retiring a live run.
        paused_lenders = []
        try:
            for resource, (_, switch) in plan.transfers.items():
                switch(False)
                paused_lenders.append(resource)
            for victim in victims:
                # Release redirects these loans only when the outgoing run actually exits.
                handoff = {r: run_id for r in plan.inherited if victim in self._owners[r]}
                retire(victim, yielding=victim in yielding, handoff=handoff)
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
        for resource in yields:
            self._yieldable[resource] = run_id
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

    def release(self, run_id, *, handoff=None, behavior=None):
        failed_returns = {}
        for resource, owners in self._owners.items():
            lender = self._lenders.get(resource)
            if lender and lender[0] == run_id:
                del self._lenders[resource]
            elif handoff and resource in handoff:
                owners[handoff[resource]] = Access.WRITE
            elif lender and run_id in owners and self._resume_lender(resource, failed_returns):
                owner = lender[0]
                owners[owner] = Access.WRITE
                if self._on_handoff:
                    self._on_handoff("returned", resource, run_id, owner)
            if run_id in owners:
                del owners[run_id]
                if not owners:
                    self._free[resource] = FreePeriod(self._clock(), behavior)
                if self._yieldable.get(resource) == run_id:
                    del self._yieldable[resource]
        return failed_returns

    def snapshot(self):
        return {resource: dict(owners) for resource, owners in self._owners.items()}
