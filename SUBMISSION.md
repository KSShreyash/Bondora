**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine<br>
**Candidate Name:** Kumar Shreyash<br>
**Institution & Roll Identifier:** Vellore Institute of Technology, Chennai | 23BCE1882<br>
**GitHub Repository Link:** https://github.com/KSShreyash/Bondora<br>
**Target Commit Hash:** 2db87f22ab148336be35b24b633fb6fcf2db9946

## 1. Problem Definition
Counterparties must compute identical settlement amounts while desks reprice whole books. The engine must be exact (paisa-correct), deterministic (identical bits for identical inputs) and fast in bulk
across real conventions: day counts, stubs, holidays, amortisation, calls, record dates and SEBI XIRR.

## 2. Solution Approach with use case
1. `make run` loads term sheets, dealer quotes, a par curve and a holiday calendar.
2. Bad quotes (crossed, stale, wide, one-sided) are rejected with reasons.
3. Quoted bonds are marked at mid; yield, risk, yield-to-worst and Z-spread follow.
4. Unquoted bonds are priced off the curve plus the median Z-spread of quoted same-sector peers.
5. A vectorised engine re-solves every yield as a cross-check; a SHA-256 digest seals the output.

**Trade-off:** two engines. Decimal is exact (~1 ms per yield); float64 vectors are ~50x faster but approximate.
Tests assert agreement ≤1e-10; observed ~1e-14.

## 3. User Interface Design
A web workbench, opened at localhost:8000 by the one-command run: edit a term sheet and price, yield, risk and cash flows update live. Its centrepiece is a
draggable price–yield curve with the duration tangent, making convexity visible. A slider shows order-size impact.

## 4. System Architecture & Technical Approach
- **Street:** Dirty = Σ CFₖ(1+y/f)^−(w+k), where w = remaining fraction of the period (Excel `PRICE`/ICMA). **SEBI XIRR:** Σ CFᵢ(1+y)^−(dᵢ/365).
- **Day counts** are exact `Fraction`s. ICMA walks notional periods on the maturity-anchored grid, which handles stubs.
- **Yield solver:** safeguarded Newton with an analytic derivative and a bisection fallback. It converges or raises, never NaN.
- **Elasticity:** E_y = −D_mod·y. Order impact uses the square-root law, P = mid ± kσ√(Q/ADV), so ε = 2P/(P−mid).
- **Data structures:** frozen validated `BondSpec`; cash-flow matrices bucketed by width so short bonds aren't
  padded to 480 columns; a log-linear discount curve; a process pool for the exact passes.

## 5. Invariants, Concurrency & Edge Conditions
213 tests, Hypothesis-fuzzed over random term sheets (stubs, amortisation, calls, holidays):
- `dirty == clean + accrued` exactly (fixed-point at 1e-25). Price is decreasing and convex. Round trip < 1e-15.
- Principal sums to 100%. ICMA period = 1/f exactly. Par bond on a coupon date = outstanding notional.
- Batch ≈ exact (≤1e-10), and bit-identical under permutation and chunking: column-ordered sums replace `np.sum`, whose pairwise tree depends on width.
- Output is independent of decimal context, worker count and input order.

Edge cases: settlement on a coupon date, a weekend or the day before maturity, record-date trades, 29 February, long stubs,
prices from 0.5 to 1e30, infinite or NaN targets. Each gives a correct result, a typed error or NaN, never a silent wrong number.

## 6. Empirical Benchmarks & Performance Metrics
Docker `python:3.11.9-slim` (digest-pinned), NumPy 2.1.3, i5-1135G7 with 8 threads; 2,000 seeded Indian-market bonds, up to 479 flows each.

| Metric | Result |
|---|---|
| Exact price p50 / p99 | 170 µs / 3.4 ms |
| Exact yield p50 / p99 | 1.1 ms / 26 ms |
| Batch pricing | 1.4–2.6M bonds/s |
| Batch yield (verified) | 34–50k bonds/s |
| 202k-price scenario grid | 0.10 s |
| Batch vs exact | 3.2e-15 (price), 1.0e-14 (yield) |
| 500-bond book | 2.4 s, 3,390 checks, 0 failures |

Ranges span repeated laptop runs. The digest is identical on Windows and in the Linux container.

## 7. Trade-Off Analysis & Scalability Limits
- Curves stay float64: market inputs carry about 6 significant digits.
- **At 10× scale** the bottleneck is building cash flows (about 450 µs per bond). Remedy: cache the yield-independent structures per
  (ISIN, settle date) and build them in parallel. Then port the kernel to Numba/Rust and shard books with per-shard digests.
  Long monthly bonds (p99 of 25 ms) would solve in float64 first, then polish with 1–2 Decimal Newton steps.

## 8. AI Assistance Audit Log
Tools: Claude Code (Anthropic Claude) for implementation pairing and test generation; every change test-gated.
- **ICMA false stubs:** the AI's ACT/ACT ICMA stepped notional periods back per period, making 31 Jan–29 Feb a false stub.
  Hypothesis caught it; fixed via the maturity-anchored grid.
- **Wrong reference:** the AI recalled Excel's value as 94.63436122; an independent closed form gave 94.6343616213. Tests now use
  the documented value plus the closed form.
- **Hidden non-determinism:** `CashFlow.amount` used the ambient decimal context, so CLI results differed from tests in the 25th
  digit; the invariant report caught it. Fix: `@pinned` entry points, tested under hostile contexts.
- **Adversarial review:** an AI review found a fat-finger quote crashing the book and batch yields returning unconverged
  guesses; both fixed test-first (`tests/test_adversarial.py`).
