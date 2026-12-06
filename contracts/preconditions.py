"""Evidence from a start check and the SDK inputs verified by that check."""

from dataclasses import dataclass, field


CAPTURE_MAX_FRAME_AGE_MS = 200


@dataclass(frozen=True)
class CheckResult:
    passed: bool
    evidence: dict
    arguments: dict = field(default_factory=dict)
    reason: str = ""
