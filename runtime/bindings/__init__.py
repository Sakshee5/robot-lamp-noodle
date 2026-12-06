"""The runtime contract for one SDK capability."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from contracts.preconditions import CheckResult
from ..resources import Access


@dataclass(frozen=True)
class PhasedPlayback:
    duration_s: float
    # Phase starts on the same monotonic clock as the SDK timeline.
    phases: tuple[tuple[float, str], ...]


@dataclass(frozen=True)
class Binding:
    description: str
    parameters: dict
    claims: dict[str, Access]
    # Timed operations can also report phases. A device-driven duration is None.
    start: Callable[[dict, float], float | None | PhasedPlayback]
    active: Callable[[dict], bool]
    cancel: Callable[[], None]
    result: Callable[[], dict | None] | None = None
    # Only an explicitly permitted borrower can temporarily take a lendable claim.
    lend: dict[str, Callable[[bool], None]] = field(default_factory=dict)
    borrow: frozenset[str] = frozenset()
    service: Callable[[Callable, Callable], None] | None = None
    # Each source drains monotonic timestamps for its declared event kind.
    observations: dict[str, Callable[[], Iterable[float]]] = field(default_factory=dict)
    on_observation: dict[str, Callable[[float], None]] = field(default_factory=dict)
    checks: dict[str, Callable[..., CheckResult]] = field(default_factory=dict)

    def __post_init__(self):
        if self.lend.keys() & self.borrow:
            raise ValueError("A binding cannot lend and borrow the same resource")
        if any(self.claims.get(resource) != Access.WRITE for resource in self.lend.keys() | self.borrow):
            raise ValueError("Lending or borrowing requires a write claim")
