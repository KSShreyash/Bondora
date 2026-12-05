"""Seeded generator of realistic Indian debt-market term sheets and market data.

Used for the demo pipeline, benchmarks and out-of-sample fuzzing. Nothing in the engine
depends on it: evaluators can drop in their own files. A fixed seed gives identical
output on every machine (``random.Random`` is platform independent).
"""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from decimal import Decimal

from .calendar import add_months
from .conventions import BDC, DayCount, Frequency, YieldConvention
from .instruments import BondSpec

ARCHETYPES = (
    # name, weight
    ("GSEC", 18), ("SDL", 12), ("PSU", 14), ("CORP", 22), ("NBFC_AMORT", 8),
    ("STEP_UP", 6), ("CALLABLE", 8), ("ZERO", 6), ("MONTHLY", 6),
)


def _rate(rng: random.Random, lo: float, hi: float) -> Decimal:
    return Decimal(rng.randint(int(lo * 10000), int(hi * 10000))) / Decimal(10000)


def _one(rng: random.Random, i: int, asof: date) -> BondSpec:
    kind = rng.choices([a for a, _ in ARCHETYPES], weights=[w for _, w in ARCHETYPES])[0]
    years = rng.choice([1, 2, 3, 5, 7, 10, 15, 20, 30, 40])
    issue = asof - timedelta(days=rng.randint(30, 365 * min(years, 8)))
    issue = issue.replace(day=min(issue.day, 28)) if rng.random() < 0.7 else issue
    maturity = add_months(issue, 12 * years, eom=False)
    if maturity <= asof + timedelta(days=30):
        maturity = add_months(asof, 12 * rng.randint(1, 10), eom=False)
    sector = {"NBFC_AMORT": "NBFC", "MONTHLY": "NBFC", "STEP_UP": "CORP", "CALLABLE": "CORP"}.get(kind, kind)
    base = dict(bond_id=f"{kind}-{i:05d}", issue_date=issue, maturity_date=maturity, sector=sector)

    if kind in ("GSEC", "SDL"):
        lo, hi = (0.062, 0.075) if kind == "GSEC" else (0.066, 0.078)
        return BondSpec(**base, coupon_rate=_rate(rng, lo, hi), frequency=Frequency.SEMI_ANNUAL,
                        day_count=DayCount.THIRTY_360_US, bdc=BDC.FOLLOWING)
    if kind == "ZERO":
        return BondSpec(**base, coupon_rate=Decimal(0), frequency=Frequency.ZERO,
                        day_count=DayCount.ACT_365F, bdc=BDC.FOLLOWING)
    corp = dict(day_count=DayCount.ACT_ACT_ISDA, bdc=BDC.FOLLOWING, ex_coupon_days=15,
                yield_convention=YieldConvention.SEBI_XIRR, sebi_holiday_rule=True)
    if kind == "MONTHLY":
        return BondSpec(**base, coupon_rate=_rate(rng, 0.085, 0.11), frequency=Frequency.MONTHLY, **corp)
    rate = _rate(rng, 0.071, 0.105)
    if kind == "NBFC_AMORT" and years >= 3:
        dates = [add_months(maturity, -12 * k, eom=False) for k in (2, 1)]
        dates = [d for d in dates if d > issue]
        return BondSpec(**base, coupon_rate=rate, frequency=Frequency.ANNUAL,
                        amortization=tuple((d, Decimal(30)) for d in dates), **corp)
    if kind == "STEP_UP" and years >= 3:
        eff = add_months(maturity, -12 * (years // 2), eom=False)
        return BondSpec(**base, coupon_rate=rate, frequency=Frequency.ANNUAL,
                        step_ups=((eff, rate + Decimal("0.0050")),), **corp)
    if kind == "CALLABLE" and years >= 5:
        call = add_months(maturity, -12 * (years // 2), eom=False)
        return BondSpec(**base, coupon_rate=rate, frequency=Frequency.ANNUAL,
                        call_schedule=((call, Decimal(100)),), **corp)
    return BondSpec(**base, coupon_rate=rate, frequency=Frequency.ANNUAL, **corp)


def generate_term_sheets(n: int, seed: int, asof: date) -> list[BondSpec]:
    rng = random.Random(seed)
    return [_one(rng, i, asof) for i in range(n)]


def generate_par_curve(seed: int) -> tuple[list[float], list[float]]:
    """An upward-sloping Indian sovereign-style par curve with seeded noise."""
    rng = random.Random(seed)
    tenors = [0.25, 0.5, 1, 2, 3, 5, 7, 10, 15, 20, 30, 40]
    level, slope = 0.064 + rng.uniform(-0.004, 0.004), rng.uniform(0.004, 0.012)
    pars = [round(level + slope * (1 - 2.718281828 ** (-t / 6)) + rng.uniform(-0.0003, 0.0003), 6)
            for t in tenors]
    return tenors, pars


def generate_quotes(specs, model_clean: dict[str, Decimal], seed: int, asof: datetime,
                    coverage: float = 0.85, bad_fraction: float = 0.06):
    """Dealer quotes around a model price: most clean, some deliberately bad (crossed,
    stale, wide, one-sided, duplicates) to exercise the hygiene layer."""
    from .marketdata import Quote

    rng = random.Random(seed)
    quotes = []
    for spec in specs:
        if rng.random() > coverage or spec.bond_id not in model_clean:
            continue
        mid = model_clean[spec.bond_id] + Decimal(rng.randint(-60, 60)) / Decimal(100)
        half = Decimal(rng.randint(2, 15)) / Decimal(100)
        ts = asof - timedelta(minutes=rng.randint(1, 120))
        bid, ask = mid - half, mid + half
        r = rng.random()
        if r < bad_fraction / 5:
            bid, ask = ask, bid  # crossed
        elif r < 2 * bad_fraction / 5:
            ts = asof - timedelta(days=3)  # stale
        elif r < 3 * bad_fraction / 5:
            bid, ask = mid - 4, mid + 4  # wide
        elif r < 4 * bad_fraction / 5:
            bid = None  # one-sided
        elif r < bad_fraction:
            quotes.append(Quote(spec.bond_id, bid - 1, ask - 1, ts - timedelta(minutes=30), "DLR2"))
        quotes.append(Quote(spec.bond_id, bid, ask, ts, rng.choice(["DLR1", "DLR2", "DLR3"])))
    return quotes
