"""Hypothesis strategies shared by the property-based suites."""

from datetime import date, timedelta
from decimal import Decimal as D

from hypothesis import strategies as st

from bondora.conventions import BDC, DayCount, Frequency, YieldConvention
from bondora.instruments import BondSpec

COUPON_FREQS = [Frequency.ANNUAL, Frequency.SEMI_ANNUAL, Frequency.QUARTERLY, Frequency.MONTHLY]


@st.composite
def bond_specs(draw, day_counts=tuple(DayCount), conventions=tuple(YieldConvention), allow_zero=True):
    issue = draw(st.dates(min_value=date(2000, 1, 1), max_value=date(2040, 1, 1)))
    freq = draw(st.sampled_from(COUPON_FREQS + ([Frequency.ZERO] if allow_zero else [])))
    years = draw(st.integers(1, 30))
    maturity = issue + timedelta(days=365 * years + draw(st.integers(0, 360)))
    rate = D(0) if freq is Frequency.ZERO else D(draw(st.integers(0, 2000))) / D(10000)
    return BondSpec(
        bond_id=f"H{draw(st.integers(0, 10**6))}", issue_date=issue, maturity_date=maturity,
        coupon_rate=rate, frequency=freq, day_count=draw(st.sampled_from(day_counts)),
        eom=draw(st.booleans()), bdc=draw(st.sampled_from(list(BDC))),
        yield_convention=draw(st.sampled_from(conventions)),
        ex_coupon_days=draw(st.sampled_from([0, 0, 15])),
        redemption=D(draw(st.sampled_from([100, 100, 101, 105]))),
    )


@st.composite
def settlement_for(draw, spec: BondSpec):
    span = (spec.maturity_date - spec.issue_date).days
    return spec.issue_date + timedelta(days=draw(st.integers(0, span - 2)))


yields = st.integers(-150, 3000).map(lambda bp: D(bp) / D(10000))
