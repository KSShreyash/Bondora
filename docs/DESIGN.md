# Bondora — Design Document

**Problem:** Yubi Engineering Campus Challenge, Problem 1: High-Precision Bond Pricing Engine.
**Brief:** a deterministic, high-throughput bond pricing engine that handles market data,
complex term-sheet conventions, day-count fractions, cash-flow schedules, and price elasticity.

## 1. Intent

Yubi runs an Indian debt marketplace where corporate bonds, G-Secs and structured debt
are quoted, priced and settled. A pricing engine there must be:

* **Correct to the paisa.** Two counterparties must compute the same settlement amount
  from the same term sheet, so money math has to be exact and convention-driven, not
  "close enough" floating point.
* **Deterministic.** Same inputs mean bit-identical outputs, regardless of batch size, order or
  thread count. Reconciliation and audit depend on this.
* **Fast in bulk.** End-of-day marking, risk reports and live RFQ screens reprice
  thousands of instruments many times over.
* **Convention-complete.** Day counts, business-day adjustment, stubs, end-of-month,
  amortisation, step-ups, calls and India-specific yield conventions (SEBI XIRR).

Success means the reviewers can run one command, see correct prices that match independent
references (Excel `PRICE`/`YIELD`, exact-rational day-count math), see invariant tests pass
including property-based fuzzing, and see measured throughput numbers.

## 2. Goals / Non-goals / Anti-goals

**Goals**
- Term-sheet model: fixed, zero-coupon, amortising, step-up, callable (YTW).
- Day-count library: ACT/ACT ICMA, ACT/ACT ISDA, ACT/365F, ACT/360, ACT/364, 30/360 US,
  30E/360, 30E/360 ISDA, ACT/365L.
- Schedule generation: backward roll anchored on maturity, short/long front stubs, end-of-month rule,
  business-day conventions (Following, Modified Following, Preceding, Unadjusted) over a
  pluggable holiday calendar.
- Pricing: price↔yield (street periodic compounding, SEBI XIRR annual ACT/365), clean/dirty/
  accrued, curve pricing (discount curve + Z-spread), risk (Macaulay & modified duration,
  convexity, DV01, yield elasticity).
- Market data: quote ingestion with validation (crossed, stale, out-of-range), par-curve
  bootstrapping into a discount curve, interpolation.
- Price elasticity: (a) price–yield elasticity (analytic), (b) size-dependent execution price
  via a square-root market-impact demand model, both with stated assumptions.
- Two engines: an **exact reference engine** (Python `Decimal`, 34 digits) and a **vectorised
  batch engine** (NumPy float64), with a parity test that keeps them within 1e-10.
- Interfaces: CLI pipeline (one command), REST API (FastAPI), small web UI term-sheet
  calculator.
- Tests: unit, known-value, edge-case, property-based (Hypothesis) invariants, determinism.

**Non-goals**
- Floating-rate notes, inflation-linked bonds, credit models (OAS lattices). These are documented as
  extensions.
- Live exchange connectivity. Market data comes from files or API payloads.

**Anti-goals (a failure even if it "works")**
- Floating-point accumulation in settlement amounts.
- Hardcoded results or lookup tables keyed on the sample data.
- Non-reproducible builds (unpinned deps).
- A solver that silently returns a wrong yield instead of raising.

## 3. Constraints (from the brief)
- Repo layout: `README.md`, `SUBMISSION.md` (≤800 words), `Dockerfile`, `src/`, `tests/`.
- One command builds and runs end-to-end on sample data in < 3 minutes.
- Strictly pinned dependencies.
- Automated invariant tests; out-of-sample generalisation (no overfitting).

## 4. Approaches considered

| Approach | Pros | Cons |
|---|---|---|
| **A. Python: Decimal reference engine + NumPy vectorised engine (chosen)** | Exact money math *and* throughput. The parity between the two is itself a verifiable invariant. Fast to build and easy to defend line by line. | Python per-bond overhead in the reference path (mitigated by the batch engine). |
| B. Rust core + Python bindings | Highest raw speed, strong typing | Slow Docker builds against the 3-min budget, PyO3 build complexity, harder to defend live for a student timeline. |
| C. Pure float64 Python (QuantLib-style) | Simplest | Fails the "high-precision / paisa-exact" goal. Float drift in accrued/settlement amounts. |

Chosen: **A.** The precision/throughput tension is handled by giving each workload its own engine
and proving they agree.

## 5. Architecture

```
src/bondora/
  conventions.py   enums: DayCount, Frequency, BDC, YieldConvention
  calendar.py      HolidayCalendar (weekends + holiday set), business-day adjustment, date math
  daycount.py      year_fraction(start, end, dc, *, ref_end, freq, maturity, eom, anchor) -> Fraction
  schedule.py      generate_schedule(term sheet) -> periods (unadjusted/adjusted, ref periods)
  instruments.py   BondSpec (validated term sheet: amortisation, step-ups, call schedule)
  cashflows.py     build_cashflows(spec, calendar) -> list[CashFlow]
  pricing.py       reference engine (Decimal): accrued, price, yield_from_clean (safeguarded
                   Newton, bisection fallback), risk measures, YTW, settlement amount
  curve.py         DiscountCurve (log-linear DF interpolation), bootstrap from par yields, Z-spread
  marketdata.py    Quote validation and cleaning, snapshot loading (CSV/JSON)
  elasticity.py    price–yield elasticity, square-root impact execution pricing
  batch.py         vectorised engine: padded cash-flow matrices, batched price/yield/risk
  engine.py        PricingEngine facade: request -> result, deterministic ordering
  io.py            loaders for term sheets / market data, result writers
  cli.py           `bondora generate|run|bench|serve`
  api.py           FastAPI app + static UI
  web/index.html   term-sheet calculator UI
```

**Pipeline (`bondora run`):** load term sheets + market-data snapshot, validate quotes,
bootstrap the curve, build cash flows, price every bond (yield→price, price→yield, curve price,
Z-spread, risk), cross-check reference vs batch engines, write `out/results.csv` +
`out/report.json`, print summary and benchmark.

### Key formulations
- **Street yield (periodic compounding f):** `Dirty = Σ CF_k / (1+y/f)^(w + k)`, where `w = DSC/E` is the
  fraction of the current coupon period remaining, measured in the bond's day count.
  This matches Excel `PRICE` for 30/360 and the ICMA convention for ACT/ACT.
- **SEBI XIRR (Indian corporate bonds):** `Dirty = Σ CF_i / (1+y)^((d_i − d_s)/365)`.
- **Accrued:** coupon × accrual fraction from period start to settlement. Holiday rule (SEBI): interest
  accrues to the *unadjusted* coupon date, cash moves on the adjusted date, and on a
  maturity-date holiday the redemption is paid on the previous business day with interest to that day.
- **Record date / ex-coupon:** if settlement falls within `ex_coupon_days` before the next coupon
  (Indian market record date, typically 15 days), that payment (coupon and any partial redemption)
  belongs to the record-date holder. Accrued is then negative (−coupon × fraction remaining) and the
  payment is excluded from the buyer's flows. The same applies when a business-day roll pays a flow
  on or before a non-business settlement date. The final redemption's window is not tradable.
- **30/360 regular periods** pay exactly rate/f with E = 360/f (Excel `PRICE`); the day count is used
  for stubs and accrued interest. If 30/360 leaves zero days to a month-end maturity, the discount
  time falls back to actual days.
- **Yield solve:** Newton on the analytic derivative, guarded by a bracket. It falls back to bisection when a
  step leaves the bracket, and raises `ConvergenceError` if no root is bracketed. Tolerance is 1e-28 on yield
  (exact engine). The batch solver uses 1e-14 and returns NaN for any row it cannot verify.
- **Curve:** bootstrap annual/semi-annual par yields into discount factors (sequential solve),
  log-linear DF interpolation (piecewise-constant forwards). DFs are validated as positive; tests verify they
  decrease when rates are positive.
- **Elasticity:** `E_y = (dP/P)/(dy/y) = −D_mod·y`. Execution price for size Q:
  `P_exec = P_mid ∓ σ_P · k · sqrt(Q/ADV)` (Almgren / square-root law), monotone in Q.

### Precision model
- Reference engine: `decimal.Context(prec=34, rounding=ROUND_HALF_EVEN)` (IEEE decimal128 precision).
  Day-count fractions are computed as exact `Fraction`s, then converted.
- Reported prices are fixed-point at 25 dp, so `dirty == clean + accrued` holds exactly. The CSV
  presentation layer rounds half-even (prices and risk 6 dp, yields 8 dp).
- Batch engine: float64, with parity asserted to ≤1e-10 (about 1e-14 observed).

## 6. Invariants (tested)
1. Dirty = Clean + Accrued (exact in Decimal).
2. Price is strictly decreasing and convex in yield.
3. Round-trip yield→price→yield within 1e-15.
4. Σ principal repayments = face value. No negative cash flows.
5. Accrued is 0 at period start and in [0, coupon) within a period (negative only inside a record-date window).
6. ACT/ACT ICMA regular period fraction = 1/f exactly. ISDA fractions are additive.
7. Schedule dates strictly increase, end at maturity, and stubs are within limits.
8. Par bond (coupon = yield) on a coupon date prices at its outstanding notional (exactly 100 for bullets).
9. Analytic duration/convexity match finite differences.
10. Batch engine ≈ reference engine (≤1e-10) on randomised portfolios.
11. Determinism: identical output hash under input permutation and different chunk sizes.
12. YTW ≤ YTM for callable bonds. Execution price is monotone in size.
13. Invalid inputs are rejected with typed errors (maturity ≤ issue, yield ≤ −f, NaN, negative face…).

## 7. Calls made without the owner (review these)
- Language/stack: Python 3.11, NumPy, FastAPI, pytest + Hypothesis; pip with exact `==` pins.
- "Price elasticity of demand" interpreted as price–yield elasticity plus a size-dependent
  execution-price (demand) model. Both are documented as interpretations.
- India-first conventions (SEBI XIRR, SEBI holiday rule) added because Yubi operates in Indian debt
  markets. International conventions (ICMA/ISDA) are also supported.
- Holiday calendar ships as data (a sample NSE-style list), not code. Any calendar can be loaded.

## 8. Left to the builder
Module internals, test fixture generation, UI styling, and benchmark harness details.
