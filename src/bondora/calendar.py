"""Business-day calendars and calendar-date arithmetic."""

from __future__ import annotations

import calendar as _cal
from datetime import date, timedelta
from typing import Iterable

from .conventions import BDC


def is_month_end(d: date) -> bool:
    return d.day == _cal.monthrange(d.year, d.month)[1]


def add_months(d: date, months: int, eom: bool) -> date:
    """Shift ``d`` by whole months, clamping to the last valid day of the target month.

    With ``eom=True`` a date that is a month end stays a month end (ICMA end-of-month rule).
    """
    total = d.year * 12 + (d.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    last = _cal.monthrange(year, month)[1]
    if eom and is_month_end(d):
        return date(year, month, last)
    return date(year, month, min(d.day, last))


class HolidayCalendar:
    """A set of non-business days: weekends plus an explicit holiday list.

    Holidays are data, not code, so any exchange calendar can be loaded at runtime.
    """

    def __init__(self, holidays: Iterable[date] = (), weekend: Iterable[int] = (5, 6), name: str = "custom"):
        self.weekend = frozenset(weekend)
        if len(self.weekend) >= 7:
            raise ValueError("a calendar must have at least one working weekday")
        self.holidays = frozenset(holidays)
        self.name = name

    def is_business_day(self, d: date) -> bool:
        return d.weekday() not in self.weekend and d not in self.holidays

    def _roll(self, d: date, step: int) -> date:
        while not self.is_business_day(d):
            d += timedelta(days=step)
        return d

    def adjust(self, d: date, bdc: BDC) -> date:
        if bdc is BDC.UNADJUSTED or self.is_business_day(d):
            return d
        if bdc is BDC.FOLLOWING:
            return self._roll(d, 1)
        if bdc is BDC.PRECEDING:
            return self._roll(d, -1)
        if bdc is BDC.MODIFIED_FOLLOWING:
            nxt = self._roll(d, 1)
            return nxt if nxt.month == d.month else self._roll(d, -1)
        raise ValueError(f"unsupported business-day convention {bdc!r}")

    def add_business_days(self, d: date, n: int) -> date:
        step = 1 if n >= 0 else -1
        remaining = abs(n)
        while remaining:
            d += timedelta(days=step)
            if self.is_business_day(d):
                remaining -= 1
        return d

    def __repr__(self) -> str:
        return f"HolidayCalendar(name={self.name!r}, holidays={len(self.holidays)})"


WEEKENDS_ONLY = HolidayCalendar(name="weekends")
