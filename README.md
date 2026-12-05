# Bondora

A deterministic, high-precision, high-throughput bond pricing engine for Indian and
international fixed-income conventions. Built for the Yubi Engineering Campus Challenge,
Problem 1.

Bondora has two engines that check each other:

* **an exact engine** (Python `Decimal`, 34 significant digits, ROUND_HALF_EVEN) for anything
  that settles money. It matches Excel `PRICE()`/`YIELD()` and hand-derived closed forms.
* **a vectorised engine** (NumPy float64) for bulk repricing and scenarios: about 2.5M
  bond-prices/s. It agrees with the exact engine to about 1e-14 and is bit-for-bit
  deterministic under any input order or chunking.

## Run it (one command)

```bash
make run
# or, without make:
docker build -t bondora . && docker run --rm bondora
```

This builds a digest-pinned image and runs, end to end, in about 1 minute:

1. the full test suite: 185 unit, known-value, edge-case and property-based invariant tests
2. `bondora run`, which prices the 500-instrument sample book in `data/` (quotes, curve,
   holidays) and writes `out/results.csv` and `out/report.json` (3,390 invariant checks
   re-verified on the output)
3. `bondora bench --quick`, which reports latency percentiles and throughput

Other entry points:

| Command | What it does |
|---|---|
| `make serve` / `docker run --rm -p 8000:8000 bondora serve` | Web workbench at <http://localhost:8000>, API docs at `/docs` |
| `docker run --rm bondora test` | Test suite only |
| `docker run --rm bondora bench` | Full benchmark (20,000 bonds) |
| `docker run --rm -v "$PWD/mydata:/app/data" bondora run` | Price your own book (same file formats as `data/`) |

Without Docker (Python 3.11):
`pip install --no-deps -r requirements.lock`, then `PYTHONPATH=src python -m pytest` and
`PYTHONPATH=src python -m bondora run`.

## What it handles

| Area | Coverage |
|---|---|
| Day counts | ACT/ACT ICMA, ACT/ACT ISDA, ACT/365F, ACT/360, ACT/364, ACT/365L, 30/360 US, 30E/360, 30E/360 ISDA. Exact rationals (`Fraction`). |
| Schedules | Backward roll anchored on maturity, short and long front stubs, end-of-month rule, business-day conventions (Following, Modified Following, Preceding, Unadjusted) on a data-driven holiday calendar |
| Instruments | Fixed, zero-coupon, amortising, step-up, callable (yield to worst), premium redemption |
| India-specific | SEBI XIRR yield (annual, actual/365); record-date (ex-coupon) trades with negative accrued; SEBI maturity-holiday rule (redeem on the previous business day, interest to that day); T+1 settlement |
| Yields | Street (ICMA / Excel `PRICE`) and SEBI XIRR, solved by safeguarded Newton (bisection fallback, never NaN) |
| Risk | Macaulay and modified duration, convexity, DV01, yield elasticity (analytic, verified against finite differences) |
| Market data | Quote hygiene (crossed, stale, future, wide, one-sided, superseded quotes rejected with reasons); par-curve bootstrap; log-linear discount curve; Z-spread |
| Elasticity | Price-yield elasticity, plus a size-dependent execution price from the square-root impact law with its price elasticity of demand |

## Architecture and execution flow

```
 data/term_sheets.json   data/par_curve.csv   data/quotes.csv   data/holidays.csv
          |                      |                  |                  |
    io.load_term_sheets   curve.bootstrap     marketdata.clean     HolidayCalendar
   (bad sheets reported)   (par -> DFs)      (typed rejections)          |
          |                      |                  |                  |
          +----------+-----------+------------------+------------------+
                     v
        engine.PricingEngine.price_portfolio         (parallel over processes)
          pass 1  QUOTED: clean = mid -> yield, risk, YTW, Z-spread    [pricing.BondPricer]
          peers   median quoted Z-spread per (yield convention, frequency)
          pass 2  MODEL: curve + peer spread -> clean -> yield, risk
          check   batch.batch_yield re-solves every yield in float64   [batch.CashflowMatrix]
                     v
        results sorted by bond_id -> SHA-256 digest -> results.csv / report.json
```

| Module | Responsibility |
|---|---|
| `conventions.py`, `errors.py`, `precision.py` | Enums, typed errors, the decimal128 context and the `@pinned` decorator |
| `calendar.py`, `daycount.py`, `schedule.py` | Business days, exact year fractions, coupon schedules |
| `instruments.py`, `cashflows.py` | Validated immutable term sheet, exact cash flows |
| `pricing.py` | Exact engine: accrued, price and yield, risk, yield to worst, settlement amount |
| `batch.py` | Vectorised engine: width-bucketed matrices, deterministic row sums |
| `curve.py`, `marketdata.py`, `elasticity.py` | Curves and Z-spread, quote hygiene, size-dependent pricing |
| `engine.py`, `cli.py`, `api.py`, `web/` | Orchestration, CLI, REST API, web workbench |

## Guarantees (each enforced by tests in `tests/`)

* `dirty == clean + accrued` exactly (prices are fixed-point at 1e-25)
* Price strictly decreasing and convex in yield; yield→price→yield round trip < 1e-15
* Principal repaid sums to exactly 100% of face; no negative cash flows
* ACT/ACT ICMA regular periods are exactly 1/f; actual day counts are additive
* Par bond on a coupon date prices at exactly 100 (ICMA)
* Batch engine within 1e-10 of the exact engine; bit-identical under permutation and chunking
* Output independent of the caller's decimal context, worker count and input order (digest test)
* Invalid input raises a typed error: one bad instrument becomes an ERROR row, never a crash

See [`SUBMISSION.md`](SUBMISSION.md) for the technical write-up and [`docs/DESIGN.md`](docs/DESIGN.md)
for the design document.
