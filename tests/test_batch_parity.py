"""The vectorised float64 engine must agree with the exact Decimal engine."""

from datetime import date
from decimal import Decimal as D

import numpy as np
from hypothesis import given, settings, strategies as st

from bondora.batch import CashflowMatrix, batch_price, batch_risk, batch_yield
from bondora.calendar import HolidayCalendar
from bondora.conventions import DayCount, Frequency
from bondora.instruments import BondSpec
from bondora.pricing import BondPricer

from .strategies import bond_specs, settlement_for, yields

from .strategies import CAL  # noqa: E402  (calendar with holidays)
REL_TOL = 1e-10


@st.composite
def portfolios(draw):
    n = draw(st.integers(1, 25))
    rows = []
    for _ in range(n):
        spec = draw(bond_specs())
        settle = draw(settlement_for(spec))
        rows.append((BondPricer(spec, CAL), settle, draw(yields)))
    return rows


@settings(max_examples=40, deadline=None)
@given(rows=portfolios())
def test_batch_prices_match_reference_engine(rows):
    m = CashflowMatrix.from_timelines([p.timeline(s) for p, s, _ in rows])
    ys = np.array([float(y) for _, _, y in rows])
    got = batch_price(m, ys)
    for (pricer, settle, y), g in zip(rows, got):
        ref = float(pricer.price(settle, y).dirty)
        assert abs(g - ref) <= REL_TOL * max(1.0, abs(ref))


@settings(max_examples=40, deadline=None)
@given(rows=portfolios())
def test_batch_yields_match_reference_engine(rows):
    tls = [p.timeline(s) for p, s, _ in rows]
    m = CashflowMatrix.from_timelines(tls)
    dirty = np.array([float(p.price(s, y).dirty) for p, s, y in rows])
    got = batch_yield(m, dirty)
    for (pricer, settle, y), g, tl in zip(rows, got, tls):
        if any(t > 0 for t in tl.times):
            assert abs(g - float(y)) < 1e-10


def test_batch_risk_matches_reference():
    spec = BondSpec(bond_id="R", issue_date=date(2021, 4, 1), maturity_date=date(2036, 4, 1),
                    coupon_rate=D("0.0768"), frequency=Frequency.SEMI_ANNUAL, day_count=DayCount.ACT_ACT_ICMA)
    pricer = BondPricer(spec, CAL)
    settle, y = date(2025, 11, 7), D("0.0731")
    m = CashflowMatrix.from_timelines([pricer.timeline(settle)])
    mac, mod, conv = batch_risk(m, np.array([float(y)]))
    ref = pricer.risk(settle, y)
    assert abs(mac[0] - float(ref.macaulay_duration)) < 1e-11
    assert abs(mod[0] - float(ref.modified_duration)) < 1e-11
    assert abs(conv[0] - float(ref.convexity)) < 1e-9


def test_mixed_lengths_zero_and_thirty_year_in_one_matrix():
    zero = BondSpec(bond_id="Z", issue_date=date(2024, 1, 1), maturity_date=date(2026, 1, 1),
                    coupon_rate=D(0), frequency=Frequency.ZERO, day_count=DayCount.ACT_365F)
    long = BondSpec(bond_id="L", issue_date=date(2024, 1, 1), maturity_date=date(2054, 1, 1),
                    coupon_rate=D("0.071"), frequency=Frequency.MONTHLY, day_count=DayCount.THIRTY_E_360)
    pz, pl = BondPricer(zero, CAL), BondPricer(long, CAL)
    settle = date(2024, 7, 9)
    m = CashflowMatrix.from_timelines([pz.timeline(settle), pl.timeline(settle)])
    assert m.amounts.shape == (2, 354)  # monthly flows 1-Aug-2024 .. 1-Jan-2054
    got = batch_price(m, np.array([0.065, 0.072]))
    assert abs(got[0] - float(pz.price(settle, D("0.065")).dirty)) < 1e-11
    assert abs(got[1] - float(pl.price(settle, D("0.072")).dirty)) < 1e-10
