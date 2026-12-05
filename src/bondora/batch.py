"""Vectorised float64 pricing engine for bulk workloads.

Cash-flow structure is the expensive, yield-independent part. It is built once per
(bond, settlement) by the reference engine, so both engines share one definition of the
conventions, and is then packed into dense, zero-padded N x M matrices. Pricing,
yield solving and risk then run as array operations across the whole book.

Determinism: per-row sums are accumulated column by column in a fixed left-to-right
order rather than with ``np.sum`` (whose pairwise-summation tree depends on the
padded width M). Padding zeros add exactly 0.0, so each row's result is bit-identical
regardless of batch composition, row order or chunk size.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .errors import ValidationError
from .pricing import Timeline


@dataclass(frozen=True)
class CashflowMatrix:
    times: np.ndarray    # (N, M) discount exponents in compounding periods
    amounts: np.ndarray  # (N, M) cash per 100 face, 0 for padding
    g: np.ndarray        # (N,)  compounding frequency (base = 1 + y/g)
    accrued: np.ndarray  # (N,)

    @classmethod
    def from_timelines(cls, timelines: Sequence[Timeline]) -> "CashflowMatrix":
        n = len(timelines)
        m = max((len(t.times) for t in timelines), default=0)
        times = np.zeros((n, m))
        amounts = np.zeros((n, m))
        for i, tl in enumerate(timelines):
            k = len(tl.times)
            times[i, :k] = [float(t) for t in tl.times]
            amounts[i, :k] = [float(a) for a in tl.amounts]
        g = np.array([float(t.g) for t in timelines])
        accrued = np.array([float(t.accrued) for t in timelines])
        return cls(times, amounts, g, accrued)

    def __len__(self) -> int:
        return self.amounts.shape[0]


def _row_sum(x: np.ndarray) -> np.ndarray:
    acc = np.zeros(x.shape[0])
    for j in range(x.shape[1]):
        acc += x[:, j]
    return acc


def _log_base(m: CashflowMatrix, y: np.ndarray) -> np.ndarray:
    y = np.asarray(y, dtype=np.float64)
    if y.shape != (len(m),):
        raise ValidationError(f"expected {len(m)} yields, got shape {y.shape}")
    base = 1.0 + y / m.g
    if not np.all(np.isfinite(base)) or np.any(base <= 0):
        raise ValidationError("every yield must be finite and above -frequency")
    return np.log(base)


def _moments(m: CashflowMatrix, y: np.ndarray):
    lb = _log_base(m, y)
    # Near the bracket edge y -> -g discount factors overflow to +inf; that is the correct
    # limit (price -> infinity) and the solver's comparisons handle it, so silence it here.
    with np.errstate(over="ignore", invalid="ignore"):
        pv = m.amounts * np.exp(-m.times * lb[:, None])
        p = _row_sum(pv)
        s1 = _row_sum(m.times * pv)
        s2 = _row_sum(m.times * (m.times + 1.0) * pv)
    return p, s1, s2, np.exp(lb)


def batch_price(m: CashflowMatrix, y: np.ndarray) -> np.ndarray:
    """Dirty prices for a vector of yields."""
    return _moments(m, y)[0]


def batch_risk(m: CashflowMatrix, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(Macaulay duration, modified duration, convexity) per bond."""
    p, s1, s2, base = _moments(m, y)
    return s1 / (m.g * p), s1 / (m.g * base * p), s2 / (m.g * m.g * base * base * p)


def batch_yield(m: CashflowMatrix, dirty: np.ndarray, tol: float = 1e-14, max_iter: int = 200) -> np.ndarray:
    """Vectorised safeguarded Newton (bisection fallback) for every bond at once.

    Rows that cannot be bracketed return NaN; callers surface them as errors.
    """
    dirty = np.asarray(dirty, dtype=np.float64)
    n = len(m)
    lo = -m.g * (1.0 - 1e-9)
    hi = np.ones(n)
    for _ in range(40):  # expand the upper bracket where needed
        need = batch_price(m, hi) > dirty
        if not need.any():
            break
        hi = np.where(need, hi * 4.0, hi)
    ok = (batch_price(m, lo) >= dirty) & (batch_price(m, hi) <= dirty) & (dirty > 0)
    y = np.where(ok, np.clip(0.07, lo, hi), np.nan)
    y = np.where(ok & ~((lo < y) & (y < hi)), 0.5 * (lo + hi), y)
    done = ~ok
    yy = np.where(ok, y, 0.0)
    for _ in range(max_iter):
        p, s1, _, base = _moments(m, yy)
        diff = p - dirty
        lo = np.where(diff > 0, yy, lo)
        hi = np.where(diff <= 0, yy, hi)
        deriv = -s1 / (m.g * base)
        with np.errstate(divide="ignore", invalid="ignore"):
            step = np.where(deriv != 0, yy - diff / deriv, 0.5 * (lo + hi))
        step = np.where((step > lo) & (step < hi), step, 0.5 * (lo + hi))
        converged = np.abs(step - yy) <= tol * np.maximum(1.0, np.abs(yy))
        yy = np.where(done, yy, step)
        done = done | converged
        if done.all():
            break
    return np.where(ok, yy, np.nan)
