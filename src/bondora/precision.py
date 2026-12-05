"""Precision policy for the reference engine.

34 significant digits = IEEE 754 decimal128, rounding half-even (banker's rounding),
so intermediate results carry ~19 more digits than float64 and settlement rounding
is unbiased.
"""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction

PREC = 34
CONTEXT = Context(prec=PREC, rounding=ROUND_HALF_EVEN)


def frac_to_dec(f: Fraction) -> Decimal:
    with localcontext(CONTEXT):
        return Decimal(f.numerator) / Decimal(f.denominator)


def quantize(x: Decimal, places: int) -> Decimal:
    """Round to a fixed number of decimal places, half-even."""
    with localcontext(CONTEXT):
        return x.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)


def pinned(fn):
    """Run ``fn`` under the engine's decimal context, whatever the caller's context is.

    Every public entry point that does Decimal arithmetic is wrapped, so results never
    depend on ambient interpreter state (a determinism requirement)."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with localcontext(CONTEXT):
            return fn(*args, **kwargs)

    return wrapper
