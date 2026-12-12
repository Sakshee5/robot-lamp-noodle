"""The runtime contract for one SDK capability."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from contracts.errors import BehaviorFailure
from contracts.preconditions import CheckResult
from ..resources import Access, ResourceBoard
from ..triggers import Observation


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
    result: Callable[[], dict | BehaviorFailure | None] | None = None
    # Only an explicitly permitted borrower can temporarily take a lendable claim.
    lend: dict[str, Callable[[bool], None]] = field(default_factory=dict)
    # Resolve targets without actuating, while the previous run can still continue.
    prepare: Callable[[dict], dict | BehaviorFailure] | None = None
    matches_active: Callable[[dict], bool] | None = None
    service: Callable[[Callable, Callable], None] | None = None
    # Sources sample the runtime clock and board under the admission lock.
    observations: dict[str, Callable[[float, ResourceBoard], Iterable[Observation]]] = field(default_factory=dict)
    on_observation: dict[str, Callable[[Observation], None]] = field(default_factory=dict)
    checks: dict[str, Callable[..., CheckResult]] = field(default_factory=dict)

    # Cached observations can be checked before acquiring or borrowing any outputs.
    check_before_admission: bool = False

    def __post_init__(self):
        if any(self.claims.get(resource) != Access.WRITE for resource in self.lend):
            raise ValueError("Lending requires a write claim")
