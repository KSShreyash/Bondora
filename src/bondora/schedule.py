"""Coupon schedule generation.

Dates roll backward from maturity (the market standard), always re-anchored on maturity
so month-length clamping never drifts. A front stub is short by default; a supplied
``first_coupon_date`` produces a long or short first period ending exactly on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .calendar import HolidayCalendar, add_months
from .conventions import BDC, Frequency
from .errors import ValidationError
from .instruments import BondSpec


@dataclass(frozen=True)
class Period:
    start: date      # unadjusted accrual start
    end: date        # unadjusted accrual end (SEBI rule may move the final one)
    pay_date: date   # business-day adjusted payment date
    ref_end: date    # regular period end used for ACT/ACT ICMA notional periods
    regular: bool    # False for stub periods


def unadjusted_dates(spec: BondSpec) -> list[date]:
    """Unadjusted schedule dates [issue, c1, ..., maturity] in increasing order."""
    if spec.frequency is Frequency.ZERO:
        return [spec.issue_date, spec.maturity_date]
    months = spec.frequency.months
    stop = spec.first_coupon_date or spec.issue_date
    dates = [spec.maturity_date]
    k = 1
    while True:
        d = add_months(spec.maturity_date, -k * months, spec.eom)
        if d < stop:
            if spec.first_coupon_date is not None and dates[-1] != spec.first_coupon_date:
                raise ValidationError(
                    f"{spec.bond_id}: first_coupon_date {spec.first_coupon_date} is not on the "
                    f"{months}-month roll from maturity")
            break
        if d == stop and spec.first_coupon_date is None:
            break  # issue date is itself on the grid: no stub
        dates.append(d)
        if d == stop:
            break
        k += 1
    if dates[-1] != spec.issue_date:
        dates.append(spec.issue_date)
    return dates[::-1]


def generate_schedule(spec: BondSpec, cal: HolidayCalendar) -> list[Period]:
    dates = unadjusted_dates(spec)
    months = None if spec.frequency is Frequency.ZERO else spec.frequency.months
    periods: list[Period] = []
    for i, (start, end) in enumerate(zip(dates, dates[1:])):
        regular = months is not None and add_months(end, -months, spec.eom) == start
        pay = cal.adjust(end, spec.bdc)
        is_last = i == len(dates) - 2
        if is_last and spec.sebi_holiday_rule and not cal.is_business_day(end):
            pay = cal.adjust(end, BDC.PRECEDING)
            end = pay
        periods.append(Period(start=start, end=end, pay_date=pay, ref_end=dates[i + 1], regular=regular))
    return periods
