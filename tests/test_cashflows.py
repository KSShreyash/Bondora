from fractions import Fraction
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from hypothesis import given, settings, strategies as st

from bondora.calendar import HolidayCalendar
from bondora.cashflows import build_cashflows
from bondora.conventions import DayCount, Frequency
from bondora.errors import ValidationError
from bondora.instruments import BondSpec

CAL = HolidayCalendar()


def spec(**kw) -> BondSpec:
    base = dict(
        bond_id="T", issue_date=date(2024, 6, 15), maturity_date=date(2029, 6, 15),
        coupon_rate=D("0.08"), frequency=Frequency.SEMI_ANNUAL, day_count=DayCount.THIRTY_360_US,
    )
    base.update(kw)
    return BondSpec(**base)


def test_bullet_bond_coupons_and_redemption():
    flows = build_cashflows(spec(), CAL)
    assert len(flows) == 10
    assert all(f.coupon == D("4") for f in flows)
    assert [f.principal for f in flows] == [D(0)] * 9 + [D(100)]


def test_amortisation_repays_full_face_and_reduces_coupon_notional():
    s = spec(amortization=((date(2026, 6, 15), D("25")), (date(2027, 6, 15), D("25"))))
    flows = build_cashflows(s, CAL)
    assert sum(f.notional_repaid for f in flows) == D(100)
    after = next(f for f in flows if f.accrual_start == date(2026, 6, 15))
    assert after.notional == D(75)
    assert after.coupon == D("3")  # 75 * 8% / 2


def test_premium_redemption_applies_to_final_notional():
    flows = build_cashflows(spec(redemption=D("102")), CAL)
    assert flows[-1].principal == D("102")
    assert flows[-1].notional_repaid == D(100)


def test_step_up_rate_applies_from_effective_date():
    flows = build_cashflows(spec(step_ups=((date(2027, 6, 15), D("0.10")),)), CAL)
    before = next(f for f in flows if f.accrual_start == date(2026, 12, 15))
    after = next(f for f in flows if f.accrual_start == date(2027, 6, 15))
    assert before.rate == D("0.08") and after.rate == D("0.10")
    assert after.coupon == D("5")


def test_zero_coupon_single_redemption():
    flows = build_cashflows(spec(frequency=Frequency.ZERO, coupon_rate=D(0)), CAL)
    assert len(flows) == 1 and flows[0].coupon == 0 and flows[0].principal == D(100)


def test_short_stub_coupon_is_pro_rata():
    flows = build_cashflows(spec(issue_date=date(2024, 3, 15)), CAL)
    assert flows[0].coupon == D("2")  # 3 of 6 months at 30/360


def test_ex_coupon_date_recorded():
    flows = build_cashflows(spec(ex_coupon_days=15), CAL)
    assert flows[0].ex_date == date(2024, 12, 15) - timedelta(days=15)


@pytest.mark.parametrize("bad", [
    dict(maturity_date=date(2024, 6, 15)),
    dict(maturity_date=date(2024, 1, 1)),
    dict(coupon_rate=D("-0.01")),
    dict(coupon_rate=D("NaN")),
    dict(coupon_rate=D("1.5")),
    dict(frequency=Frequency.ZERO, coupon_rate=D("0.05")),
    dict(face=D(0)),
    dict(redemption=D("-1")),
    dict(amortization=((date(2026, 6, 15), D("100")),)),
    dict(amortization=((date(2026, 6, 20), D("10")),)),
    dict(call_schedule=((date(2026, 6, 20), D("101")),)),
    dict(ex_coupon_days=-1),
    dict(maturity_date=date(2150, 6, 15)),
    dict(step_ups=((date(2030, 1, 1), D("0.09")),)),
])
def test_invalid_term_sheets_rejected(bad):
    with pytest.raises(ValidationError):
        build_cashflows(spec(**bad), CAL)


# --- property-based invariants -------------------------------------------------------

@st.composite
def random_specs(draw):
    issue = draw(st.dates(min_value=date(2000, 1, 1), max_value=date(2040, 1, 1)))
    freq = draw(st.sampled_from([Frequency.ANNUAL, Frequency.SEMI_ANNUAL, Frequency.QUARTERLY, Frequency.MONTHLY]))
    years = draw(st.integers(1, 40))
    extra_days = draw(st.integers(0, 360))
    maturity = issue + timedelta(days=365 * years + extra_days)
    dc = draw(st.sampled_from(list(DayCount)))
    rate = D(draw(st.integers(0, 2000))) / D(10000)
    return BondSpec(bond_id="P", issue_date=issue, maturity_date=maturity, coupon_rate=rate,
                    frequency=freq, day_count=dc, eom=draw(st.booleans()))


@settings(max_examples=150, deadline=None)
@given(s=random_specs())
def test_cashflow_invariants_hold_for_arbitrary_term_sheets(s):
    flows = build_cashflows(s, CAL)
    assert sum(f.notional_repaid for f in flows) == D(100)
    assert all(f.coupon >= 0 and f.principal >= 0 for f in flows)
    assert all(a.accrual_end == b.accrual_start for a, b in zip(flows, flows[1:]))
    assert flows[0].accrual_start == s.issue_date and flows[-1].accrual_end == s.maturity_date
    assert all(a.pay_date <= b.pay_date for a, b in zip(flows, flows[1:]))
    for f in flows[1:]:  # stubs only occur in the first period
        days = (f.accrual_end - f.accrual_start).days
        if s.day_count is DayCount.ACT_ACT_ICMA:
            # ICMA: every regular period is exactly 1/f of a year
            assert f.accrual_fraction == Fraction(1, int(s.frequency))
        else:
            # every other convention stays within actual-days bounds (30/360 may move a
            # month-end by up to 3 days)
            assert Fraction(max(days - 3, 0), 366) <= f.accrual_fraction <= Fraction(days + 3, 360)
