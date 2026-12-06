"""Human-readable reasons for device and runtime exceptions."""


def exception_reason(exc):
    detail = str(exc).strip()
    if detail:
        return detail
    if isinstance(exc, TimeoutError):
        return "Operation timed out"
    return type(exc).__name__
