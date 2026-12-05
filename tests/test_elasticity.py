from decimal import Decimal as D

import pytest
from hypothesis import given, strategies as st

from bondora.elasticity import Side, demand_elasticity, execution_price, market_impact
from bondora.errors import ValidationError

MID, ADV, VOL = D("98.50"), D("50000000"), D("0.40")


def test_zero_quantity_trades_at_mid():
    assert execution_price(MID, Side.BUY, D(0), ADV, VOL) == MID
    assert execution_price(MID, Side.SELL, D(0), ADV, VOL) == MID


def test_square_root_law_quadrupling_size_doubles_impact():
    i1 = market_impact(D("1000000"), ADV, VOL)
    i4 = market_impact(D("4000000"), ADV, VOL)
    assert abs(i4 - 2 * i1) < D("1e-30")


def test_buy_and_sell_are_symmetric_around_mid():
    qty = D("7500000")
    b = execution_price(MID, Side.BUY, qty, ADV, VOL)
    s = execution_price(MID, Side.SELL, qty, ADV, VOL)
    assert b - MID == MID - s > 0


@given(q1=st.integers(0, 10**9), q2=st.integers(0, 10**9))
def test_execution_price_monotone_in_size(q1, q2):
    lo, hi = sorted((D(q1), D(q2)))
    assert execution_price(MID, Side.BUY, lo, ADV, VOL) <= execution_price(MID, Side.BUY, hi, ADV, VOL)
    assert execution_price(MID, Side.SELL, lo, ADV, VOL) >= execution_price(MID, Side.SELL, hi, ADV, VOL)


def test_demand_elasticity_matches_inverse_square_root_curve():
    qty = D("2000000")
    p = execution_price(MID, Side.BUY, qty, ADV, VOL)
    # Q(P) = ADV * ((P - mid) / (k sigma))^2  =>  eps = dQ/dP * P/Q = 2P / (P - mid)
    assert abs(demand_elasticity(MID, Side.BUY, qty, ADV, VOL) - 2 * p / (p - MID)) < D("1e-28")


@pytest.mark.parametrize("kw", [dict(adv=D(0)), dict(adv=D(-5)), dict(vol=D(-1)), dict(qty=D(-1))])
def test_invalid_liquidity_inputs_rejected(kw):
    args = dict(qty=D(1000), adv=ADV, vol=VOL) | kw
    with pytest.raises(ValidationError):
        execution_price(MID, Side.BUY, args["qty"], args["adv"], args["vol"])


def test_sell_order_too_large_for_liquidity_rejected():
    with pytest.raises(ValidationError):
        execution_price(D("1"), Side.SELL, D("1e15"), ADV, VOL)
