"""Discount curves: construction, par-curve bootstrapping and curve/spread pricing.

Curves operate in float64: market inputs carry 4-6 significant digits, so extra
precision would be false precision. Time is ACT/365F from the curve reference date.
Interpolation is log-linear in discount factors (piecewise-flat forwards), which keeps
forwards positive whenever discount factors fall, and never produces the overshoot of cubic
splines on sparse emerging-market curves.
"""

from __future__ import annotations

import bisect
import math
from datetime import date
from typing import Sequence

from .errors import ConvergenceError, MarketDataError


class DiscountCurve:
    def __init__(self, ref_date: date, times: Sequence[float], dfs: Sequence[float]):
        if len(times) == 0 or len(times) != len(dfs):
            raise MarketDataError("curve needs equal, non-empty times and discount factors")
        ts = [float(t) for t in times]
        ds = [float(d) for d in dfs]
        if any(not math.isfinite(x) for x in ts + ds):
            raise MarketDataError("curve inputs must be finite")
        if ts[0] <= 0 or any(b <= a for a, b in zip(ts, ts[1:])):
            raise MarketDataError("curve times must be positive and strictly increasing")
        if any(d <= 0 for d in ds):
            raise MarketDataError("discount factors must be positive")
        self.ref_date = ref_date
        self.times = [0.0] + ts
        self.log_dfs = [0.0] + [math.log(d) for d in ds]

    def time(self, d: date) -> float:
        return (d - self.ref_date).days / 365.0

    def df(self, t: float) -> float:
        if t <= 0:
            return 1.0
        ts, ls = self.times, self.log_dfs
        i = bisect.bisect_right(ts, t) - 1
        if i >= len(ts) - 1:  # flat-forward extrapolation from the last segment
            i = len(ts) - 2
        w = (t - ts[i]) / (ts[i + 1] - ts[i])
        return math.exp(ls[i] + w * (ls[i + 1] - ls[i]))

    def zero_rate(self, t: float) -> float:
        """Continuously compounded zero rate."""
        return -math.log(self.df(t)) / t

    def nodes(self) -> list[tuple[float, float]]:
        return [(t, math.exp(l)) for t, l in zip(self.times[1:], self.log_dfs[1:])]


def bootstrap_par_curve(ref_date: date, tenors: Sequence[float], par_yields: Sequence[float],
                        freq: int = 2) -> DiscountCurve:
    """Sequentially bootstrap par yields (coupon frequency ``freq``) into discount factors.

    Tenors up to one coupon period are treated as zero-coupon (bill) yields. For longer
    tenors, the unknown pillar DF is solved so the par bond prices at exactly 1, with the
    DFs of intermediate coupon dates log-linearly interpolated toward the trial pillar.
    """
    if len(tenors) == 0 or len(tenors) != len(par_yields):
        raise MarketDataError("tenors and par_yields must be equal-length and non-empty")
    pairs = sorted((float(t), float(y)) for t, y in zip(tenors, par_yields))
    times: list[float] = []
    dfs: list[float] = []
    for T, c in pairs:
        if not (math.isfinite(T) and math.isfinite(c)) or T <= 0 or c <= -freq:
            raise MarketDataError(f"invalid par point ({T}, {c})")
        if T <= 1.0 / freq + 1e-12:
            times.append(T)
            dfs.append((1 + c / freq) ** (-T * freq))
            continue
        n = round(T * freq)
        if abs(n - T * freq) > 1e-9:
            raise MarketDataError(f"tenor {T} is not a whole number of coupon periods")
        coupon_times = [i / freq for i in range(1, n + 1)]

        def residual(x: float) -> float:
            trial = DiscountCurve(ref_date, times + [T], dfs + [math.exp(x)])
            return c / freq * sum(trial.df(t) for t in coupon_times) + trial.df(T) - 1.0

        lo, hi = -20.0, 5.0
        if residual(lo) > 0 or residual(hi) < 0:
            raise MarketDataError(f"cannot bootstrap pillar {T} (par yield {c})")
        for _ in range(200):  # bisection: residual is strictly increasing in x
            mid = 0.5 * (lo + hi)
            if residual(mid) > 0:
                hi = mid
            else:
                lo = mid
            if hi - lo < 1e-16:
                break
        times.append(T)
        dfs.append(math.exp(0.5 * (lo + hi)))
    return DiscountCurve(ref_date, times, dfs)


def _flows(pricer, settle: date, curve: DiscountCurve) -> tuple[list[float], list[float], float]:
    pairs = pricer.future_cashflows(settle)
    ts = [curve.time(d) for d, _ in pairs]
    amts = [float(a) for _, a in pairs]
    return ts, amts, curve.time(settle)


def price_from_curve(pricer, settle: date, curve: DiscountCurve, z: float = 0.0) -> float:
    """Dirty price (per 100) discounting each flow on the curve plus a continuous Z-spread,
    valued forward to the settlement date."""
    ts, amts, ts0 = _flows(pricer, settle, curve)
    pv = sum(a * curve.df(t) * math.exp(-z * t) for t, a in zip(ts, amts))
    return pv / (curve.df(ts0) * math.exp(-z * ts0))


def z_spread(pricer, settle: date, curve: DiscountCurve, clean: float) -> float:
    """Constant continuous spread over the curve that reproduces a clean price."""
    target = float(clean) + float(pricer.accrued(settle))
    ts, amts, ts0 = _flows(pricer, settle, curve)
    base = [a * curve.df(t) for t, a in zip(ts, amts)]
    df0 = curve.df(ts0)

    def f(z: float) -> tuple[float, float]:
        pv = sum(b * math.exp(-z * (t - ts0)) for t, b in zip(ts, base)) / df0
        dpv = sum(-(t - ts0) * b * math.exp(-z * (t - ts0)) for t, b in zip(ts, base)) / df0
        return pv - target, dpv

    lo, hi, z = -1.0, 5.0, 0.0
    if f(lo)[0] < 0 or f(hi)[0] > 0:
        raise ConvergenceError(f"no Z-spread in [{lo}, {hi}] reproduces price {clean}")
    for _ in range(200):
        r, d = f(z)
        if r > 0:
            lo = z
        else:
            hi = z
        z_new = z - r / d if d != 0 else 0.5 * (lo + hi)
        if not lo < z_new < hi:
            z_new = 0.5 * (lo + hi)
        if abs(z_new - z) < 1e-15:
            return z_new
        z = z_new
    raise ConvergenceError("Z-spread solve did not converge")
