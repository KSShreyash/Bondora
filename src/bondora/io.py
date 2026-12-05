"""File formats: term sheets (JSON), par curve / quotes / holidays (CSV), results (CSV + JSON).

Loading is defensive: a malformed term sheet is reported with its id and reason while
the rest of the book still loads, and malformed CSV rows name their line number.
"""

from __future__ import annotations

import csv
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .errors import BondoraError, ValidationError
from .instruments import BondSpec
from .marketdata import Quote

_DATE_FIELDS = ("issue_date", "maturity_date", "first_coupon_date")
_PAIR_FIELDS = ("amortization", "step_ups", "call_schedule")


def spec_to_dict(spec: BondSpec) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in spec.__dict__.items():
        if k in _PAIR_FIELDS:
            out[k] = [[d.isoformat(), str(x)] for d, x in v]
        elif isinstance(v, date):
            out[k] = v.isoformat()
        elif isinstance(v, Decimal):
            out[k] = str(v)
        elif hasattr(v, "value"):
            out[k] = v.value
        else:
            out[k] = v
    return out


def spec_from_dict(raw: dict[str, Any]) -> BondSpec:
    data = dict(raw)
    try:
        for k in _DATE_FIELDS:
            if data.get(k):
                data[k] = date.fromisoformat(data[k])
        for k in _PAIR_FIELDS:
            data[k] = tuple((date.fromisoformat(d), Decimal(str(x))) for d, x in data.get(k) or ())
        for k in ("coupon_rate", "face", "redemption"):
            if k in data:
                data[k] = Decimal(str(data[k]))
        return BondSpec(**data)
    except BondoraError:
        raise
    except (TypeError, ValueError, InvalidOperation, KeyError) as exc:
        raise ValidationError(f"malformed term sheet: {exc}") from exc


def load_term_sheets(path: str | Path) -> tuple[list[BondSpec], list[tuple[str, str]]]:
    """Return (valid specs, [(bond_id, error)])."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValidationError("term sheet file must contain a JSON list")
    specs, errors = [], []
    for i, item in enumerate(raw):
        ident = item.get("bond_id", f"#{i}") if isinstance(item, dict) else f"#{i}"
        try:
            specs.append(spec_from_dict(item))
        except BondoraError as exc:
            errors.append((ident, str(exc)))
    return specs, errors


def _rows(path: str | Path):
    with open(path, newline="", encoding="utf-8") as fh:
        for lineno, row in enumerate(csv.DictReader(fh), start=2):
            yield lineno, row


def load_par_curve(path: str | Path) -> tuple[list[float], list[float]]:
    tenors, pars = [], []
    for lineno, row in _rows(path):
        try:
            tenors.append(float(row["tenor_years"]))
            pars.append(float(row["par_yield"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError(f"{path}: line {lineno}: {exc}") from exc
    return tenors, pars


def _opt_dec(s: str | None) -> Decimal | None:
    return None if s is None or s.strip() == "" else Decimal(s)


def load_quotes(path: str | Path) -> list[Quote]:
    out = []
    for lineno, row in _rows(path):
        try:
            out.append(Quote(bond_id=row["bond_id"], bid=_opt_dec(row.get("bid")), ask=_opt_dec(row.get("ask")),
                             timestamp=datetime.fromisoformat(row["timestamp"]), source=row.get("source", "")))
        except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
            raise ValidationError(f"{path}: line {lineno}: {exc}") from exc
    return out


def load_holidays(path: str | Path) -> list[date]:
    out = []
    for lineno, row in _rows(path):
        try:
            out.append(date.fromisoformat(row["date"]))
        except (KeyError, ValueError) as exc:
            raise ValidationError(f"{path}: line {lineno}: {exc}") from exc
    return out


def write_csv(path: str | Path, rows: list[dict[str, str]]) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        if not rows:
            return
        w = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def write_quotes(path: str | Path, quotes: list[Quote]) -> None:
    write_csv(path, [{"bond_id": q.bond_id, "bid": "" if q.bid is None else str(q.bid),
                      "ask": "" if q.ask is None else str(q.ask), "timestamp": q.timestamp.isoformat(),
                      "source": q.source} for q in quotes])
