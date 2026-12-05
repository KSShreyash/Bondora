"""Typed error hierarchy. Callers can catch BondoraError for anything engine-raised."""


class BondoraError(Exception):
    """Base class for all engine errors."""


class ValidationError(BondoraError, ValueError):
    """A term sheet, quote or request violates a domain rule."""


class ConvergenceError(BondoraError, ArithmeticError):
    """A numerical solver could not find a root within tolerance."""


class MarketDataError(BondoraError):
    """Market data is missing, stale, crossed or otherwise unusable."""
