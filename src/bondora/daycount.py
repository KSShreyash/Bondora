"""Day-count fractions, computed as exact rationals.

Every convention returns a ``fractions.Fraction`` so that downstream Decimal arithmetic
starts from an exact value. Float conversion happens only in the batch engine.
"""

from __future__ import annotations

import calendar as _cal
from datetime import date
from fractions import Fraction

from .calendar import add_months, is_month_end
from .conventions import DayCount, Frequency
from .errors import ValidationError


def _days(a: date, b: date) -> int:
    return (b - a).days


def _is_last_of_feb(d: date) -> bool:
    return d.month == 2 and is_month_end(d)


def _thirty_360(y1: int, m1: int, d1: int, y2: int, m2: int, d2: int) -> Fraction:
    return Fraction(360 * (y2 - y1) + 30 * (m2 - m1) + (d2 - d1), 360)


def _thirty_360_us(a: date, b: date) -> Fraction:
    d1, d2 = a.day, b.day
    if _is_last_of_feb(a) and _is_last_of_feb(b):
        d2 = 30
    if _is_last_of_feb(a):
        d1 = 30
    if d2 == 31 and d1 >= 30:
        d2 = 30
    if d1 == 31:
        d1 = 30
    return _thirty_360(a.year, a.month, d1, b.year, b.month, d2)


def _thirty_e_360(a: date, b: date) -> Fraction:
    return _thirty_360(a.year, a.month, min(a.day, 30), b.year, b.month, min(b.day, 30))


def _thirty_e_360_isda(a: date, b: date, maturity: date | None) -> Fraction:
    d1 = 30 if is_month_end(a) else a.day
    d2 = b.day
    if is_month_end(b) and not (b == maturity and b.month == 2):
        d2 = 30
    return _thirty_360(a.year, a.month, d1, b.year, b.month, d2)


def _act_act_isda(a: date, b: date) -> Fraction:
    total = Fraction(0)
    cursor = a
    while cursor.year < b.year:
        year_end = date(cursor.year + 1, 1, 1)
        total += Fraction(_days(cursor, year_end), 366 if _cal.isleap(cursor.year) else 365)
        cursor = year_end
    return total + Fraction(_days(cursor, b), 366 if _cal.isleap(cursor.year) else 365)


def _contains_feb29(a: date, b: date) -> bool:
    """True if 29-Feb lies in the half-open interval (a, b]."""
    for y in range(a.year, b.year + 1):
        if _cal.isleap(y) and a < date(y, 2, 29) <= b:
            return True
    return False


def _act_365l(a: date, b: date, freq: Frequency | None) -> Fraction:
    if freq is Frequency.ANNUAL:
        denom = 366 if _contains_feb29(a, b) else 365
    else:
        denom = 366 if _cal.isleap(b.year) else 365
    return Fraction(_days(a, b), denom)


def _act_act_icma(a: date, b: date, ref_end: date | None, freq: Frequency | None, eom: bool,
                  anchor: date | None) -> Fraction:
    """ICMA rule 251. Walk notional coupon periods back from ``ref_end`` (the regular
    period end the accrual belongs to); each piece contributes days / (f * notional days).
    This handles regular periods and short and long stubs with a single rule.

    Notional dates come from the same maturity-anchored grid the schedule uses
    (``anchor``), so month-end clamping (e.g. 31-Jan -> 29-Feb) does not create false stubs.
    """
    if ref_end is None or freq is None or freq is Frequency.ZERO:
        raise ValidationError("ACT/ACT ICMA needs a reference period end and a coupon frequency")
    if a == b:
        return Fraction(0)
    f, months = int(freq), freq.months
    anchor = anchor or ref_end
    k = 0  # locate ref_end on the anchor grid
    while add_months(anchor, -k * months, eom) > ref_end:
        k += 1
    if add_months(anchor, -k * months, eom) != ref_end:  # off-grid: anchor on ref_end itself
        anchor, k = ref_end, 0
    total = Fraction(0)
    while True:
        n_end = add_months(anchor, -k * months, eom)
        n_start = add_months(anchor, -(k + 1) * months, eom)
        lo, hi = max(a, n_start), min(b, n_end)
        if hi > lo:
            total += Fraction(_days(lo, hi), f * _days(n_start, n_end))
        if n_start <= a:
            break
        k += 1
    return total


def year_fraction(
    start: date,
    end: date,
    dc: DayCount,
    *,
    ref_end: date | None = None,
    freq: Frequency | None = None,
    maturity: date | None = None,
    eom: bool = False,
    anchor: date | None = None,
) -> Fraction:
    """Exact year fraction between ``start`` and ``end`` under ``dc``.

    ``ref_end``/``freq``/``eom`` are used by ACT/ACT ICMA (and ``freq`` by ACT/365L);
    ``maturity`` by 30E/360 ISDA; ``anchor`` is the date the coupon grid rolls from (maturity).
    """
    if end < start:
        raise ValidationError(f"day count end {end} precedes start {start}")
    if dc is DayCount.ACT_ACT_ICMA:
        return _act_act_icma(start, end, ref_end, freq, eom, anchor)
    if start == end:
        return Fraction(0)
    if dc is DayCount.ACT_365F:
        return Fraction(_days(start, end), 365)
    if dc is DayCount.ACT_360:
        return Fraction(_days(start, end), 360)
    if dc is DayCount.ACT_364:
        return Fraction(_days(start, end), 364)
    if dc is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(start, end)
    if dc is DayCount.ACT_365L:
        return _act_365l(start, end, freq)
    if dc is DayCount.THIRTY_360_US:
        return _thirty_360_us(start, end)
    if dc is DayCount.THIRTY_E_360:
        return _thirty_e_360(start, end)
    if dc is DayCount.THIRTY_E_360_ISDA:
        return _thirty_e_360_isda(start, end, maturity)
    raise ValidationError(f"unsupported day count {dc!r}")
