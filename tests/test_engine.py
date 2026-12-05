"""Portfolio engine: end-to-end marking with quotes, curve fallback and failure isolation."""

import random
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest

from bondora.calendar import HolidayCalendar
from bondora.conventions import DayCount, Frequency
from bondora.curve import bootstrap_par_curve
from bondora.engine import PricingEngine
from bondora.instruments import BondSpec
from bondora.marketdata import Quote
from bondora.sample import generate_par_curve, generate_term_sheets

SETTLE = date(2025, 6, 30)
ASOF = datetime(2025, 6, 27, 17, 0)
CAL = HolidayCalendar()


@pytest.fixture(scope="module")
def world():
    specs = generate_term_sheets(60, seed=21, asof=SETTLE)
    tenors, pars = generate_par_curve(seed=21)
    curve = bootstrap_par_curve(SETTLE, tenors, pars)
    quotes = [Quote(s.bond_id, D("99.00"), D("99.40"), ASOF - timedelta(minutes=5))
              for s in specs[::3] if s.frequency is not Frequency.ZERO]
    return specs, curve, quotes


def run(specs, curve, quotes, **kw):
    return PricingEngine(CAL).price_portfolio(specs, SETTLE, curve, quotes, asof=ASOF, **kw)


def test_every_bond_gets_a_result_sorted_by_id(world):
    specs, curve, quotes = world
    res = run(specs, curve, quotes)
    assert [r.bond_id for r in res.results] == sorted(s.bond_id for s in specs)
    assert all(r.status in ("QUOTED", "MODEL") for r in res.results), [r.message for r in res.results]


def test_quoted_bonds_are_marked_at_mid(world):
    specs, curve, quotes = world
    res = run(specs, curve, quotes)
    quoted = {q.bond_id for q in quotes}
    for r in res.results:
        if r.bond_id in quoted:
            assert r.status == "QUOTED" and r.clean == D("99.20")
            assert r.dirty == r.clean + r.accrued


def test_batch_engine_cross_check_within_tolerance(world):
    specs, curve, quotes = world
    res = run(specs, curve, quotes)
    assert res.max_parity_error < 1e-9


def test_digest_is_invariant_to_input_order_and_workers(world):
    specs, curve, quotes = world
    a = run(specs, curve, quotes)
    s2, q2 = specs[:], quotes[:]
    random.Random(1).shuffle(s2)
    random.Random(2).shuffle(q2)
    b = run(s2, curve, q2, workers=2)
    assert a.digest == b.digest


def test_bad_instrument_is_isolated_not_fatal(world):
    specs, curve, quotes = world
    matured = BondSpec(bond_id="AAA-MATURED", issue_date=date(2015, 1, 1), maturity_date=date(2020, 1, 1),
                       coupon_rate=D("0.07"), frequency=Frequency.ANNUAL, day_count=DayCount.ACT_365F)
    res = run(specs + [matured], curve, quotes)
    bad = next(r for r in res.results if r.bond_id == "AAA-MATURED")
    assert bad.status == "ERROR" and "maturity" in bad.message
    assert sum(r.status == "ERROR" for r in res.results) == 1


def test_duplicate_bond_ids_rejected(world):
    specs, curve, quotes = world
    with pytest.raises(ValueError):
        run(specs + [replace(specs[0])], curve, quotes)


def test_unquoted_bonds_use_peer_implied_spread(world):
    specs, curve, quotes = world
    res = run(specs, curve, quotes)
    model = [r for r in res.results if r.status == "MODEL"]
    assert model and all(r.z_spread_bps is not None for r in model)


def test_quoted_mark_is_authoritative_clean_price_exactly():
    # Regression: clean used to be re-derived as price(ytm) - accrued, drifting 1e-25 from the mark.
    from bondora.engine import _price_quoted
    from bondora.io import spec_from_dict
    spec = spec_from_dict({"bond_id": "MONTHLY-00183", "issue_date": "2026-05-13", "maturity_date": "2066-05-13",
                           "coupon_rate": "0.1033", "frequency": 12, "day_count": "ACT/ACT ISDA",
                           "ex_coupon_days": 15, "yield_convention": "SEBI_XIRR", "sebi_holiday_rule": True})
    curve = bootstrap_par_curve(date(2026, 12, 7), *generate_par_curve(seed=7))
    from bondora.cli import _sample_calendar_dates
    cal = HolidayCalendar(_sample_calendar_dates())
    r = _price_quoted((spec, cal, date(2026, 12, 7), curve, D("99.39")))
    assert r.clean == D("99.39")
    assert r.dirty == r.clean + r.accrued
