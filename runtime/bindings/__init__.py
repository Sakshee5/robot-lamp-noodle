"""The runtime contract for one SDK capability."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from ..resources import Access


@dataclass(frozen=True)
class Binding:
    description: str
    parameters: dict
    claims: dict[str, Access]
    # Return the planned duration, or None when only the device knows when it finishes.
    start: Callable[[dict, float], float | None]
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

    def __post_init__(self):
        if self.lend.keys() & self.borrow:
            raise ValueError("A binding cannot lend and borrow the same resource")
        if any(self.claims.get(resource) != Access.WRITE for resource in self.lend.keys() | self.borrow):
            raise ValueError("Lending or borrowing requires a write claim")
