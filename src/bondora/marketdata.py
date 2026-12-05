"""Market-data hygiene: validate raw dealer quotes before anything is priced off them.

Every rejected quote carries a machine-readable reason, so bad data is reported rather than
silently dropped. Cleaning is order-independent (deterministic tie-breaks), so
replaying the same quotes in a different order produces identical marks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, localcontext

from .precision import CONTEXT, pinned

HUNDRED = Decimal(100)


@dataclass(frozen=True)
class Quote:
    bond_id: str
    bid: Decimal | None   # clean price per 100
    ask: Decimal | None
    timestamp: datetime
    source: str = ""


@dataclass(frozen=True)
class MidQuote:
    bond_id: str
    bid: Decimal
    ask: Decimal
    mid: Decimal
    timestamp: datetime

    @property
    @pinned
    def spread(self) -> Decimal:
        return self.ask - self.bid


@dataclass(frozen=True)
class Rejection:
    quote: Quote
    reason: str  # non-finite, one-sided, non-positive, out-of-range, crossed, future, stale, wide, superseded


def _reason(qt: Quote, asof: datetime, max_age: timedelta, max_spread_pct: Decimal,
            max_price: Decimal) -> str | None:
    if qt.bid is None or qt.ask is None:
        return "one-sided"
    if not (qt.bid.is_finite() and qt.ask.is_finite()):
        return "non-finite"
    if qt.bid <= 0 or qt.ask <= 0:
        return "non-positive"
    if qt.ask > max_price:
        return "out-of-range"
    if qt.bid > qt.ask:
        return "crossed"
    if qt.timestamp > asof:
        return "future"
    if asof - qt.timestamp > max_age:
        return "stale"
    with localcontext(CONTEXT):
        mid = (qt.bid + qt.ask) / 2
        if (qt.ask - qt.bid) / mid * HUNDRED > max_spread_pct:
            return "wide"
    return None


@pinned
def clean_quotes(quotes: list[Quote], asof: datetime, max_age: timedelta = timedelta(hours=4),
                 max_spread_pct: Decimal = Decimal("2"),
                 max_price: Decimal = Decimal("1000")) -> tuple[dict[str, MidQuote], list[Rejection]]:
    """Return ({bond_id: best valid mid}, [rejections]).

    Per bond the latest valid quote wins; ties on timestamp go to the tighter spread, then
    to the lower mid (conservative), so the result never depends on input order.
    """
    rejected: list[Rejection] = []
    candidates: dict[str, list[Quote]] = {}
    for qt in quotes:
        why = _reason(qt, asof, max_age, max_spread_pct, max_price)
        if why:
            rejected.append(Rejection(qt, why))
        else:
            candidates.setdefault(qt.bond_id, []).append(qt)
    valid: dict[str, MidQuote] = {}
    for bond_id in sorted(candidates):
        ranked = sorted(candidates[bond_id], key=lambda x: (-x.timestamp.timestamp(), x.ask - x.bid, x.bid + x.ask))
        best = ranked[0]
        with localcontext(CONTEXT):
            mid = (best.bid + best.ask) / 2
        valid[bond_id] = MidQuote(bond_id, best.bid, best.ask, mid, best.timestamp)
        rejected.extend(Rejection(x, "superseded") for x in ranked[1:])
    return valid, rejected
