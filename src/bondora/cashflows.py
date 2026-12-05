"""Cash-flow construction in exact decimal arithmetic (per 100 of original face)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction

from .calendar import HolidayCalendar
from .conventions import DayCount, Frequency
from .daycount import year_fraction
from .errors import ValidationError
from .instruments import HUNDRED, BondSpec
from .precision import PREC, frac_to_dec, pinned
from .schedule import Period, generate_schedule, unadjusted_dates


@dataclass(frozen=True)
class CashFlow:
    accrual_start: date
    accrual_end: date
    pay_date: date
    ref_end: date
    ex_date: date
    rate: Decimal
    notional: Decimal          # outstanding notional during the accrual period
    accrual_fraction: Fraction
    coupon: Decimal
    notional_repaid: Decimal   # notional retired on this date
    principal: Decimal         # cash paid for the retired notional (premium-aware)

    @property
    @pinned
    def amount(self) -> Decimal:
        return self.coupon + self.principal


def period_fraction(spec: BondSpec, start: date, end: date, ref_end: date) -> Fraction:
    # zero-coupon bonds have no coupon period: ICMA then measures in annual notional periods
    freq = Frequency.ANNUAL if spec.frequency is Frequency.ZERO else spec.frequency
    return year_fraction(start, end, spec.day_count, ref_end=ref_end, freq=freq,
                         maturity=spec.maturity_date, eom=spec.eom,
                         anchor=spec.maturity_date)


THIRTY_360 = frozenset({DayCount.THIRTY_360_US, DayCount.THIRTY_E_360, DayCount.THIRTY_E_360_ISDA})


def is_thirty_360(dc: DayCount) -> bool:
    return dc in THIRTY_360


def coupon_fraction(spec: BondSpec, p: Period) -> Fraction:
    """Accrual fraction that sets a period's coupon. Regular 30/360 periods pay exactly
    rate/f (Excel PRICE, US and Indian G-Sec practice): month-end clamping must not turn a
    31-Aug to 28-Feb period into 178/360. Stubs and actual conventions use the day count."""
    if p.regular and is_thirty_360(spec.day_count):
        return Fraction(1, int(spec.frequency))
    return period_fraction(spec, p.start, p.end, p.ref_end)


def _check_on_schedule(spec: BondSpec, what: str, dates: list[date]) -> None:
    grid = set(unadjusted_dates(spec)[1:-1])
    for d in dates:
        if d not in grid:
            raise ValidationError(f"{spec.bond_id}: {what} date {d} is not a coupon date")


@pinned
def build_cashflows(spec: BondSpec, cal: HolidayCalendar) -> list[CashFlow]:
    _check_on_schedule(spec, "amortisation", [d for d, _ in spec.amortization])
    _check_on_schedule(spec, "call", [d for d, _ in spec.call_schedule])
    amort = dict(spec.amortization)
    periods: list[Period] = generate_schedule(spec, cal)
    if spec.ex_coupon_days:
        regular = [p for p in periods if p.regular] or periods
        shortest = min((p.end - p.start).days for p in regular)
        if spec.ex_coupon_days >= shortest:
            raise ValidationError(f"{spec.bond_id}: record-date window ({spec.ex_coupon_days} days) must be "
                                  f"shorter than a coupon period ({shortest} days)")
    flows: list[CashFlow] = []
    outstanding = HUNDRED
    with localcontext() as ctx:
        ctx.prec = PREC
        for i, p in enumerate(periods):
            last = i == len(periods) - 1
            rate = spec.rate_at(p.start)
            frac = coupon_fraction(spec, p)
            coupon = outstanding * rate * frac_to_dec(frac)
            if last:
                repaid = outstanding
                principal = outstanding * spec.redemption / HUNDRED
            else:
                repaid = amort.get(p.ref_end, Decimal(0))
                principal = repaid
            flows.append(CashFlow(
                accrual_start=p.start, accrual_end=p.end, pay_date=p.pay_date, ref_end=p.ref_end,
                ex_date=p.ref_end - timedelta(days=spec.ex_coupon_days), rate=rate,
                notional=outstanding, accrual_fraction=frac, coupon=coupon,
                notional_repaid=repaid, principal=principal,
            ))
            outstanding -= repaid
    return flows
