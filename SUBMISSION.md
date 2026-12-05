**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine
**Candidate Name:** Kumar Shreyash
**Institution & Roll Identifier:** Vellore Institute of Technology | [ROLL NUMBER]
**GitHub Repository Link:** https://github.com/KSShreyash/Bondora
**Target Commit Hash:** [FROZEN COMMIT SHA]

## 1. Problem Definition
Counterparties must compute identical settlement amounts while desks reprice whole books. The engine must be exact (paisa-correct), deterministic (same inputs give identical bits) and fast in bulk
across real conventions: day counts, stubs, holidays, amortisation, calls, record dates and SEBI XIRR.

## 2. Solution Approach with use case
1. `make run` loads term sheets, dealer quotes, a par curve and a holiday calendar.
2. Bad quotes (crossed, stale, wide, one-sided) are rejected with reasons.
3. Quoted bonds are marked at mid; yield, duration, convexity, DV01, yield-to-worst and Z-spread follow.
4. Unquoted bonds are priced off the curve plus the median Z-spread of quoted peers.
5. A vectorised engine re-solves every yield as a cross-check; a SHA-256 digest seals the output.

**Trade-off:** two engines. Decimal is exact but takes about 1 ms per yield; float64 vectors are about 50x faster but approximate.
Fuzz tests prove they agree to about 1e-14.

## 3. User Interface Design
A web workbench: edit a term sheet and price, yield, risk and cash flows update live. Its centrepiece is a
draggable price–yield curve with the duration tangent, which makes convexity visible. An order-size slider shows impact
and demand elasticity.

## 4. System Architecture & Technical Approach
- **Street:** Dirty = Σ CFₖ(1+y/f)^−(w+k), where w = remaining fraction of the period (Excel `PRICE`/ICMA). **SEBI XIRR:** Σ CFᵢ(1+y)^−(dᵢ/365).
- **Day counts** are exact `Fraction`s. ICMA walks notional periods on the maturity-anchored grid, which handles stubs.
- **Yield solver:** safeguarded Newton with an analytic derivative and a bisection fallback. It converges or raises, never NaN.
- **Elasticity:** E_y = −D_mod·y. Order impact uses the square-root law, P = mid ± kσ√(Q/ADV), so ε = 2P/(P−mid).
- **Data structures:** frozen validated `BondSpec`; cash-flow matrices bucketed by width so short bonds aren't
  padded to 480 columns; a log-linear discount curve; a process pool for the exact passes.

## 5. Invariants, Concurrency & Edge Conditions
185 tests, Hypothesis-fuzzed over random term sheets:
- `dirty == clean + accrued` exactly (fixed-point at 1e-25). Price is decreasing and convex. Round trip < 1e-15.
- Principal sums to 100%. ICMA period = 1/f exactly. Par bond on a coupon date = 100.
- Batch ≈ exact (≤1e-10), and bit-identical under permutation and chunking: column-ordered sums replace `np.sum`, whose pairwise tree depends on width.
- Output is independent of decimal context, worker count and input order.

Edge cases: settlement on a coupon date or the day before maturity, record-date trades, 29 February and month-end rolls, long stubs,
prices of 0.5 and 5000, NaN inputs, matured bonds (isolated as ERROR rows).

## 6. Empirical Benchmarks & Performance Metrics
Docker `python:3.11.9-slim` (digest-pinned), NumPy 2.1.3, i5-1135G7 with 8 threads; 2,000 seeded Indian-market bonds, up to 479 flows each.

| Metric | Result |
|---|---|
| Exact price p50 / p99 | 153 µs / 3.1 ms |
| Exact yield p50 / p99 | 1.0 ms / 24.8 ms |
| Batch pricing | 2.59M bonds/s |
| Batch yield | 50.8k bonds/s |
| 202k-price scenario grid | 0.083 s |
| Batch vs exact | 3.2e-15 (price), 1.0e-14 (yield) |
| 500-bond book | 1.7 s, 3,390 checks, 0 failures |

The digest is identical on a Windows host and in the Linux container.

## 7. Trade-Off Analysis & Scalability Limits
- Decimal costs about 50x float64 but buys exact settlement. Curves stay float64, because market inputs have about 6 significant digits.
- **At 10× scale** the bottleneck is building cash flows (about 390 µs per bond). Remedy: cache the yield-independent structures per
  (ISIN, settle date) and build them in parallel. Then move the memory-bound kernel to Numba or Rust and shard books, with a digest per shard.
  Long monthly bonds (p99 of 25 ms) would solve in float64 first, then polish with 1–2 Decimal Newton steps.

## 8. AI Assistance Audit Log
Tools: Claude Code (Anthropic Claude) for implementation pairing and test generation; every change test-gated.
- **ICMA false stubs:** the AI's ACT/ACT ICMA stepped notional periods back from each period end, so 31 January to 29 February
  became a stub. Hypothesis caught it. Fix: use the maturity-anchored grid, plus a regression test.
- **Wrong reference:** the AI recalled Excel's value as 94.63436122. An independent closed form gave 94.6343616213. The test now uses
  the documented value plus an exact closed form.
- **Hidden non-determinism:** `CashFlow.amount` used the ambient decimal context, so CLI results differed from the tests in the 25th
  digit. The end-to-end invariant report caught it. Fix: `@pinned` on every entry point, tested under hostile contexts.
