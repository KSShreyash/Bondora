"""Hypothesis strategies shared by the property-based suites.

Term sheets are drawn across every feature the engine supports, not just bullets: long and
short front stubs, amortisation, step-ups, calls, premium redemption, record dates, the
SEBI maturity-holiday rule, all business-day conventions and a calendar with holidays.
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

from hypothesis import strategies as st

from bondora.calendar import HolidayCalendar, add_months
from bondora.cashflows import build_cashflows
from bondora.conventions import BDC, DayCount, Frequency, YieldConvention
from bondora.instruments import BondSpec
from bondora.schedule import unadjusted_dates

COUPON_FREQS = [Frequency.ANNUAL, Frequency.SEMI_ANNUAL, Frequency.QUARTERLY, Frequency.MONTHLY]

# Weekends plus fixed national holidays, so business-day rolls are exercised.
CAL = HolidayCalendar([date(y, m, d) for y in range(1995, 2090) for m, d in ((1, 26), (8, 15), (10, 2), (12, 25))],
                      name="fuzz")


@st.composite
def bond_specs(draw, day_counts=tuple(DayCount), conventions=tuple(YieldConvention), allow_zero=True,
               enrich=True):
    issue = draw(st.dates(min_value=date(2000, 1, 1), max_value=date(2040, 1, 1)))
    freq = draw(st.sampled_from(COUPON_FREQS + ([Frequency.ZERO] if allow_zero else [])))
    years = draw(st.integers(1, 30))
    maturity = issue + timedelta(days=365 * years + draw(st.integers(0, 360)))
    rate = D(0) if freq is Frequency.ZERO else D(draw(st.integers(0, 2000))) / D(10000)
    base = BondSpec(
        bond_id=f"H{draw(st.integers(0, 10**6))}", issue_date=issue, maturity_date=maturity,
        coupon_rate=rate, frequency=freq, day_count=draw(st.sampled_from(day_counts)),
        eom=draw(st.booleans()), bdc=draw(st.sampled_from(list(BDC))),
        yield_convention=draw(st.sampled_from(conventions)),
        ex_coupon_days=0 if freq is Frequency.MONTHLY else draw(st.sampled_from([0, 0, 15])),
        redemption=D(draw(st.sampled_from([100, 100, 101, 105]))),
        sebi_holiday_rule=draw(st.booleans()),
    )
    if not enrich or freq is Frequency.ZERO:
        return base
    grid = unadjusted_dates(base)[1:-1]
    changes = {}
    if grid and draw(st.booleans()):  # long or short first stub via first_coupon_date
        fcd = draw(st.sampled_from(grid[: min(3, len(grid))]))
        if fcd > issue + timedelta(days=5):
            changes["first_coupon_date"] = fcd
            changes["issue_date"] = issue - timedelta(days=draw(st.integers(0, 200)))
    later = [d for d in grid if d > changes.get("first_coupon_date", issue)]
    if len(later) >= 2 and draw(st.booleans()):
        picks = sorted(set(draw(st.lists(st.sampled_from(later), min_size=1, max_size=3))))
        changes["amortization"] = tuple((d, D(draw(st.sampled_from([10, 20, 25])))) for d in picks)
    if later and draw(st.booleans()):
        changes["step_ups"] = ((draw(st.sampled_from(later)), rate + D("0.005")),)
    if later and draw(st.booleans()):
        changes["call_schedule"] = ((draw(st.sampled_from(later)), D(draw(st.sampled_from([100, 101, 102])))),)
    return replace(base, **changes) if changes else base


@st.composite
def settlement_for(draw, spec: BondSpec, cal: HolidayCalendar = CAL):
    """Any calendar day (weekends included) on which the bond can still be traded."""
    last = build_cashflows(spec, cal)[-1]
    upper = min(last.accrual_end, last.pay_date) - timedelta(days=1)
    if spec.ex_coupon_days:
        upper = min(upper, last.ex_date - timedelta(days=1))
    span = (upper - spec.issue_date).days
    return spec.issue_date + timedelta(days=draw(st.integers(0, max(span, 0))))


yields = st.integers(-150, 3000).map(lambda bp: D(bp) / D(10000))
