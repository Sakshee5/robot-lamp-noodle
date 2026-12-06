"""Atomic claims. The runtime serializes board access with run and device updates."""

from enum import Enum
from time import monotonic


class Access(str, Enum):
    READ = "read"
    WRITE = "write"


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
        # Only foreground releases restart the five-second eligibility wait.
        del self._owners[resource][run_id]
        del self._idle_owners[resource]
        if self._on_idle:
            self._on_idle(run_id, "idle_resting", resource=resource)

    def acquire(self, run_id, claims, lend=None, borrow=()):
        conflicts = {}
        transfers = {}
        interruptions = {}
        for resource, mode in claims.items():
            if resource in self._idle_owners:
                interruptions[resource] = self._idle_owners[resource]
                continue
            blockers = [owner for owner, held in self._owners[resource].items()
                        if mode == Access.WRITE or held == Access.WRITE]
            lender = self._lenders.get(resource)
            if resource in borrow and lender and blockers == [lender[0]]:
                transfers[resource] = lender
                continue
            if blockers:
                conflicts[resource] = blockers
        if conflicts:
            return conflicts
        # Keep ownership intact until every driver has actually yielded.
        for _, pause in interruptions.values():
            pause()
        paused_lenders = []
        try:
            for _, switch in transfers.values():
                switch(False)
                paused_lenders.append(switch)
        except Exception:
            for resume in reversed(paused_lenders):
                resume(True)
            raise
        for resource, (owner, _) in transfers.items():
            del self._owners[resource][owner]
        for resource, (owner, _) in interruptions.items():
            del self._owners[resource][owner]
            del self._idle_owners[resource]
            if self._on_idle:
                self._on_idle(owner, "idle_yielded", resource=resource)
        for resource, mode in claims.items():
            self._owners[resource][run_id] = mode
        for resource, switch in (lend or {}).items():
            self._lenders[resource] = (run_id, switch)
        if self._on_handoff:
            for resource, (owner, _) in transfers.items():
                self._on_handoff("lent", resource, run_id, owner)
        return {}

    def release(self, run_id):
        for resource, owners in self._owners.items():
            lender = self._lenders.get(resource)
            if lender and lender[0] == run_id:
                del self._lenders[resource]
            elif lender and run_id in owners:
                owner, switch = lender
                switch(True)
                owners[owner] = Access.WRITE
                if self._on_handoff:
                    self._on_handoff("returned", resource, run_id, owner)
            if run_id in owners:
                del owners[run_id]
                if not owners:
                    self._free_since[resource] = self._clock()
                    self._idle_owners.pop(resource, None)

    def snapshot(self):
        return {resource: dict(owners) for resource, owners in self._owners.items()}
