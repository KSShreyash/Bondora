from datetime import date

import pytest

from bondora.calendar import HolidayCalendar, add_months
from bondora.conventions import BDC


@pytest.fixture
def cal() -> HolidayCalendar:
    # 26-Jan-2026 is a Monday holiday (Republic Day).
    return HolidayCalendar(holidays=[date(2026, 1, 26)])


def test_weekend_is_not_business_day(cal):
    assert not cal.is_business_day(date(2026, 1, 24))  # Saturday
    assert not cal.is_business_day(date(2026, 1, 25))  # Sunday
    assert cal.is_business_day(date(2026, 1, 27))


def test_following_skips_weekend_and_holiday(cal):
    assert cal.adjust(date(2026, 1, 24), BDC.FOLLOWING) == date(2026, 1, 27)


def test_preceding_rolls_back(cal):
    assert cal.adjust(date(2026, 1, 26), BDC.PRECEDING) == date(2026, 1, 23)


def test_modified_following_does_not_cross_month_end():
    cal = HolidayCalendar()
    # 31-Jan-2026 is a Saturday; FOLLOWING would give 2-Feb, MF must roll back to 30-Jan.
    assert cal.adjust(date(2026, 1, 31), BDC.FOLLOWING) == date(2026, 2, 2)
    assert cal.adjust(date(2026, 1, 31), BDC.MODIFIED_FOLLOWING) == date(2026, 1, 30)


def test_unadjusted_returns_same_date(cal):
    assert cal.adjust(date(2026, 1, 24), BDC.UNADJUSTED) == date(2026, 1, 24)


def test_add_business_days(cal):
    assert cal.add_business_days(date(2026, 1, 23), 1) == date(2026, 1, 27)
    assert cal.add_business_days(date(2026, 1, 27), -1) == date(2026, 1, 23)


def test_add_months_clamps_to_month_end():
    assert add_months(date(2023, 1, 31), 1, eom=False) == date(2023, 2, 28)
    assert add_months(date(2024, 1, 31), 1, eom=False) == date(2024, 2, 29)


def test_add_months_eom_rule_sticks_to_month_end():
    assert add_months(date(2024, 4, 30), 1, eom=True) == date(2024, 5, 31)
    assert add_months(date(2024, 4, 30), 1, eom=False) == date(2024, 5, 30)
    assert add_months(date(2024, 2, 29), -6, eom=True) == date(2023, 8, 31)


def test_calendar_rejects_empty_weekend_spec_only_when_all_days_off():
    with pytest.raises(ValueError):
        HolidayCalendar(weekend=(0, 1, 2, 3, 4, 5, 6))
