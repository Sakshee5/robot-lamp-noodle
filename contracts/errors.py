"""Failure outcomes and human-readable reasons for device and runtime exceptions."""

from dataclasses import dataclass


@dataclass(frozen=True)
class BehaviorFailure:
    """The operation completed but could not fulfill the behavior request."""

    message: str


def exception_reason(exc):
    detail = str(exc).strip()
    if detail:
        return detail
    if isinstance(exc, TimeoutError):
        return "Operation timed out"
    return type(exc).__name__
