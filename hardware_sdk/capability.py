"""The capabilities a peripheral driver can supply to any robot."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import ContextManager, Protocol

from contracts.preconditions import CheckResult


class DeviceOperation(Protocol):
    duration_s: float | None
    result: dict | None

    def active(self) -> bool: ...
    def cancel(self) -> None: ...


@dataclass(frozen=True)
class DeviceCapability:
    name: str
    resource: str
    description: str
    parameters: dict
    launch: Callable[..., DeviceOperation]
    open_session: Callable[[], ContextManager] | None = None
    shared_read: bool = False
    checks: dict[str, Callable[..., CheckResult]] = field(default_factory=dict)


def device_sessions(capabilities):
    """Open a shared driver session once, in capability declaration order."""
    resources_by_session = {}
    for capability in capabilities:
        if capability.open_session is not None:
            resources_by_session.setdefault(capability.open_session, capability.resource)
    return tuple((resource, session) for session, resource in resources_by_session.items())
