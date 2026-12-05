"""Command-line entry point.

    bondora generate --out data --n 500 --seed 7     write a seeded sample market
    bondora run      --data data --out out           price the book end-to-end
    bondora bench    [--quick]                       latency / throughput benchmark
    bondora serve    [--port 8000]                   REST API + web UI
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from . import __version__
from .calendar import HolidayCalendar
from .curve import bootstrap_par_curve, price_from_curve
from .engine import STATUS_ERROR, STATUS_QUOTED, PricingEngine, PortfolioResult
from .io import (load_holidays, load_par_curve, load_quotes, load_term_sheets, spec_to_dict,
                 write_csv, write_quotes)
from .precision import pinned, quantize
from .pricing import BondPricer
from .sample import generate_par_curve, generate_quotes, generate_term_sheets

DEFAULT_SETTLE = date(2026, 12, 7)          # Monday, T+1 after the as-of Friday close
DEFAULT_ASOF = datetime(2026, 12, 4, 17, 0)

# Fixed-date Indian national holidays, used to build the sample calendar only.
_SAMPLE_HOLIDAYS = ((1, 26), (5, 1), (8, 15), (10, 2), (12, 25))
_SPREAD_BPS = {"GSEC": (0, 8), "SDL": (25, 55), "PSU": (55, 95), "CORP": (110, 260), "NBFC_AMORT": (190, 360),
               "STEP_UP": (220, 380), "CALLABLE": (140, 300), "ZERO": (10, 60), "MONTHLY": (260, 420)}


def _sample_calendar_dates(first: int = 2000, last: int = 2080) -> list[date]:
    return [date(y, m, d) for y in range(first, last + 1) for m, d in _SAMPLE_HOLIDAYS]


def cmd_generate(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    settle, asof = DEFAULT_SETTLE, DEFAULT_ASOF
    hol = _sample_calendar_dates()
    cal = HolidayCalendar(hol, name="IN-sample")
    specs = generate_term_sheets(args.n, seed=args.seed, asof=settle)
    tenors, pars = generate_par_curve(seed=args.seed)
    curve = bootstrap_par_curve(settle, tenors, pars)
    rng = random.Random(args.seed + 1)
    model_clean = {}
    for s in specs:
        lo, hi = _SPREAD_BPS[s.bond_id.split("-")[0]]
        pricer = BondPricer(s, cal)
        dirty = price_from_curve(pricer, settle, curve, rng.uniform(lo, hi) / 1e4)
        model_clean[s.bond_id] = quantize(Decimal(repr(dirty)) - pricer.accrued(settle), 2)
    quotes = generate_quotes(specs, model_clean, seed=args.seed + 2, asof=asof)

    (out / "term_sheets.json").write_text(json.dumps([spec_to_dict(s) for s in specs], indent=1))
    write_csv(out / "par_curve.csv", [{"tenor_years": str(t), "par_yield": str(p)} for t, p in zip(tenors, pars)])
    write_quotes(out / "quotes.csv", quotes)
    write_csv(out / "holidays.csv", [{"date": d.isoformat(), "name": "national holiday"} for d in hol])
    (out / "market.json").write_text(json.dumps(
        {"settle_date": settle.isoformat(), "asof": asof.isoformat(), "max_quote_age_hours": 24,
         "max_spread_pct": "2"}, indent=1))
    print(f"wrote {len(specs)} term sheets, {len(quotes)} quotes, {len(tenors)} curve points -> {out}")
    return 0


@pinned
def _invariant_report(res: PortfolioResult, specs_by_id, cal, mids) -> dict:
    checks = Counter()
    failures: list[str] = []

    def check(name: str, ok: bool, bond: str):
        checks[name] += 1
        if not ok:
            failures.append(f"{name}: {bond}")

    for r in res.results:
        if r.status == STATUS_ERROR:
            continue
        pricer = BondPricer(specs_by_id[r.bond_id], cal)
        check("dirty_equals_clean_plus_accrued", r.dirty == r.clean + r.accrued, r.bond_id)
        check("positive_price", r.clean > 0 and r.dirty > 0, r.bond_id)
        check("ytm_reprices_clean", abs(pricer.price(res.settle, r.ytm).clean - r.clean) < Decimal("1e-12"), r.bond_id)
        check("ytw_le_ytm", r.ytw <= r.ytm, r.bond_id)
        check("duration_non_negative", r.modified >= 0 and r.convexity >= 0, r.bond_id)
        check("batch_parity_1e-9", r.batch_ytm is not None and abs(float(r.ytm) - r.batch_ytm) < 1e-9, r.bond_id)
        if r.status == STATUS_QUOTED:
            check("quoted_clean_equals_mid", r.clean == mids[r.bond_id], r.bond_id)
    return {"checks": dict(sorted(checks.items())), "failures": failures, "all_passed": not failures}


def cmd_run(args) -> int:
    data, out = Path(args.data), Path(args.out)
    t_start = time.perf_counter()
    market = json.loads((data / "market.json").read_text())
    settle = date.fromisoformat(args.settle or market["settle_date"])
    asof = datetime.fromisoformat(market["asof"])
    hol_path = data / "holidays.csv"
    cal = HolidayCalendar(load_holidays(hol_path) if hol_path.exists() else [], name="data")
    specs, ts_errors = load_term_sheets(data / "term_sheets.json")
    tenors, pars = load_par_curve(data / "par_curve.csv")
    curve = bootstrap_par_curve(settle, tenors, pars)
    quotes = load_quotes(data / "quotes.csv")
    workers = args.workers or os.cpu_count() or 1

    engine = PricingEngine(cal)
    res = engine.price_portfolio(specs, settle, curve, quotes, asof=asof, workers=workers,
                                 max_quote_age=timedelta(hours=float(market.get("max_quote_age_hours", 24))),
                                 max_spread_pct=Decimal(str(market.get("max_spread_pct", "2"))))
    from .marketdata import clean_quotes  # recompute mids for the invariant report
    mids = {k: v.mid for k, v in clean_quotes([q for q in quotes if q.bond_id in {s.bond_id for s in specs}], asof,
                                              timedelta(hours=float(market.get("max_quote_age_hours", 24))),
                                              Decimal(str(market.get("max_spread_pct", "2"))))[0].items()}
    inv = _invariant_report(res, {s.bond_id: s for s in specs}, cal, mids)
    elapsed = time.perf_counter() - t_start

    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "results.csv", [r.to_row() for r in res.results])
    write_csv(out / "rejected_quotes.csv", sorted(
        ({"bond_id": x.quote.bond_id, "reason": x.reason, "bid": str(x.quote.bid), "ask": str(x.quote.ask),
          "timestamp": x.quote.timestamp.isoformat()} for x in res.rejections),
        key=lambda d: (d["bond_id"], d["timestamp"], d["reason"])))
    write_csv(out / "term_sheet_errors.csv", [{"bond_id": b, "error": e} for b, e in ts_errors])
    report = {
        "engine_version": __version__, "settle_date": settle.isoformat(), "asof": asof.isoformat(),
        "instruments": len(specs) + len(ts_errors), "term_sheet_errors": len(ts_errors),
        "status_counts": res.counts(),
        "quote_rejections": dict(sorted(Counter(x.reason for x in res.rejections).items())),
        "max_parity_error": res.max_parity_error, "digest": res.digest, "invariants": inv,
        "timings_s": {**{k: round(v, 4) for k, v in res.timings.items()}, "total": round(elapsed, 4)},
        "workers": workers,
    }
    (out / "report.json").write_text(json.dumps(report, indent=1))

    c = res.counts()
    print(f"Bondora {__version__} | settle {settle} | {len(specs)} instruments ({len(ts_errors)} rejected term sheets)")
    print(f"  marked: {c['QUOTED']} quoted, {c['MODEL']} model, {c['ERROR']} errors")
    print(f"  quote hygiene: {sum(report['quote_rejections'].values())} rejected {report['quote_rejections']}")
    print(f"  invariants: {sum(inv['checks'].values())} checks, {len(inv['failures'])} failures")
    print(f"  batch-vs-exact max |dy|: {res.max_parity_error:.3e}")
    print(f"  digest: {res.digest}")
    print(f"  total {elapsed:.2f}s with {workers} worker(s) -> {out}/results.csv, report.json")
    return 0 if inv["all_passed"] else 1


def cmd_bench(args) -> int:
    from .bench import print_benchmark, run_benchmark
    result = run_benchmark(quick=args.quick, seed=args.seed, n_book=args.n, n_lat=args.samples)
    print_benchmark(result)
    if args.out:
        Path(args.out).mkdir(parents=True, exist_ok=True)
        (Path(args.out) / "benchmark.json").write_text(json.dumps(result, indent=1))
    return 0


def cmd_serve(args) -> int:
    import uvicorn
    uvicorn.run("bondora.api:app", host=args.host, port=args.port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bondora", description="Deterministic high-precision bond pricing engine")
    p.add_argument("--version", action="version", version=f"bondora {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="write a seeded sample market")
    g.add_argument("--out", default="data")
    g.add_argument("--n", type=int, default=500)
    g.add_argument("--seed", type=int, default=7)
    g.set_defaults(fn=cmd_generate)
    r = sub.add_parser("run", help="price a book end-to-end")
    r.add_argument("--data", default="data")
    r.add_argument("--out", default="out")
    r.add_argument("--settle", default=None)
    r.add_argument("--workers", type=int, default=0, help="0 = all cores")
    r.set_defaults(fn=cmd_run)
    b = sub.add_parser("bench", help="latency / throughput benchmark")
    b.add_argument("--quick", action="store_true")
    b.add_argument("--seed", type=int, default=7)
    b.add_argument("--n", type=int, default=None, help="bonds in the batch universe")
    b.add_argument("--samples", type=int, default=None, help="bonds timed individually")
    b.add_argument("--out", default=None)
    b.set_defaults(fn=cmd_bench)
    s = sub.add_parser("serve", help="REST API and web UI")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
