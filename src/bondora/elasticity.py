"""Price elasticity: how price responds to yield, and to the size of the order.

1. Yield elasticity (see ``RiskResult.yield_elasticity``):  E_y = (dP/P)/(dy/y) = -D_mod * y.

2. Size-dependent execution price (demand curve). Corporate bonds are illiquid: a large
   order moves the price against the initiator. We use the empirically robust square-root
   impact law (Almgren et al. 2005; Toth et al. 2011):

       impact(Q) = k * sigma * sqrt(Q / ADV)         [price points per 100]
       P_exec    = mid + impact (BUY) | mid - impact (SELL)

   sigma = daily price volatility (points), ADV = average daily traded face, k ~ 1.
   Inverting gives the buyer's demand curve Q(P) = ADV * ((P - mid) / (k sigma))^2, whose
   price elasticity of demand is  eps = (dQ/dP) * (P/Q) = 2P / (P - mid).
"""

from __future__ import annotations

from decimal import Decimal, localcontext
from enum import Enum

from .errors import ValidationError
from .precision import CONTEXT, pinned


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


def _check(qty: Decimal, adv: Decimal, vol: Decimal, k: Decimal) -> None:
    for name, v in (("quantity", qty), ("adv", adv), ("daily_vol", vol), ("k", k)):
        if not v.is_finite():
            raise ValidationError(f"{name} must be finite")
    if qty < 0 or vol < 0 or k < 0:
        raise ValidationError("quantity, volatility and k must be non-negative")
    if adv <= 0:
        raise ValidationError("average daily volume must be positive")


@pinned
def market_impact(qty: Decimal, adv: Decimal, daily_vol: Decimal, k: Decimal = Decimal(1)) -> Decimal:
    _check(qty, adv, daily_vol, k)
    with localcontext(CONTEXT):
        return k * daily_vol * (qty / adv).sqrt()


@pinned
def execution_price(mid: Decimal, side: Side, qty: Decimal, adv: Decimal, daily_vol: Decimal,
                    k: Decimal = Decimal(1)) -> Decimal:
    impact = market_impact(qty, adv, daily_vol, k)
    with localcontext(CONTEXT):
        px = mid + impact if Side(side) is Side.BUY else mid - impact
    if px <= 0:
        raise ValidationError("order is too large for the instrument's liquidity (price <= 0)")
    return px


@pinned
def demand_elasticity(mid: Decimal, side: Side, qty: Decimal, adv: Decimal, daily_vol: Decimal,
                      k: Decimal = Decimal(1)) -> Decimal:
    """Price elasticity of demand at this order size: 2P / (P - mid). Infinite at Q = 0."""
    px = execution_price(mid, side, qty, adv, daily_vol, k)
    with localcontext(CONTEXT):
        gap = px - mid
        if gap == 0:
            return Decimal("Infinity")
        return 2 * px / gap
