"""REST API (FastAPI) and the web UI.

Numbers travel as JSON strings so no precision is lost to binary floats on the wire.
Domain errors (invalid term sheet, settlement after maturity, no convergence) return
HTTP 422 with the reason; they are never swallowed.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, model_validator

from . import __version__
from .batch import CashflowMatrix, batch_price
from .calendar import WEEKENDS_ONLY
from .curve import bootstrap_par_curve
from .elasticity import Side, demand_elasticity, execution_price, market_impact
from .engine import PricingEngine
from .errors import BondoraError
from .io import spec_from_dict
from .marketdata import Quote
from .pricing import BondPricer

app = FastAPI(title="Bondora", version=__version__,
              description="Deterministic, high-precision bond pricing engine")
_WEB = Path(__file__).parent / "web" / "index.html"


@app.exception_handler(BondoraError)
async def _domain_error(_: Request, exc: BondoraError):
    return JSONResponse(status_code=422, content={"error": type(exc).__name__, "detail": str(exc)})


@app.exception_handler(ArithmeticError)
async def _numeric_error(_: Request, exc: ArithmeticError):
    # Last line of defence: numeric overflow from hostile input is a client error, not a 500.
    return JSONResponse(status_code=422, content={"error": "NumericError", "detail": f"numeric overflow: {exc!r}"})


def _naive_utc(ts: datetime) -> datetime:
    return ts if ts.tzinfo is None else ts.astimezone(timezone.utc).replace(tzinfo=None)


class PriceRequest(BaseModel):
    term_sheet: dict[str, Any]
    settle_date: date
    yield_: Decimal | None = Field(default=None, alias="yield")
    clean_price: Decimal | None = None
    face_amount: Decimal | None = None

    @model_validator(mode="after")
    def _one_input(self):
        if (self.yield_ is None) == (self.clean_price is None):
            raise ValueError("provide exactly one of 'yield' or 'clean_price'")
        return self


class CurveRequest(BaseModel):
    term_sheet: dict[str, Any]
    settle_date: date
    center_yield: Decimal
    width_bps: int = Field(default=300, ge=1, le=5000)
    points: int = Field(default=61, ge=3, le=2001)


class ExecutionRequest(BaseModel):
    mid: Decimal
    side: Literal["BUY", "SELL"]
    quantity: Decimal
    adv: Decimal
    daily_vol: Decimal
    k: Decimal = Decimal(1)


class QuoteIn(BaseModel):
    bond_id: str
    bid: Decimal | None = None
    ask: Decimal | None = None
    timestamp: datetime
    source: str = ""


class ParCurveIn(BaseModel):
    tenors: list[float]
    par_yields: list[float]
    freq: int = 2


class PortfolioRequest(BaseModel):
    term_sheets: list[dict[str, Any]]
    settle_date: date
    asof: datetime
    par_curve: ParCurveIn
    quotes: list[QuoteIn] = []


def _s(x) -> str | None:
    return None if x is None else str(x)


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/", response_class=HTMLResponse)
def ui():
    return _WEB.read_text(encoding="utf-8")


@app.post("/v1/cashflows")
def cashflows(term_sheet: dict[str, Any]):
    pricer = BondPricer(spec_from_dict(term_sheet), WEEKENDS_ONLY)
    return {"cashflows": [_flow(f) for f in pricer.flows]}


def _flow(f) -> dict[str, str]:
    return {"accrual_start": f.accrual_start.isoformat(), "accrual_end": f.accrual_end.isoformat(),
            "pay_date": f.pay_date.isoformat(), "rate": str(f.rate), "notional": str(f.notional),
            "coupon": str(f.coupon), "principal": str(f.principal), "amount": str(f.amount)}


@app.post("/v1/price")
def price(req: PriceRequest):
    pricer = BondPricer(spec_from_dict(req.term_sheet), WEEKENDS_ONLY)
    settle = req.settle_date
    if req.clean_price is not None:
        y = pricer.yield_from_clean(settle, req.clean_price)
        clean_in = req.clean_price
    else:
        y = req.yield_
        clean_in = None
    px = pricer.price(settle, y)
    buyer = set(pricer.future_cashflows(settle))
    clean = px.clean if clean_in is None else clean_in
    risk = pricer.risk(settle, y)
    ytw, ytw_date = (pricer.yield_to_worst(settle, clean) if pricer.spec.call_schedule
                     else (y, pricer.spec.maturity_date))
    return {
        "bond_id": pricer.spec.bond_id, "settle_date": settle.isoformat(),
        "clean": str(px.clean), "dirty": str(px.dirty), "accrued": str(px.accrued),
        "ytm": str(y), "ytw": str(ytw), "ytw_date": ytw_date.isoformat(),
        "risk": {"macaulay_duration": str(risk.macaulay_duration), "modified_duration": str(risk.modified_duration),
                 "convexity": str(risk.convexity), "dv01": str(risk.dv01),
                 "yield_elasticity": str(risk.yield_elasticity)},
        "settlement_amount": _s(None if req.face_amount is None else pricer.settlement_amount(settle, y, req.face_amount)),
        "cashflows": [{**_flow(f), "to_buyer": (f.pay_date, f.amount) in buyer} for f in pricer.flows],
    }


@app.post("/v1/price-yield-curve")
def price_yield_curve(req: CurveRequest):
    pricer = BondPricer(spec_from_dict(req.term_sheet), WEEKENDS_ONLY)
    tl = pricer.timeline(req.settle_date)
    c, w = float(req.center_yield), req.width_bps / 1e4
    ys = np.linspace(c - w, c + w, req.points)
    ys = ys[1.0 + ys / float(tl.g) > 0]
    m = CashflowMatrix.from_timelines([tl] * len(ys))
    prices = batch_price(m, ys)
    return {"points": [{"yield": float(y), "dirty": float(p), "clean": float(p) - float(tl.accrued)}
                       for y, p in zip(ys, prices) if np.isfinite(p) and p < 1e12]}


@app.post("/v1/execution")
def execution(req: ExecutionRequest):
    side = Side(req.side)
    return {
        "execution_price": str(execution_price(req.mid, side, req.quantity, req.adv, req.daily_vol, req.k)),
        "impact": str(market_impact(req.quantity, req.adv, req.daily_vol, req.k)),
        "demand_elasticity": str(demand_elasticity(req.mid, side, req.quantity, req.adv, req.daily_vol, req.k)),
    }


@app.post("/v1/portfolio")
def portfolio(req: PortfolioRequest):
    specs, errors = [], []
    for raw in req.term_sheets:
        try:
            specs.append(spec_from_dict(raw))
        except BondoraError as exc:
            errors.append({"bond_id": raw.get("bond_id", ""), "error": str(exc)})
    curve = bootstrap_par_curve(req.settle_date, req.par_curve.tenors, req.par_curve.par_yields, req.par_curve.freq)
    quotes = [Quote(q.bond_id, q.bid, q.ask, _naive_utc(q.timestamp), q.source) for q in req.quotes]
    try:
        res = PricingEngine(WEEKENDS_ONLY).price_portfolio(specs, req.settle_date, curve, quotes,
                                                           asof=_naive_utc(req.asof))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"results": [r.to_row() for r in res.results], "digest": res.digest,
            "term_sheet_errors": errors, "max_parity_error": res.max_parity_error,
            "quote_rejections": [{"bond_id": x.quote.bond_id, "reason": x.reason} for x in res.rejections]}
