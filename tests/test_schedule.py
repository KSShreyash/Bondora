from datetime import date
from decimal import Decimal as D

import pytest

from bondora.calendar import HolidayCalendar
from bondora.conventions import BDC, DayCount, Frequency
from bondora.errors import ValidationError
from bondora.instruments import BondSpec
from bondora.schedule import generate_schedule

CAL = HolidayCalendar()


def spec(**kw) -> BondSpec:
    base = dict(
        bond_id="T", issue_date=date(2024, 6, 15), maturity_date=date(2029, 6, 15),
        coupon_rate=D("0.07"), frequency=Frequency.SEMI_ANNUAL, day_count=DayCount.THIRTY_360_US,
    )
    base.update(kw)
    return BondSpec(**base)


def test_regular_schedule_has_expected_periods():
    periods = generate_schedule(spec(), CAL)
    assert len(periods) == 10
    assert periods[0].start == date(2024, 6, 15)
    assert periods[-1].end == date(2029, 6, 15)
    assert all(p.start < p.end for p in periods)
    assert all(a.end == b.start for a, b in zip(periods, periods[1:]))


def test_short_front_stub_is_generated_backward_from_maturity():
    periods = generate_schedule(spec(issue_date=date(2024, 3, 10)), CAL)
    assert (periods[0].start, periods[0].end) == (date(2024, 3, 10), date(2024, 6, 15))
    assert periods[1].start == date(2024, 6, 15)


def test_long_front_stub_via_first_coupon_date():
    periods = generate_schedule(spec(issue_date=date(2024, 3, 10), first_coupon_date=date(2024, 12, 15)), CAL)
    assert (periods[0].start, periods[0].end) == (date(2024, 3, 10), date(2024, 12, 15))
    assert len(periods) == 10


def test_first_coupon_date_off_the_roll_grid_is_rejected():
    with pytest.raises(ValidationError):
        generate_schedule(spec(issue_date=date(2024, 3, 10), first_coupon_date=date(2024, 12, 20)), CAL)


def test_end_of_month_rule_keeps_month_ends_including_leap_february():
    periods = generate_schedule(
        spec(issue_date=date(2027, 8, 31), maturity_date=date(2030, 8, 31), eom=True), CAL)
    ends = [p.end for p in periods]
    assert date(2028, 2, 29) in ends
    assert date(2030, 2, 28) in ends
    assert all(e.day in (28, 29, 31) for e in ends)


def test_pay_dates_adjusted_but_accrual_dates_unadjusted():
    # 15-Jun-2025 is a Sunday.
    periods = generate_schedule(spec(bdc=BDC.FOLLOWING), CAL)
    p = next(p for p in periods if p.end == date(2025, 6, 15))
    assert p.pay_date == date(2025, 6, 16)
    assert p.end == date(2025, 6, 15)


def test_sebi_rule_pays_maturity_on_previous_business_day_with_interest_to_it():
    # Maturity 15-Jun-2025 is a Sunday: redemption on Friday 13-Jun, accrual ends there too.
    s = spec(issue_date=date(2023, 6, 15), maturity_date=date(2025, 6, 15), sebi_holiday_rule=True)
    last = generate_schedule(s, CAL)[-1]
    assert last.pay_date == date(2025, 6, 13)
    assert last.end == date(2025, 6, 13)


def test_zero_coupon_has_single_period():
    periods = generate_schedule(spec(frequency=Frequency.ZERO, coupon_rate=D(0)), CAL)
    assert len(periods) == 1
    assert periods[0].start == date(2024, 6, 15) and periods[0].end == date(2029, 6, 15)
