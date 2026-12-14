"""Structured error hierarchy for DutchBay finance engines.

Skeleton introduced for institutional hardening. Existing code continues to raise
ValueError / Exception; later phases will migrate hot paths to these typed errors
so reports and CI can distinguish configuration, convergence, and domain failures.

All errors carry an optional machine-readable ``code`` for the report layer.
"""

from __future__ import annotations

from typing import Optional


class DutchBayError(Exception):
    """Base class for all DutchBay-specific errors."""

    def __init__(self, message: str, *, code: Optional[str] = None) -> None:
        super().__init__(message)
        self.code: str = code or self.__class__.__name__


class ConfigurationError(DutchBayError):
    """Invalid or incomplete scenario / jurisdiction configuration."""


class ConvergenceError(DutchBayError):
    """Iterative solver (gearing, tax shield, IRR, etc.) failed to converge."""

    def __init__(
        self,
        message: str,
        *,
        residual: Optional[float] = None,
        iterations: Optional[int] = None,
        code: Optional[str] = None,
    ) -> None:
        super().__init__(message, code=code)
        self.residual: Optional[float] = residual
        self.iterations: Optional[int] = iterations


class NonUniqueIRR(DutchBayError):
    """Multiple real roots found; ranking may not be reliable."""


class JurisdictionUnsupported(DutchBayError):
    """Requested jurisdiction pack is incomplete or unsupported."""


class ResourceAssessmentError(DutchBayError):
    """Frozen resource assessment missing, invalid, or out of date."""


__all__ = [
    "ConfigurationError",
    "ConvergenceError",
    "DutchBayError",
    "JurisdictionUnsupported",
    "NonUniqueIRR",
    "ResourceAssessmentError",
]
