"""Reference (Decimal) pricing engine: known values, conventions and edge cases."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from bondora.calendar import HolidayCalendar
from bondora.conventions import BDC, DayCount, Frequency, YieldConvention
from bondora.errors import ValidationError
from bondora.instruments import BondSpec
from bondora.pricing import BondPricer

CAL = HolidayCalendar()


def bond(**kw) -> BondSpec:
    base = dict(bond_id="T", issue_date=date(2007, 11, 15), maturity_date=date(2017, 11, 15),
                coupon_rate=D("0.0575"), frequency=Frequency.SEMI_ANNUAL,
                day_count=DayCount.THIRTY_360_US, bdc=BDC.UNADJUSTED)
    base.update(kw)
    return BondSpec(**base)


# --- independent reference values ------------------------------------------------------

def test_matches_excel_price_example():
    # Microsoft Excel PRICE() documentation example (basis 0 = US 30/360, semi-annual),
    # documented result 94.63436 (5 dp).
    p = BondPricer(bond(), CAL).price(date(2008, 2, 15), D("0.065"))
    assert p.clean.quantize(D("0.00001")) == D("94.63436")


def test_matches_closed_form_street_price_to_25_decimal_places():
    # Same bond, written out by hand: 20 coupons of 2.875, w = 90/180, v = 1.0325.
    c, v, w = D("2.875"), D("1.0325"), D("0.5")
    expected = sum(c / v ** (w + k) for k in range(20)) + D(100) / v ** (w + 19) - c * w
    p = BondPricer(bond(), CAL).price(date(2008, 2, 15), D("0.065"))
    assert abs(p.clean - expected) <= D("1e-25")


def test_matches_excel_yield_example():
    # Microsoft Excel YIELD() documentation example -> 6.50%.
    pricer = BondPricer(bond(maturity_date=date(2016, 11, 15)), CAL)
    y = pricer.yield_from_clean(date(2008, 2, 15), D("95.04287"))
    assert abs(y - D("0.065")) < D("1e-6")


def test_sebi_xirr_par_bond_yields_its_coupon():
    # Annual 9% ACT/365F bond over three non-leap years, settle on issue at par.
    s = bond(issue_date=date(2021, 1, 1), maturity_date=date(2024, 1, 1), coupon_rate=D("0.09"),
             frequency=Frequency.ANNUAL, day_count=DayCount.ACT_365F,
             yield_convention=YieldConvention.SEBI_XIRR)
    y = BondPricer(s, CAL).yield_from_clean(date(2021, 1, 1), D(100))
    assert abs(y - D("0.09")) < D("1e-20")


def test_sebi_xirr_matches_independent_float_xirr():
    s = bond(issue_date=date(2022, 3, 10), maturity_date=date(2027, 3, 10), coupon_rate=D("0.0885"),
             frequency=Frequency.ANNUAL, day_count=DayCount.ACT_ACT_ISDA, bdc=BDC.FOLLOWING,
             yield_convention=YieldConvention.SEBI_XIRR)
    pricer = BondPricer(s, CAL)
    settle, y = date(2023, 7, 19), D("0.0912")
    expected = sum(float(f.amount) / (1.0912 ** ((f.pay_date - settle).days / 365))
                   for f in pricer.flows if f.accrual_end > settle)
    assert abs(float(pricer.price(settle, y).dirty) - expected) < 1e-9


def test_zero_coupon_discounts_with_annual_compounding():
    s = bond(frequency=Frequency.ZERO, coupon_rate=D(0), day_count=DayCount.ACT_365F,
             issue_date=date(2024, 1, 1), maturity_date=date(2029, 1, 1))
    p = BondPricer(s, CAL).price(date(2024, 1, 1), D("0.07"))
    t = D(1827) / D(365)
    assert abs(p.dirty - D(100) / (D("1.07") ** t)) < D("1e-25")


# --- invariants on fixed examples ----------------------------------------------------------

def test_dirty_equals_clean_plus_accrued_exactly():
    p = BondPricer(bond(), CAL).price(date(2010, 4, 1), D("0.0612"))
    assert p.dirty == p.clean + p.accrued


def test_par_bond_on_coupon_date_prices_exactly_at_par():
    p = BondPricer(bond(coupon_rate=D("0.07")), CAL).price(date(2012, 5, 15), D("0.07"))
    assert p.accrued == 0
    assert abs(p.clean - D(100)) < D("1e-28")


def test_accrued_interest_30_360():
    # 3 of 6 months accrued on an 8% semi-annual bond = 2.0
    pricer = BondPricer(bond(coupon_rate=D("0.08")), CAL)
    assert pricer.accrued(date(2010, 8, 15)) == D(2)
    assert pricer.accrued(date(2010, 5, 15)) == 0


def test_round_trip_yield_price_yield():
    pricer = BondPricer(bond(), CAL)
    for y in ("-0.005", "0.0001", "0.04", "0.1234", "0.45"):
        clean = pricer.price(date(2009, 9, 9), D(y)).clean
        assert abs(pricer.yield_from_clean(date(2009, 9, 9), clean) - D(y)) < D("1e-18")


def test_analytic_risk_matches_finite_differences():
    pricer = BondPricer(bond(), CAL)
    settle, y, h = date(2009, 9, 9), D("0.061"), D("1e-8")
    r = pricer.risk(settle, y)
    p0 = pricer.price(settle, y).dirty
    up, dn = pricer.price(settle, y + h).dirty, pricer.price(settle, y - h).dirty
    fd_mod = -(up - dn) / (2 * h * p0)
    fd_conv = (up - 2 * p0 + dn) / (h * h * p0)
    assert abs(r.modified_duration - fd_mod) < D("1e-10")
    assert abs(r.convexity - fd_conv) < D("1e-4")
    assert abs(r.dv01 - r.modified_duration * p0 / D(10000)) < D("1e-25")
    assert r.yield_elasticity == -r.modified_duration * y


def test_macaulay_duration_of_zero_is_its_maturity():
    s = bond(frequency=Frequency.ZERO, coupon_rate=D(0), day_count=DayCount.ACT_365F,
             issue_date=date(2024, 1, 1), maturity_date=date(2029, 1, 1))
    r = BondPricer(s, CAL).risk(date(2024, 1, 1), D("0.07"))
    assert abs(r.macaulay_duration - D(1827) / D(365)) < D("1e-25")


# --- record date / ex-coupon --------------------------------------------------------------

def test_ex_coupon_settlement_gets_negative_accrued_and_no_coupon():
    pricer = BondPricer(bond(coupon_rate=D("0.08"), ex_coupon_days=15), CAL)
    settle = date(2010, 11, 5)  # inside the 15-day record window before 15-Nov
    acc = pricer.accrued(settle)
    assert acc < 0
    assert abs(acc + D(4) * D(10) / D(180)) < D("1e-30")  # 10 (30/360) days belong to the seller
    p = pricer.price(settle, D("0.07"))
    cum = BondPricer(bond(coupon_rate=D("0.08")), CAL).price(settle, D("0.07"))
    # the buyer forgoes the 4.0 coupon, discounted by 10 days
    assert p.dirty < cum.dirty
    assert abs((cum.dirty - p.dirty) - D(4) / (D("1.035") ** (D(10) / D(180)))) < D("1e-25")


# --- edge cases (review focus) ------------------------------------------------------------

def test_settlement_one_day_before_maturity_is_finite():
    p = BondPricer(bond(), CAL).price(date(2017, 11, 14), D("0.05"))
    assert D(100) < p.dirty < D("103")


def test_settlement_on_or_after_maturity_rejected():
    pricer = BondPricer(bond(), CAL)
    with pytest.raises(ValidationError):
        pricer.price(date(2017, 11, 15), D("0.05"))
    with pytest.raises(ValidationError):
        pricer.price(date(2006, 1, 1), D("0.05"))


@pytest.mark.parametrize("clean", ["0.5", "1", "999", "5000"])
def test_extreme_prices_converge_or_raise_never_nan(clean):
    pricer = BondPricer(bond(), CAL)
    y = pricer.yield_from_clean(date(2009, 1, 20), D(clean))
    assert y.is_finite()
    assert abs(pricer.price(date(2009, 1, 20), y).clean - D(clean)) < D("1e-15")


@pytest.mark.parametrize("bad", ["0", "-1", "NaN", "Infinity"])
def test_invalid_price_rejected(bad):
    with pytest.raises(ValidationError):
        BondPricer(bond(), CAL).yield_from_clean(date(2009, 1, 20), D(bad))


def test_yield_at_or_below_minus_frequency_rejected():
    with pytest.raises(ValidationError):
        BondPricer(bond(), CAL).price(date(2009, 1, 20), D("-2"))


# --- callable / yield to worst --------------------------------------------------------------

def test_yield_to_worst_picks_call_for_premium_bond():
    s = bond(coupon_rate=D("0.10"), call_schedule=((date(2012, 11, 15), D("101")),))
    pricer = BondPricer(s, CAL)
    settle, clean = date(2010, 1, 15), D("115")
    ytm = pricer.yield_from_clean(settle, clean)
    ytw, when = pricer.yield_to_worst(settle, clean)
    assert ytw < ytm and when == date(2012, 11, 15)


def test_yield_to_worst_skips_a_call_whose_record_window_contains_settlement():
    # Found on an out-of-sample book: a call 2 days after settlement, inside its 15-day record
    # window, was treated as the final redemption and failed the whole bond. The buyer can
    # receive nothing on that call, so it is not a candidate; later calls and maturity are.
    s = bond(coupon_rate=D("0.10"), ex_coupon_days=15,
             call_schedule=((date(2012, 11, 15), D("100")), (date(2014, 11, 15), D("100"))))
    pricer = BondPricer(s, CAL)
    settle, clean = date(2012, 11, 13), D("112")
    ytw, when = pricer.yield_to_worst(settle, clean)
    assert when == date(2014, 11, 15)
    assert ytw < pricer.yield_from_clean(settle, clean)


def test_yield_to_worst_is_maturity_for_discount_bond():
    s = bond(coupon_rate=D("0.03"), call_schedule=((date(2012, 11, 15), D("100")),))
    pricer = BondPricer(s, CAL)
    ytw, when = pricer.yield_to_worst(date(2010, 1, 15), D("85"))
    assert when == date(2017, 11, 15)


# --- settlement money --------------------------------------------------------------------

def test_settlement_amount_rounded_to_paisa_half_even():
    pricer = BondPricer(bond(), CAL)
    amt = pricer.settlement_amount(date(2008, 2, 15), D("0.065"), face_amount=D("10000000"))
    assert amt == amt.quantize(D("0.01"))
    assert abs(amt - pricer.price(date(2008, 2, 15), D("0.065")).dirty * D(100000)) <= D("0.005")


def test_amortising_bond_settlement_scales_by_outstanding():
    s = bond(amortization=((date(2012, 11, 15), D("50")),))
    pricer = BondPricer(s, CAL)
    settle = date(2013, 2, 15)
    acc = pricer.accrued(settle)
    assert acc == D("0.0575") * D(50) * D(90) / D(360)


def test_zero_coupon_with_act_act_icma_uses_annual_notional_periods():
    s = bond(frequency=Frequency.ZERO, coupon_rate=D(0), day_count=DayCount.ACT_ACT_ICMA,
             issue_date=date(2024, 1, 1), maturity_date=date(2029, 1, 1))
    r = BondPricer(s, CAL).risk(date(2024, 1, 1), D("0.07"))
    assert r.macaulay_duration == D(5)  # exactly five annual notional periods
