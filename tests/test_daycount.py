"""Day-count tests. Expected values are exact rationals derived by hand from the
ISDA 2006 definitions / ICMA rule 251, never copied from the implementation."""

from datetime import date, timedelta
from fractions import Fraction as F

import pytest
from hypothesis import given, strategies as st

from bondora.conventions import DayCount as DC, Frequency
from bondora.daycount import year_fraction
from bondora.errors import ValidationError


def test_act_365f():
    assert year_fraction(date(2024, 1, 1), date(2024, 7, 1), DC.ACT_365F) == F(182, 365)


def test_act_360_and_act_364():
    assert year_fraction(date(2024, 1, 1), date(2024, 7, 1), DC.ACT_360) == F(182, 360)
    assert year_fraction(date(2024, 1, 1), date(2024, 7, 1), DC.ACT_364) == F(182, 364)


def test_act_act_isda_splits_across_leap_year():
    # 61 days in 2003 (non-leap) and 121 days in 2004 (leap).
    got = year_fraction(date(2003, 11, 1), date(2004, 5, 1), DC.ACT_ACT_ISDA)
    assert got == F(61, 365) + F(121, 366)


def test_act_act_icma_regular_period_is_exactly_one_over_frequency():
    got = year_fraction(date(2003, 11, 1), date(2004, 5, 1), DC.ACT_ACT_ICMA,
                        ref_end=date(2004, 5, 1), freq=Frequency.SEMI_ANNUAL)
    assert got == F(1, 2)


def test_act_act_icma_short_first_period():
    # Annual bond, short stub 1-Feb-1999 .. 1-Jul-1999; notional period has 365 days.
    got = year_fraction(date(1999, 2, 1), date(1999, 7, 1), DC.ACT_ACT_ICMA,
                        ref_end=date(1999, 7, 1), freq=Frequency.ANNUAL)
    assert got == F(150, 365)


def test_act_act_icma_long_first_period_spans_two_notional_periods():
    # Semi-annual, long stub 15-Aug-2002 .. 15-Jul-2003:
    # full notional 15-Jan-2003..15-Jul-2003 -> 1/2, plus 153 of 184 days of the prior one.
    got = year_fraction(date(2002, 8, 15), date(2003, 7, 15), DC.ACT_ACT_ICMA,
                        ref_end=date(2003, 7, 15), freq=Frequency.SEMI_ANNUAL)
    assert got == F(1, 2) + F(153, 2 * 184)


def test_act_act_icma_notional_periods_follow_the_maturity_anchored_grid():
    # Monthly bond maturing 31-Dec-2000 without EOM: the grid has 31-Jan and 29-Feb(clamped),
    # so 31-Jan..29-Feb is a full regular period (1/12), not a stub measured from 29-Jan.
    got = year_fraction(date(2000, 1, 31), date(2000, 2, 29), DC.ACT_ACT_ICMA,
                        ref_end=date(2000, 2, 29), freq=Frequency.MONTHLY, anchor=date(2000, 12, 31))
    assert got == F(1, 12)


def test_act_act_icma_requires_reference_period():
    with pytest.raises(ValidationError):
        year_fraction(date(2024, 1, 1), date(2024, 7, 1), DC.ACT_ACT_ICMA)


def test_thirty_360_us_february_month_end_rules():
    # D1 = last day of Feb -> 30; D2 = 31 with D1 >= 30 -> 30.
    assert year_fraction(date(2024, 2, 29), date(2024, 8, 31), DC.THIRTY_360_US) == F(180, 360)


def test_thirty_e_360_only_clamps_31st():
    assert year_fraction(date(2024, 2, 29), date(2024, 8, 31), DC.THIRTY_E_360) == F(181, 360)


def test_thirty_e_360_isda_month_end_and_maturity_exception():
    assert year_fraction(date(2024, 2, 29), date(2024, 8, 31), DC.THIRTY_E_360_ISDA) == F(180, 360)
    # End of February that is the maturity date is NOT moved to 30.
    assert year_fraction(date(2024, 8, 31), date(2025, 2, 28), DC.THIRTY_E_360_ISDA,
                         maturity=date(2025, 2, 28)) == F(178, 360)
    assert year_fraction(date(2024, 8, 31), date(2025, 2, 28), DC.THIRTY_E_360_ISDA) == F(180, 360)


def test_act_365l_uses_366_when_period_end_is_in_leap_year():
    got = year_fraction(date(2023, 11, 15), date(2024, 5, 15), DC.ACT_365L, freq=Frequency.SEMI_ANNUAL)
    assert got == F(182, 366)


def test_act_365l_annual_uses_366_if_feb29_inside_period():
    got = year_fraction(date(2023, 5, 15), date(2024, 5, 15), DC.ACT_365L, freq=Frequency.ANNUAL)
    assert got == F(1)


@pytest.mark.parametrize("dc", list(DC))
def test_zero_length_period_is_zero(dc):
    d = date(2025, 3, 15)
    assert year_fraction(d, d, dc, ref_end=d, freq=Frequency.SEMI_ANNUAL) == 0


@pytest.mark.parametrize("dc", list(DC))
def test_reversed_dates_rejected(dc):
    with pytest.raises(ValidationError):
        year_fraction(date(2025, 3, 15), date(2025, 3, 14), dc, ref_end=date(2025, 9, 15),
                      freq=Frequency.SEMI_ANNUAL)


dates = st.dates(min_value=date(1990, 1, 1), max_value=date(2080, 12, 31))


@given(a=dates, gap1=st.integers(0, 4000), gap2=st.integers(0, 4000))
@pytest.mark.parametrize("dc", [DC.ACT_365F, DC.ACT_360, DC.ACT_ACT_ISDA])
def test_actual_conventions_are_additive(dc, a, gap1, gap2):
    b = a + timedelta(days=gap1)
    c = b + timedelta(days=gap2)
    assert year_fraction(a, c, dc) == year_fraction(a, b, dc) + year_fraction(b, c, dc)


@given(a=dates, gap=st.integers(0, 20000))
@pytest.mark.parametrize("dc", [d for d in DC if d is not DC.ACT_ACT_ICMA])
def test_fractions_are_non_negative_and_bounded(dc, a, gap):
    b = a + timedelta(days=gap)
    yf = year_fraction(a, b, dc, freq=Frequency.ANNUAL)
    assert 0 <= yf <= F(gap + 2, 360)
