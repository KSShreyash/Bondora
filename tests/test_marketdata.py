from datetime import datetime, timedelta
from decimal import Decimal as D

import pytest

from bondora.marketdata import Quote, clean_quotes

ASOF = datetime(2025, 1, 1, 15, 30)


def q(bid, ask, minutes_old=5, bond="B1"):
    return Quote(bond_id=bond, bid=None if bid is None else D(bid), ask=None if ask is None else D(ask),
                 timestamp=ASOF - timedelta(minutes=minutes_old))


def run(*quotes):
    return clean_quotes(list(quotes), asof=ASOF, max_age=timedelta(hours=1), max_spread_pct=D("2"))


def test_valid_quote_mid_is_exact_average():
    valid, rejected = run(q("99.10", "99.30"))
    assert valid["B1"].mid == D("99.20") and not rejected


@pytest.mark.parametrize("quote,reason", [
    (q("99.5", "99.1"), "crossed"),
    (q("99.1", "99.3", minutes_old=120), "stale"),
    (q("99.1", "99.3", minutes_old=-10), "future"),
    (q("0", "99.3"), "non-positive"),
    (q("-1", "99.3"), "non-positive"),
    (q("90", "99"), "wide"),
    (q(None, "99.3"), "one-sided"),
    (q("NaN", "99.3"), "non-finite"),
])
def test_bad_quotes_rejected_with_reason(quote, reason):
    valid, rejected = run(quote)
    assert "B1" not in valid
    assert rejected[0].reason == reason


def test_latest_quote_wins_and_older_is_reported_superseded():
    valid, rejected = run(q("98", "98.2", minutes_old=30), q("99", "99.2", minutes_old=2))
    assert valid["B1"].mid == D("99.1")
    assert [r.reason for r in rejected] == ["superseded"]


def test_cleaning_is_order_independent():
    a, b, c = q("98", "98.2", 30), q("99", "99.2", 2), q("97", "97.4", 2, bond="B2")
    v1, r1 = run(a, b, c)
    v2, r2 = run(c, b, a)
    assert v1 == v2 and sorted(map(repr, r1)) == sorted(map(repr, r2))


def test_equal_timestamps_tie_break_is_deterministic_tighter_spread():
    v, _ = run(q("99", "99.4", 2), q("99.1", "99.2", 2))
    assert v["B1"].mid == D("99.15")
