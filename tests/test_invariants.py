"""Core system invariants, fuzzed across arbitrary term sheets with Hypothesis.

Each test names the invariant it guarantees; together they are the empirical proof the
brief asks for (mandate 3)."""

from decimal import Decimal as D

from hypothesis import given, settings, strategies as st

from bondora.calendar import HolidayCalendar
from bondora.conventions import DayCount, YieldConvention
from bondora.pricing import BondPricer

from .strategies import bond_specs, settlement_for, yields

from .strategies import CAL  # noqa: E402  (calendar with holidays)
FAST = settings(max_examples=int(__import__("os").environ.get("FUZZ_EXAMPLES", "120")), deadline=None)


@FAST
@given(data=st.data(), spec=bond_specs())
def test_invariant_dirty_is_clean_plus_accrued(data, spec):
    settle = data.draw(settlement_for(spec))
    p = BondPricer(spec, CAL).price(settle, data.draw(yields))
    assert p.dirty == p.clean + p.accrued


@FAST
@given(data=st.data(), spec=bond_specs())
def test_invariant_price_strictly_decreasing_and_convex_in_yield(data, spec):
    pricer = BondPricer(spec, CAL)
    settle = data.draw(settlement_for(spec))
    y = data.draw(yields)
    h = D("0.0025")
    tl = pricer.timeline(settle)
    p_lo, p_mid, p_hi = (pricer.dirty_price(tl, y - h), pricer.dirty_price(tl, y), pricer.dirty_price(tl, y + h))
    if any(t > 0 for t in tl.times):
        assert p_lo > p_mid > p_hi
        assert p_lo + p_hi >= 2 * p_mid


@FAST
@given(data=st.data(), spec=bond_specs())
def test_invariant_yield_price_round_trip(data, spec):
    pricer = BondPricer(spec, CAL)
    settle = data.draw(settlement_for(spec))
    y = data.draw(yields)
    clean = pricer.price(settle, y).clean
    if clean > 0 and any(t > 0 for t in pricer.timeline(settle).times):
        assert abs(pricer.yield_from_clean(settle, clean) - y) < D("1e-15")


@FAST
@given(data=st.data(), spec=bond_specs())
def test_invariant_accrued_bounded_by_current_coupon(data, spec):
    pricer = BondPricer(spec, CAL)
    settle = data.draw(settlement_for(spec))
    cur = next(f for f in pricer.flows if f.accrual_start <= settle < f.accrual_end)
    acc = pricer.accrued(settle)
    assert -cur.coupon <= acc <= cur.coupon
    if settle == cur.accrual_start and spec.ex_coupon_days == 0 and cur.pay_date > settle:
        assert acc == 0  # (a payment rolled to on/before settlement belongs to the seller)


@FAST
@given(data=st.data(), spec=bond_specs(day_counts=(DayCount.ACT_ACT_ICMA,),
                                       conventions=(YieldConvention.STREET,), allow_zero=False))
def test_invariant_par_bond_prices_at_outstanding_notional_on_coupon_dates(data, spec):
    if spec.redemption != 100 or spec.step_ups or spec.first_coupon_date or spec.sebi_holiday_rule:
        return  # par-at-par needs a flat coupon on the regular grid (SEBI rule may shorten the last period)
    pricer = BondPricer(spec, CAL)
    starts = pricer.flows[1:]
    if not starts or spec.ex_coupon_days:
        return
    cur = data.draw(st.sampled_from(starts))
    p = pricer.price(cur.accrual_start, spec.coupon_rate)
    # prices are per 100 of original face: a par bond is worth its outstanding notional
    assert abs(p.clean - cur.notional) < D("1e-24")


@FAST
@given(data=st.data(), spec=bond_specs())
def test_invariant_risk_measures_are_consistent(data, spec):
    pricer = BondPricer(spec, CAL)
    settle = data.draw(settlement_for(spec))
    y = data.draw(yields)
    r = pricer.risk(settle, y)
    p = pricer.price(settle, y).dirty
    assert r.macaulay_duration >= 0 and r.convexity >= 0
    years_left = D((spec.maturity_date - settle).days + 7) / D(360)  # ACT/360 years are longest
    assert r.macaulay_duration <= years_left * D("1.01")
    assert abs(r.dv01 - r.modified_duration * p / D(10000)) < D("1e-25")
