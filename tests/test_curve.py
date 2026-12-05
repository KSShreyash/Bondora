import math
from datetime import date
from decimal import Decimal as D

import pytest

from bondora.calendar import HolidayCalendar
from bondora.conventions import BDC, DayCount, Frequency
from bondora.curve import DiscountCurve, bootstrap_par_curve, price_from_curve, z_spread
from bondora.errors import MarketDataError
from bondora.instruments import BondSpec
from bondora.pricing import BondPricer

REF = date(2025, 1, 1)
TENORS = [0.25, 0.5, 1, 2, 3, 5, 7, 10, 15, 30]
PARS = [0.0640, 0.0652, 0.0661, 0.0668, 0.0674, 0.0688, 0.0697, 0.0705, 0.0712, 0.0720]


def test_bootstrapped_curve_reprices_every_par_instrument():
    curve = bootstrap_par_curve(REF, TENORS, PARS, freq=2)
    for T, c in zip(TENORS, PARS):
        if T <= 0.5:
            assert math.isclose(curve.df(T), (1 + c / 2) ** (-T * 2), rel_tol=1e-13)
            continue
        n = round(T * 2)
        pv = sum(c / 2 * curve.df(i / 2) for i in range(1, n + 1)) + curve.df(T)
        assert abs(pv - 1.0) < 1e-12


def test_discount_factors_strictly_decrease_for_positive_rates():
    curve = bootstrap_par_curve(REF, TENORS, PARS, freq=2)
    ts = [i / 12 for i in range(1, 12 * 30 + 1)]
    dfs = [curve.df(t) for t in ts]
    assert curve.df(0) == 1.0
    assert all(a > b for a, b in zip(dfs, dfs[1:]))


def test_log_linear_interpolation_midpoint_is_geometric_mean():
    curve = DiscountCurve(REF, [1.0, 2.0], [0.95, 0.90])
    assert math.isclose(curve.df(1.5), math.sqrt(0.95 * 0.90), rel_tol=1e-15)


def test_flat_forward_extrapolation_beyond_last_node():
    curve = DiscountCurve(REF, [1.0, 2.0], [0.95, 0.90])
    fwd = math.log(0.95 / 0.90)
    assert math.isclose(curve.df(3.0), 0.90 * math.exp(-fwd), rel_tol=1e-14)


@pytest.mark.parametrize("times,dfs", [([1.0, 1.0], [0.9, 0.8]), ([1.0, 0.5], [0.9, 0.95]),
                                       ([1.0], [0.0]), ([1.0], [float("nan")]), ([], [])])
def test_invalid_curves_rejected(times, dfs):
    with pytest.raises(MarketDataError):
        DiscountCurve(REF, times, dfs)


def test_bootstrap_rejects_mismatched_inputs():
    with pytest.raises(MarketDataError):
        bootstrap_par_curve(REF, [1, 2], [0.05], freq=2)


def _bond():
    return BondPricer(BondSpec(bond_id="C", issue_date=date(2024, 3, 15), maturity_date=date(2031, 3, 15),
                               coupon_rate=D("0.0725"), frequency=Frequency.SEMI_ANNUAL,
                               day_count=DayCount.ACT_ACT_ICMA, bdc=BDC.FOLLOWING), HolidayCalendar())


def test_curve_price_matches_direct_continuous_discounting_on_flat_curve():
    pricer = _bond()
    r = 0.07
    curve = DiscountCurve(REF, [1.0, 50.0], [math.exp(-r), math.exp(-r * 50)])
    got = price_from_curve(pricer, REF, curve)
    expected = sum(float(f.amount) * math.exp(-r * (f.pay_date - REF).days / 365)
                   for f in pricer.flows if f.accrual_end > REF)
    assert math.isclose(got, expected, rel_tol=1e-13)


def test_z_spread_round_trip():
    pricer = _bond()
    curve = bootstrap_par_curve(REF, TENORS, PARS, freq=2)
    dirty = price_from_curve(pricer, REF, curve, z=0.0125)
    clean = dirty - float(pricer.accrued(REF))
    assert abs(z_spread(pricer, REF, curve, clean) - 0.0125) < 1e-12
