"""Adapt a hardware SDK operation to the runtime run lifecycle."""

from hardware_sdk import DeviceCapability
from . import Binding
from ..resources import Access


class _DeviceSession:
    # Each binding drives one operation at a time.
    def __init__(self, launch):
        self.launch = launch
        self.operation = None

    def start(self, arguments, start_at):
        self.operation = self.launch(**arguments)
        return self.operation.duration_s

    def active(self, state):
        return self.operation.active()

    def cancel(self):
        if self.operation is not None:
            self.operation.cancel()
            self.operation = None

    def result(self):
        result = self.operation.result
        self.operation = None
        return result


def bind_device_capability(capability: DeviceCapability) -> Binding:
    session = _DeviceSession(capability.launch)
    return Binding(description=capability.description, parameters=capability.parameters,
                   claims={capability.resource: Access.READ if capability.shared_read else Access.WRITE}, start=session.start,
                   active=session.active, cancel=session.cancel, result=session.result)
