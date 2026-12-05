from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient

from bondora.api import app

client = TestClient(app)

EXCEL_BOND = {"bond_id": "XL", "issue_date": "2007-11-15", "maturity_date": "2017-11-15", "coupon_rate": "0.0575",
              "frequency": 2, "day_count": "30/360 US", "bdc": "UNADJUSTED"}


def test_health():
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_ui_is_served():
    r = client.get("/")
    assert r.status_code == 200 and "Bondora" in r.text


def test_price_from_yield_matches_excel():
    r = client.post("/v1/price", json={"term_sheet": EXCEL_BOND, "settle_date": "2008-02-15", "yield": "0.065"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert D(body["clean"]).quantize(D("0.00001")) == D("94.63436")
    assert D(body["dirty"]) == D(body["clean"]) + D(body["accrued"])
    assert body["risk"]["modified_duration"]
    assert len(body["cashflows"]) == 20


def test_price_from_clean_solves_yield():
    r = client.post("/v1/price", json={"term_sheet": {**EXCEL_BOND, "maturity_date": "2016-11-15"},
                                       "settle_date": "2008-02-15", "clean_price": "95.04287"})
    assert r.status_code == 200, r.text
    assert abs(D(r.json()["ytm"]) - D("0.065")) < D("1e-6")


def test_settlement_amount_in_rupees():
    r = client.post("/v1/price", json={"term_sheet": EXCEL_BOND, "settle_date": "2008-02-15", "yield": "0.065",
                                       "face_amount": "10000000"})
    amt = D(r.json()["settlement_amount"])
    assert amt == amt.quantize(D("0.01"))


@pytest.mark.parametrize("payload", [
    {"term_sheet": EXCEL_BOND, "settle_date": "2008-02-15"},                                   # neither
    {"term_sheet": EXCEL_BOND, "settle_date": "2008-02-15", "yield": "0.05", "clean_price": "99"},  # both
])
def test_exactly_one_of_yield_or_price_required(payload):
    assert client.post("/v1/price", json=payload).status_code == 422


def test_domain_errors_are_422_with_reason():
    bad = {**EXCEL_BOND, "maturity_date": "2001-01-01"}
    r = client.post("/v1/price", json={"term_sheet": bad, "settle_date": "2008-02-15", "yield": "0.05"})
    assert r.status_code == 422 and "maturity" in r.json()["detail"]
    r = client.post("/v1/price", json={"term_sheet": EXCEL_BOND, "settle_date": "2030-01-01", "yield": "0.05"})
    assert r.status_code == 422


def test_price_yield_curve_is_monotone():
    r = client.post("/v1/price-yield-curve", json={"term_sheet": EXCEL_BOND, "settle_date": "2008-02-15",
                                                   "center_yield": "0.065", "width_bps": 300, "points": 31})
    pts = r.json()["points"]
    assert len(pts) == 31
    prices = [p["dirty"] for p in pts]
    assert all(a > b for a, b in zip(prices, prices[1:]))


def test_execution_endpoint():
    r = client.post("/v1/execution", json={"mid": "98.5", "side": "BUY", "quantity": "5000000",
                                           "adv": "50000000", "daily_vol": "0.4"})
    body = r.json()
    assert D(body["execution_price"]) > D("98.5") and D(body["demand_elasticity"]) > 0


def test_portfolio_endpoint_returns_digest():
    payload = {
        "term_sheets": [EXCEL_BOND, {**EXCEL_BOND, "bond_id": "XL2", "coupon_rate": "0.07"}],
        "settle_date": "2010-03-01", "asof": "2010-02-26T17:00:00",
        "par_curve": {"tenors": [1, 2, 5, 10], "par_yields": [0.05, 0.055, 0.06, 0.065]},
        "quotes": [{"bond_id": "XL", "bid": "99.0", "ask": "99.5", "timestamp": "2010-02-26T16:00:00"}],
    }
    r = client.post("/v1/portfolio", json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [x["status"] for x in body["results"]] == ["QUOTED", "MODEL"]
    assert len(body["digest"]) == 64
