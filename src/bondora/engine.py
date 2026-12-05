"""Portfolio pricing engine: the end-to-end marking workflow.

    term sheets + curve + raw quotes
        -> quote hygiene (reject crossed / stale / wide / one-sided / superseded)
        -> pass 1: QUOTED bonds  -- mark at clean mid, solve yield, risk, Z-spread
        -> peer spreads           -- median quoted Z-spread per (yield convention, frequency)
        -> pass 2: MODEL bonds    -- discount on curve + peer spread, then yield and risk
        -> cross-check            -- vectorised float64 engine re-solves every yield
        -> results sorted by bond_id + SHA-256 digest of the canonical output

One bad instrument never stops the book: it becomes an ERROR row with the reason.
The reference passes can fan out over processes; results are keyed and sorted, so the
digest is identical for any worker count or input order.
"""

from __future__ import annotations

import hashlib
import json
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Iterable, Sequence

import numpy as np

from .batch import CashflowMatrix, batch_yield
from .calendar import WEEKENDS_ONLY, HolidayCalendar
from .curve import DiscountCurve, price_from_curve, z_spread
from .errors import BondoraError
from .instruments import BondSpec
from .marketdata import Quote, Rejection, clean_quotes
from .precision import pinned, quantize
from .pricing import BondPricer

STATUS_QUOTED, STATUS_MODEL, STATUS_ERROR = "QUOTED", "MODEL", "ERROR"


@dataclass(frozen=True)
class BondResult:
    bond_id: str
    status: str
    message: str = ""
    clean: Decimal | None = None
    dirty: Decimal | None = None
    accrued: Decimal | None = None
    ytm: Decimal | None = None
    ytw: Decimal | None = None
    ytw_date: date | None = None
    macaulay: Decimal | None = None
    modified: Decimal | None = None
    convexity: Decimal | None = None
    dv01: Decimal | None = None
    elasticity: Decimal | None = None
    z_spread_bps: float | None = None
    batch_ytm: float | None = None

    def to_row(self) -> dict[str, str]:
        """Presentation rounding (half-even). Prices 6 dp, yields 8 dp, risk 6 dp."""
        def d(x, places):
            return "" if x is None else str(quantize(x, places))
        return {
            "bond_id": self.bond_id, "status": self.status, "message": self.message,
            "clean": d(self.clean, 6), "dirty": d(self.dirty, 6), "accrued": d(self.accrued, 6),
            "ytm": d(self.ytm, 8), "ytw": d(self.ytw, 8),
            "ytw_date": "" if self.ytw_date is None else self.ytw_date.isoformat(),
            "macaulay": d(self.macaulay, 6), "modified": d(self.modified, 6),
            "convexity": d(self.convexity, 6), "dv01": d(self.dv01, 8),
            "elasticity": d(self.elasticity, 8),
            "z_spread_bps": "" if self.z_spread_bps is None else f"{self.z_spread_bps:.4f}",
        }


@dataclass
class PortfolioResult:
    settle: date
    results: list[BondResult]
    rejections: list[Rejection]
    digest: str
    max_parity_error: float
    timings: dict[str, float] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        out = {STATUS_QUOTED: 0, STATUS_MODEL: 0, STATUS_ERROR: 0}
        for r in self.results:
            out[r.status] += 1
        return out


def _analytics(pricer: BondPricer, settle: date, clean: Decimal, status: str, z: float | None) -> BondResult:
    ytm = pricer.yield_from_clean(settle, clean)
    px = pricer.price(settle, ytm)
    risk = pricer.risk(settle, ytm)
    ytw, ytw_date = (pricer.yield_to_worst(settle, clean) if pricer.spec.call_schedule
                     else (ytm, pricer.spec.maturity_date))
    # The mark is authoritative: report it verbatim and derive dirty from it, rather than
    # re-deriving clean from the solved yield (which could differ in the 25th decimal).
    clean = quantize(clean, 25)
    return BondResult(
        bond_id=pricer.spec.bond_id, status=status, clean=clean, dirty=clean + px.accrued, accrued=px.accrued,
        ytm=ytm, ytw=ytw, ytw_date=ytw_date, macaulay=risk.macaulay_duration,
        modified=risk.modified_duration, convexity=risk.convexity, dv01=risk.dv01,
        elasticity=risk.yield_elasticity, z_spread_bps=None if z is None else z * 1e4,
    )


@pinned
def _price_quoted(args) -> BondResult:
    spec, cal, settle, curve, mid = args
    try:
        pricer = BondPricer(spec, cal)
        z = z_spread(pricer, settle, curve, float(mid))
        return _analytics(pricer, settle, mid, STATUS_QUOTED, z)
    except Exception as exc:  # noqa: BLE001 - one instrument must never take down the book
        return BondResult(spec.bond_id, STATUS_ERROR, f"{type(exc).__name__}: {exc}")


@pinned
def _price_model(args) -> BondResult:
    spec, cal, settle, curve, z = args
    try:
        pricer = BondPricer(spec, cal)
        dirty = price_from_curve(pricer, settle, curve, z)
        clean = quantize(Decimal(repr(dirty)) - pricer.accrued(settle), 10)
        return _analytics(pricer, settle, clean, STATUS_MODEL, z)
    except Exception as exc:  # noqa: BLE001 - one instrument must never take down the book
        return BondResult(spec.bond_id, STATUS_ERROR, f"{type(exc).__name__}: {exc}")


def _peer_keys(spec: BondSpec) -> list[tuple]:
    """Peer groups from most to least specific: issuer sector, then market convention."""
    keys: list[tuple] = []
    if spec.sector:
        keys.append(("sector", spec.sector))
    keys.append(("convention", spec.yield_convention.value, int(spec.frequency)))
    return keys


def digest_rows(rows: Iterable[dict[str, str]]) -> str:
    payload = json.dumps(list(rows), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


class PricingEngine:
    def __init__(self, calendar: HolidayCalendar = WEEKENDS_ONLY):
        self.calendar = calendar

    def _map(self, fn, jobs: list, workers: int) -> list[BondResult]:
        if workers <= 1 or len(jobs) < 2:
            return [fn(j) for j in jobs]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(fn, jobs, chunksize=max(1, len(jobs) // (workers * 4))))

    @pinned
    def price_portfolio(self, specs: Sequence[BondSpec], settle: date, curve: DiscountCurve,
                        quotes: Sequence[Quote], asof: datetime, *, workers: int = 1,
                        max_quote_age: timedelta = timedelta(days=1),
                        max_spread_pct: Decimal = Decimal("2")) -> PortfolioResult:
        ids = [s.bond_id for s in specs]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate bond_id in portfolio")
        timings: dict[str, float] = {}
        t0 = time.perf_counter()
        by_id = {s.bond_id: s for s in specs}
        mids, rejections = clean_quotes([q for q in quotes if q.bond_id in by_id], asof,
                                        max_quote_age, max_spread_pct)
        rejections.extend(Rejection(q, "unknown-bond") for q in quotes if q.bond_id not in by_id)
        timings["quote_hygiene_s"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        quoted_ids = sorted(mids)
        results = {r.bond_id: r for r in self._map(
            _price_quoted, [(by_id[i], self.calendar, settle, curve, mids[i].mid) for i in quoted_ids], workers)}

        peers: dict[tuple, list[float]] = {}
        all_z: list[float] = []
        for i in quoted_ids:
            r = results[i]
            if r.status == STATUS_QUOTED and r.z_spread_bps is not None:
                all_z.append(r.z_spread_bps / 1e4)
                for key in _peer_keys(by_id[i]):
                    peers.setdefault(key, []).append(r.z_spread_bps / 1e4)
        peer_z = {k: statistics.median(sorted(v)) for k, v in peers.items()}
        fallback = statistics.median(sorted(all_z)) if all_z else 0.0

        def spread_for(spec: BondSpec) -> float:
            return next((peer_z[k] for k in _peer_keys(spec) if k in peer_z), fallback)

        model_ids = sorted(i for i in by_id if i not in results)
        results.update({r.bond_id: r for r in self._map(
            _price_model, [(by_id[i], self.calendar, settle, curve, spread_for(by_id[i]))
                           for i in model_ids], workers)})
        timings["reference_engine_s"] = time.perf_counter() - t0

        t0 = time.perf_counter()
        ordered = [results[i] for i in sorted(results)]
        ordered, max_err = self._cross_check(ordered, by_id, settle)
        timings["batch_cross_check_s"] = time.perf_counter() - t0

        rows = [r.to_row() for r in ordered]
        return PortfolioResult(settle=settle, results=ordered, rejections=rejections,
                               digest=digest_rows(rows), max_parity_error=max_err, timings=timings)

    def _cross_check(self, ordered: list[BondResult], by_id, settle) -> tuple[list[BondResult], float]:
        ok = [r for r in ordered if r.status != STATUS_ERROR]
        if not ok:
            return ordered, 0.0
        tls = [BondPricer(by_id[r.bond_id], self.calendar).timeline(settle) for r in ok]
        m = CashflowMatrix.from_timelines(tls)
        ys = batch_yield(m, np.array([float(r.dirty) for r in ok]))
        # A NaN row (no attainable float64 yield) only affects that row's own check.
        errs = [abs(float(r.ytm) - y) for r, y in zip(ok, ys) if np.isfinite(y)]
        patched = {r.bond_id: BondResult(**{**r.__dict__, "batch_ytm": float(y) if np.isfinite(y) else None})
                   for r, y in zip(ok, ys)}
        return [patched.get(r.bond_id, r) for r in ordered], max(errs, default=0.0)
