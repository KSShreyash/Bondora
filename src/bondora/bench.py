"""Latency and throughput benchmark for both engines.

Measures, on a seeded universe of realistic term sheets:
  * cash-flow construction cost per bond
  * reference (Decimal) single-bond price and yield latency: p50 / p95 / p99
  * batch (float64) price and yield throughput, and a yield-shock scenario grid
  * batch-vs-reference parity on the same instruments
"""

from __future__ import annotations

import os
import platform
import random
import statistics
import time
from datetime import date
from decimal import Decimal

import numpy as np

from .batch import CashflowMatrix, batch_price, batch_yield
from .calendar import WEEKENDS_ONLY
from .pricing import BondPricer
from .sample import generate_term_sheets

SETTLE = date(2026, 12, 7)


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def _lat(xs: list[float]) -> dict[str, float]:
    us = [x * 1e6 for x in xs]
    return {"p50_us": round(_pct(us, 0.50), 1), "p95_us": round(_pct(us, 0.95), 1),
            "p99_us": round(_pct(us, 0.99), 1), "mean_us": round(statistics.fmean(us), 1)}


def run_benchmark(quick: bool = True, seed: int = 7, n_book: int | None = None, n_lat: int | None = None) -> dict:
    n_book = n_book or (2_000 if quick else 20_000)
    n_lat = min(n_lat or (200 if quick else 1_000), n_book)
    n_scen = 101
    rng = random.Random(seed)
    specs = generate_term_sheets(n_book, seed=seed, asof=SETTLE)

    t = time.perf_counter()
    pricers = [BondPricer(s, WEEKENDS_ONLY) for s in specs]
    build_s = time.perf_counter() - t
    t = time.perf_counter()
    tls = [p.timeline(SETTLE) for p in pricers]
    timeline_s = time.perf_counter() - t

    sample = rng.sample(range(n_book), n_lat)
    ys = [Decimal(rng.randint(550, 1150)) / Decimal(10000) for _ in sample]
    price_lat, yield_lat, dirty_ref, clean_ref = [], [], [], []
    for i, y in zip(sample, ys):
        t = time.perf_counter()
        px = pricers[i].price(SETTLE, y)
        price_lat.append(time.perf_counter() - t)
        dirty_ref.append(px.dirty)
        clean_ref.append(px.clean)
    for i, c in zip(sample, clean_ref):
        t = time.perf_counter()
        pricers[i].yield_from_clean(SETTLE, c)
        yield_lat.append(time.perf_counter() - t)

    m = CashflowMatrix.from_timelines(tls)
    y_book = np.array([0.055 + 0.06 * rng.random() for _ in range(n_book)])
    batch_price(m, y_book)  # warm-up
    reps = 5
    t = time.perf_counter()
    for _ in range(reps):
        dirty = batch_price(m, y_book)
    price_s = (time.perf_counter() - t) / reps
    t = time.perf_counter()
    batch_yield(m, dirty)
    yield_s = time.perf_counter() - t

    shocks = np.linspace(-0.03, 0.03, n_scen)
    t = time.perf_counter()
    for sh in shocks:
        batch_price(m, y_book + sh)
    scen_s = time.perf_counter() - t

    sub = CashflowMatrix.from_timelines([tls[i] for i in sample])
    got = batch_price(sub, np.array([float(y) for y in ys]))
    parity = max(abs(g - float(d)) / max(1.0, float(d)) for g, d in zip(got, dirty_ref))
    yb = batch_yield(sub, np.array([float(d) for d in dirty_ref]))
    y_parity = max(abs(a - float(b)) for a, b in zip(yb, ys))

    return {
        "environment": {"python": platform.python_version(), "numpy": np.__version__,
                        "platform": platform.platform(), "cpu_count": os.cpu_count(), "mode": "quick" if quick else "full"},
        "universe": {"bonds": n_book, "max_flows_per_bond": int(m.amounts.shape[1]), "seed": seed,
                     "settle": SETTLE.isoformat()},
        "cashflow_build": {"per_bond_us": round(build_s / n_book * 1e6, 1),
                           "timeline_per_bond_us": round(timeline_s / n_book * 1e6, 1)},
        "reference_engine": {"price": _lat(price_lat), "yield_solve": _lat(yield_lat), "samples": n_lat},
        "batch_engine": {
            "price_throughput_bonds_per_s": round(n_book / price_s),
            "yield_throughput_bonds_per_s": round(n_book / yield_s),
            "scenario_grid": {"scenarios": n_scen, "bond_prices": n_book * n_scen,
                              "seconds": round(scen_s, 3), "bond_prices_per_s": round(n_book * n_scen / scen_s)},
        },
        "parity": {"max_rel_price_diff": parity, "max_abs_yield_diff": y_parity},
    }


def print_benchmark(r: dict) -> None:
    e, u, ref, b = r["environment"], r["universe"], r["reference_engine"], r["batch_engine"]
    print(f"Benchmark ({e['mode']}) python {e['python']} numpy {e['numpy']} on {e['cpu_count']} CPUs")
    print(f"  universe: {u['bonds']} bonds, up to {u['max_flows_per_bond']} flows each")
    print(f"  cash-flow build: {r['cashflow_build']['per_bond_us']} us/bond (+{r['cashflow_build']['timeline_per_bond_us']} us timeline)")
    for k in ("price", "yield_solve"):
        x = ref[k]
        print(f"  exact engine {k:11s}: p50 {x['p50_us']:>8} us  p95 {x['p95_us']:>8} us  p99 {x['p99_us']:>8} us")
    print(f"  batch price : {b['price_throughput_bonds_per_s']:>12,} bonds/s")
    print(f"  batch yield : {b['yield_throughput_bonds_per_s']:>12,} bonds/s")
    g = b["scenario_grid"]
    print(f"  scenarios   : {g['bond_prices']:,} bond-prices in {g['seconds']} s ({g['bond_prices_per_s']:,}/s)")
    print(f"  parity      : price {r['parity']['max_rel_price_diff']:.2e} rel, yield {r['parity']['max_abs_yield_diff']:.2e} abs")
