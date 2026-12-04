"""Typed connector failures.

A connector raising a bare `Exception` gives the caller no way to decide whether to retry,
back off, escalate, or stop. Pick a subclass rather than raising ConnectorError directly.

Deliberately no "zero objects" error here: zero discovered objects is a `TestResult` status
(see `spi.TestResult`), not a failure.
"""
from __future__ import annotations


class ConnectorError(Exception):
    """Base for every connector failure. Never raise this directly; pick a subclass."""


class Unreachable(ConnectorError):
    """Network, DNS or TLS failure before authentication was attempted."""


class AuthFailed(ConnectorError):
    """Credentials rejected."""


class PermissionDenied(ConnectorError):
    """Authenticated, but the grant is insufficient."""


class RateLimited(ConnectorError):
    """The source asked us to slow down, and told us for how long.

    `retry_after` is the point: without a typed hint the caller cannot back off correctly.
    """

    def __init__(self, retry_after: float, message: str = "") -> None:
        self.retry_after = retry_after
        super().__init__(message or f"rate limited; retry after {retry_after}s")


class QuotaExceeded(ConnectorError):
    """A budget is spent (bytes scanned, API calls, credits). Does not resolve by waiting."""


class SchemaUnavailable(ConnectorError):
    """The catalogue could not be read at all. Distinct from discovering zero objects."""


class NotSupported(ConnectorError):
    """The connector declares it cannot do this, and names the missing capability.

    Raised rather than silently degrading — a connector that quietly falls back from a
    change feed to a full snapshot turns a cheap sync into an expensive one with no signal.
    """

    def __init__(self, capability: str, message: str = "") -> None:
        self.capability = capability
        super().__init__(message or f"capability not supported: {capability}")


__all__ = [
    "ConnectorError",
    "Unreachable",
    "AuthFailed",
    "PermissionDenied",
    "RateLimited",
    "QuotaExceeded",
    "SchemaUnavailable",
    "NotSupported",
]
