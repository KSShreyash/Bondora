"""Vectorised float64 pricing engine for bulk workloads.

Cash-flow structure is the expensive, yield-independent part. It is built once per
(bond, settlement) by the reference engine, so both engines share one definition of the
conventions, and is then packed into dense, zero-padded matrices. Pricing, yield solving
and risk then run as array operations across the whole book.

Layout: rows are grouped into width buckets (next power of two of each bond's flow
count, minimum 8), so a 5-year annual bond is not padded out to the 480 columns of a
40-year monthly bond.

Determinism: per-row sums are accumulated column by column in a fixed left-to-right
order rather than with ``np.sum`` (whose pairwise-summation tree depends on the padded
width). Padding zeros add exactly 0.0, so each row's result is bit-identical regardless
of batch composition, bucket width, row order or chunk size. The yield solver only
iterates rows that have not converged, which changes nothing for any row's arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .errors import ValidationError
from .pricing import Timeline


@dataclass(frozen=True)
class Block:
    rows: np.ndarray     # indices into the full book
    times: np.ndarray    # (n, w)
    amounts: np.ndarray  # (n, w)
    g: np.ndarray        # (n,)


@dataclass(frozen=True)
class CashflowMatrix:
    times: np.ndarray    # (N, M) discount exponents in compounding periods
    amounts: np.ndarray  # (N, M) cash per 100 face, 0 for padding
    g: np.ndarray        # (N,)  compounding frequency (base = 1 + y/g)
    accrued: np.ndarray  # (N,)
    blocks: tuple[Block, ...] = ()

    @classmethod
    def from_timelines(cls, timelines: Sequence[Timeline]) -> "CashflowMatrix":
        n = len(timelines)
        lengths = np.array([len(t.times) for t in timelines], dtype=np.int64)
        m = int(lengths.max()) if n else 0
        times = np.zeros((n, m))
        amounts = np.zeros((n, m))
        for i, tl in enumerate(timelines):
            k = len(tl.times)
            times[i, :k] = [float(t) for t in tl.times]
            amounts[i, :k] = [float(a) for a in tl.amounts]
        g = np.array([float(t.g) for t in timelines])
        accrued = np.array([float(t.accrued) for t in timelines])
        widths = np.maximum(8, 2 ** np.ceil(np.log2(np.maximum(lengths, 1)))).astype(np.int64)
        widths = np.minimum(widths, max(m, 1))
        blocks = []
        for w in sorted(set(widths.tolist())):
            rows = np.flatnonzero(widths == w)
            blocks.append(Block(rows, np.ascontiguousarray(times[rows, :w]),
                                np.ascontiguousarray(amounts[rows, :w]), g[rows]))
        return cls(times, amounts, g, accrued, tuple(blocks))

    def __len__(self) -> int:
        return self.amounts.shape[0]


def _row_sum(x: np.ndarray) -> np.ndarray:
    acc = np.zeros(x.shape[0])
    for j in range(x.shape[1]):
        acc += x[:, j]
    return acc


def _log_base(g: np.ndarray, y: np.ndarray) -> np.ndarray:
    base = 1.0 + y / g
    if not np.all(np.isfinite(base)) or np.any(base <= 0):
        raise ValidationError("every yield must be finite and above -frequency")
    return np.log(base)


def _check(m: CashflowMatrix, y) -> np.ndarray:
    y = np.asarray(y, dtype=np.float64)
    if y.shape != (len(m),):
        raise ValidationError(f"expected {len(m)} yields, got shape {y.shape}")
    return y


def _pv(times, amounts, lb):
    # Near the bracket edge y -> -g discount factors overflow to +inf; that is the correct
    # limit (price -> infinity) and the solver's comparisons handle it, so silence it here.
    with np.errstate(over="ignore", invalid="ignore"):
        return amounts * np.exp(-times * lb[:, None])


def _block_price(b: Block, y: np.ndarray) -> np.ndarray:
    with np.errstate(over="ignore", invalid="ignore"):
        return _row_sum(_pv(b.times, b.amounts, _log_base(b.g, y)))


def batch_price(m: CashflowMatrix, y: np.ndarray) -> np.ndarray:
    """Dirty prices for a vector of yields."""
    y = _check(m, y)
    out = np.empty(len(m))
    for b in m.blocks:
        out[b.rows] = _block_price(b, y[b.rows])
    return out


def batch_risk(m: CashflowMatrix, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(Macaulay duration, modified duration, convexity) per bond."""
    y = _check(m, y)
    mac, mod, conv = (np.empty(len(m)) for _ in range(3))
    for b in m.blocks:
        lb = _log_base(b.g, y[b.rows])
        pv = _pv(b.times, b.amounts, lb)
        p, s1, s2 = _row_sum(pv), _row_sum(b.times * pv), _row_sum(b.times * (b.times + 1.0) * pv)
        base = np.exp(lb)
        mac[b.rows] = s1 / (b.g * p)
        mod[b.rows] = s1 / (b.g * base * p)
        conv[b.rows] = s2 / (b.g * b.g * base * base * p)
    return mac, mod, conv


def _solve_block(b: Block, dirty: np.ndarray, tol: float, max_iter: int) -> np.ndarray:
    n = len(b.rows)
    lo = -b.g * (1.0 - 1e-9)
    hi = np.ones(n)
    for _ in range(40):  # expand the upper bracket where needed
        need = _block_price(b, hi) > dirty
        if not need.any():
            break
        hi = np.where(need, hi * 4.0, hi)
    ok = np.isfinite(dirty) & (dirty > 0) & (_block_price(b, lo) >= dirty) & (_block_price(b, hi) <= dirty)
    y = np.where((lo < 0.07) & (0.07 < hi), 0.07, 0.5 * (lo + hi))
    active = np.flatnonzero(ok)
    for _ in range(max_iter):
        if active.size == 0:
            break
        t, a, g = b.times[active], b.amounts[active], b.g[active]
        ya, la, ha = y[active], lo[active], hi[active]
        lb = _log_base(g, ya)
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            pv = _pv(t, a, lb)
            diff = _row_sum(pv) - dirty[active]
            deriv = -_row_sum(t * pv) / (g * np.exp(lb))
            la = np.where(diff > 0, ya, la)
            ha = np.where(diff <= 0, ya, ha)
            step = np.where(deriv != 0, ya - diff / deriv, 0.5 * (la + ha))
        step = np.where((step > la) & (step < ha), step, 0.5 * (la + ha))
        converged = np.abs(step - ya) <= tol * np.maximum(1.0, np.abs(ya))
        y[active], lo[active], hi[active] = step, la, ha
        active = active[~converged]
    ok[active] = False  # never return an unconverged guess
    # Final verification: a yield is only reported if it actually reprices the target.
    safe = np.where(ok, y, 0.0)
    with np.errstate(over="ignore", invalid="ignore"):
        repriced = _block_price(b, np.where(1.0 + safe / b.g > 0, safe, 0.0))
    ok &= np.abs(repriced - dirty) <= 1e-9 * np.maximum(1.0, np.abs(dirty))
    return np.where(ok, y, np.nan)


def batch_yield(m: CashflowMatrix, dirty: np.ndarray, tol: float = 1e-14, max_iter: int = 200) -> np.ndarray:
    """Vectorised safeguarded Newton (bisection fallback) for every bond at once.

    Rows with no attainable yield (non-finite or non-positive target, outside the bracket),
    rows that do not converge, and rows whose answer fails to reprice the target within
    1e-9 relative all return NaN. A wrong yield is never returned silently.
    """
    dirty = _check(m, dirty)
    out = np.empty(len(m))
    for b in m.blocks:
        out[b.rows] = _solve_block(b, dirty[b.rows], tol, max_iter)
    return out
