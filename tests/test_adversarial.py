"""Adversarial and convention regressions (found in an independent review).

Each test pins one behaviour a reasonable user would expect under hostile or unusual
input: the engine must return a correct number, a typed error, or NaN. It must never
crash or return a wrong number silently.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal as D

import numpy as np
import pytest
from fastapi.testclient import TestClient

from bondora.api import app
from bondora.batch import CashflowMatrix, batch_price, batch_yield
from bondora.calendar import HolidayCalendar
from bondora.cashflows import build_cashflows
from bondora.conventions import BDC, DayCount, Frequency, YieldConvention
from bondora.curve import bootstrap_par_curve
from bondora.engine import PricingEngine
from bondora.errors import BondoraError, ValidationError
from bondora.instruments import BondSpec
from bondora.marketdata import Quote, clean_quotes
from bondora.pricing import BondPricer
from bondora.sample import generate_par_curve, generate_term_sheets

CAL = HolidayCalendar()


def spec(**kw) -> BondSpec:
    base = dict(bond_id="A", issue_date=date(2024, 8, 31), maturity_date=date(2034, 8, 31),
                coupon_rate=D("0.08"), frequency=Frequency.SEMI_ANNUAL, day_count=DayCount.THIRTY_360_US,
                bdc=BDC.UNADJUSTED, eom=True)
    base.update(kw)
    return BondSpec(**base)


LONG_MONTHLY = dict(issue_date=date(2025, 1, 15), maturity_date=date(2065, 1, 15), frequency=Frequency.MONTHLY,
                    day_count=DayCount.ACT_ACT_ISDA, eom=False)

# ---- C1: astronomical numbers never crash ------------------------------------------------


@pytest.mark.parametrize("clean", ["1e9", "1e30", "1e300"])
def test_astronomical_price_is_a_typed_error(clean):
    with pytest.raises(BondoraError):
        BondPricer(spec(), CAL).yield_from_clean(date(2025, 1, 15), D(clean))


def test_yield_that_explodes_the_price_is_a_typed_error():
    with pytest.raises(BondoraError):
        BondPricer(spec(**LONG_MONTHLY), CAL).price(date(2025, 6, 2), D("-0.5"))


def test_settlement_amount_overflow_is_a_typed_error():
    with pytest.raises(BondoraError):
        BondPricer(spec(), CAL).settlement_amount(date(2025, 1, 15), D("0.07"), D("1e40"))


def test_out_of_range_quote_is_rejected_by_hygiene():
    asof = datetime(2025, 1, 14, 17)
    q = Quote("A", D("1000000000"), D("1000000000.5"), asof - timedelta(minutes=1))
    valid, rejected = clean_quotes([q], asof)
    assert not valid and rejected[0].reason == "out-of-range"


def test_one_crashing_instrument_becomes_an_error_row(monkeypatch):
    settle = date(2026, 12, 7)
    specs = generate_term_sheets(12, seed=4, asof=settle)
    curve = bootstrap_par_curve(settle, *generate_par_curve(seed=4))
    victim = specs[3].bond_id
    real = BondPricer.yield_from_clean

    def boom(self, s, c):
        if self.spec.bond_id == victim:
            raise ZeroDivisionError("simulated internal failure")
        return real(self, s, c)

    monkeypatch.setattr(BondPricer, "yield_from_clean", boom)
    res = PricingEngine(CAL).price_portfolio(specs, settle, curve, [], asof=datetime(2026, 12, 4, 17))
    bad = [r for r in res.results if r.status == "ERROR"]
    assert [r.bond_id for r in bad] == [victim] and "ZeroDivisionError" in bad[0].message


@pytest.mark.parametrize("payload", [
    {"clean_price": "1e30"},
    {"yield": "0.07", "face_amount": "1e40"},
    {"yield": "0.07", "face_amount": "0"},
])
def test_api_hostile_numbers_are_422_not_500(payload):
    ts = {"bond_id": "A", "issue_date": "2024-08-31", "maturity_date": "2034-08-31", "coupon_rate": "0.08",
          "frequency": 2, "day_count": "30/360 US", "eom": True}
    r = TestClient(app).post("/v1/price", json={"term_sheet": ts, "settle_date": "2025-01-15", **payload})
    assert r.status_code == 422, r.text


# ---- C2: the batch solver never returns a wrong yield silently ------------------------------


@pytest.mark.parametrize("target", [1e-300, 1e-3, 1e6, 1e8, float("inf"), float("nan"), 0.0, -5.0])
def test_batch_yield_is_correct_or_nan(target):
    pricers = [BondPricer(spec(**LONG_MONTHLY), CAL),
               BondPricer(spec(frequency=Frequency.ZERO, coupon_rate=D(0), day_count=DayCount.ACT_365F), CAL)]
    settle = date(2025, 6, 2)
    m = CashflowMatrix.from_timelines([p.timeline(settle) for p in pricers])
    ys = batch_yield(m, np.array([target, target]))
    for i, y in enumerate(ys):
        if np.isnan(y):
            continue
        sub = CashflowMatrix.from_timelines([pricers[i].timeline(settle)])
        assert abs(batch_price(sub, np.array([y]))[0] - target) <= 1e-9 * max(1.0, abs(target))


# ---- I1: 30/360 regular coupons are exactly c/f and prices match Excel ---------------------------


def test_thirty_360_regular_coupons_are_exactly_coupon_over_frequency():
    flows = build_cashflows(spec(), CAL)
    assert all(f.coupon == D(4) for f in flows)


def test_thirty_360_month_end_bond_matches_excel_price_formula():
    # Excel PRICE (basis 0): E = 180, A = DAYS360(31-Aug-2024, 15-Jan-2025) = 135, DSC = E - A.
    c, v, w = D(4), D("1.035"), D(45) / D(180)
    expected = sum(c / v ** (w + k) for k in range(20)) + D(100) / v ** (w + 19) - c * D(135) / D(180)
    p = BondPricer(spec(), CAL).price(date(2025, 1, 15), D("0.07"))
    assert abs(p.clean - expected) < D("1e-20")


# ---- I2: the day before a 31st maturity is still priceable -----------------------------------


@pytest.mark.parametrize("dc", [DayCount.THIRTY_360_US, DayCount.THIRTY_E_360, DayCount.THIRTY_E_360_ISDA])
def test_day_before_month_end_maturity_prices_and_solves(dc):
    s = spec(issue_date=date(2021, 5, 31), maturity_date=date(2026, 5, 31), day_count=dc)
    pricer = BondPricer(s, CAL)
    settle = date(2026, 5, 30)
    y = pricer.yield_from_clean(settle, pricer.price(settle, D("0.07")).clean)
    assert abs(y - D("0.07")) < D("1e-15")


# ---- I3 / I4: record dates and non-business settlement ---------------------------------------


def test_ex_coupon_window_longer_than_a_period_is_rejected():
    with pytest.raises(ValidationError):
        build_cashflows(spec(frequency=Frequency.MONTHLY, ex_coupon_days=40, day_count=DayCount.ACT_365F), CAL)


def test_coupon_already_paid_before_settlement_is_not_credited_to_buyer():
    # Coupon due Sun 15-Jun-2025 is paid Fri 13-Jun (PRECEDING); settlement Sat 14-Jun.
    s = spec(issue_date=date(2024, 6, 15), maturity_date=date(2029, 6, 15), bdc=BDC.PRECEDING, eom=False,
             day_count=DayCount.ACT_ACT_ICMA)
    pricer = BondPricer(s, CAL)
    settle = date(2025, 6, 14)
    assert all(pay > settle for pay, _ in pricer.future_cashflows(settle))
    assert pricer.accrued(settle) < 0  # the seller already received the full coupon


def test_record_date_excludes_partial_redemption_too():
    s = spec(issue_date=date(2024, 6, 15), maturity_date=date(2029, 6, 15), eom=False, frequency=Frequency.ANNUAL,
             day_count=DayCount.ACT_ACT_ISDA, ex_coupon_days=15,
             amortization=((date(2026, 6, 15), D(40)),))
    pricer = BondPricer(s, CAL)
    flows = dict(pricer.future_cashflows(date(2026, 6, 5)))
    assert date(2026, 6, 15) not in flows  # coupon and the 40% redemption go to the record-date holder


def test_settling_inside_the_final_record_window_is_rejected():
    s = spec(issue_date=date(2024, 6, 15), maturity_date=date(2029, 6, 15), eom=False, ex_coupon_days=15)
    with pytest.raises(ValidationError):
        BondPricer(s, CAL).price(date(2029, 6, 5), D("0.07"))


# ---- I5: unquoted bonds take spreads from their own sector --------------------------------------


def test_model_marks_use_same_sector_peer_spread():
    settle, asof = date(2026, 12, 7), datetime(2026, 12, 4, 17)
    curve = bootstrap_par_curve(settle, *generate_par_curve(seed=3))
    common = dict(issue_date=date(2024, 1, 15), frequency=Frequency.ANNUAL, day_count=DayCount.ACT_ACT_ISDA,
                  yield_convention=YieldConvention.SEBI_XIRR, coupon_rate=D("0.08"), bdc=BDC.FOLLOWING)
    specs = [BondSpec(bond_id=f"{sec}-{i}", maturity_date=date(2031 + i, 1, 15), sector=sec, **common)
             for sec in ("PSU", "NBFC") for i in range(3)]
    # quote PSU bonds rich and NBFC bonds cheap; leave the last of each sector unquoted
    quotes = [Quote(s.bond_id, D("103.0") if s.sector == "PSU" else D("92.0"),
                    D("103.2") if s.sector == "PSU" else D("92.2"), asof - timedelta(minutes=5))
              for s in specs if not s.bond_id.endswith("-2")]
    res = {r.bond_id: r for r in PricingEngine(CAL).price_portfolio(specs, settle, curve, quotes, asof=asof).results}
    psu_q = sorted(res[f"PSU-{i}"].z_spread_bps for i in range(2))
    nbfc_q = sorted(res[f"NBFC-{i}"].z_spread_bps for i in range(2))
    assert abs(res["PSU-2"].z_spread_bps - sum(psu_q) / 2) < 1e-6
    assert abs(res["NBFC-2"].z_spread_bps - sum(nbfc_q) / 2) < 1e-6
