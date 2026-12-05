import csv
import json
from datetime import date
from decimal import Decimal as D

import pytest

from bondora import cli
from bondora.errors import ValidationError
from bondora.io import load_holidays, load_par_curve, load_quotes, load_term_sheets, spec_to_dict
from bondora.sample import generate_term_sheets


def test_term_sheet_json_round_trip(tmp_path):
    specs = generate_term_sheets(40, seed=9, asof=date(2025, 6, 30))
    path = tmp_path / "ts.json"
    path.write_text(json.dumps([spec_to_dict(s) for s in specs]))
    loaded, errors = load_term_sheets(path)
    assert loaded == specs and errors == []


def test_bad_term_sheets_are_reported_individually(tmp_path):
    good = spec_to_dict(generate_term_sheets(1, seed=1, asof=date(2025, 6, 30))[0])
    bad1 = {**good, "bond_id": "BAD1", "maturity_date": "2001-01-01"}
    bad2 = {**good, "bond_id": "BAD2", "coupon_rate": "abc"}
    bad3 = {"bond_id": "BAD3"}
    path = tmp_path / "ts.json"
    path.write_text(json.dumps([good, bad1, bad2, bad3]))
    loaded, errors = load_term_sheets(path)
    assert [s.bond_id for s in loaded] == [good["bond_id"]]
    assert [e[0] for e in errors] == ["BAD1", "BAD2", "BAD3"]


def test_curve_quotes_and_holidays_load(tmp_path):
    (tmp_path / "c.csv").write_text("tenor_years,par_yield\n1,0.065\n2,0.067\n")
    (tmp_path / "q.csv").write_text("bond_id,bid,ask,timestamp,source\nX,99.1,99.3,2025-06-27T16:00:00,D1\nY,,99.3,2025-06-27T16:00:00,D2\n")
    (tmp_path / "h.csv").write_text("date,name\n2025-08-15,Independence Day\n")
    assert load_par_curve(tmp_path / "c.csv") == ([1.0, 2.0], [0.065, 0.067])
    qs = load_quotes(tmp_path / "q.csv")
    assert qs[0].bid == D("99.1") and qs[1].bid is None
    assert load_holidays(tmp_path / "h.csv") == [date(2025, 8, 15)]


def test_malformed_curve_file_raises_with_line_number(tmp_path):
    (tmp_path / "c.csv").write_text("tenor_years,par_yield\n1,0.065\n2,oops\n")
    with pytest.raises(ValidationError, match="line 3"):
        load_par_curve(tmp_path / "c.csv")


def test_cli_generate_then_run_end_to_end(tmp_path, capsys):
    data, out = tmp_path / "data", tmp_path / "out"
    assert cli.main(["generate", "--out", str(data), "--n", "80", "--seed", "5"]) == 0
    assert cli.main(["run", "--data", str(data), "--out", str(out), "--workers", "1"]) == 0
    with open(out / "results.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 80
    assert all(r["status"] in ("QUOTED", "MODEL") for r in rows)
    report = json.loads((out / "report.json").read_text())
    assert report["invariants"]["all_passed"] is True
    assert report["max_parity_error"] < 1e-9
    assert "digest" in capsys.readouterr().out.lower()


def test_cli_run_is_reproducible(tmp_path):
    data = tmp_path / "data"
    cli.main(["generate", "--out", str(data), "--n", "30", "--seed", "8"])
    cli.main(["run", "--data", str(data), "--out", str(tmp_path / "a"), "--workers", "1"])
    cli.main(["run", "--data", str(data), "--out", str(tmp_path / "b"), "--workers", "2"])
    assert (tmp_path / "a" / "results.csv").read_bytes() == (tmp_path / "b" / "results.csv").read_bytes()


def test_cli_bench_reports_parity(tmp_path):
    assert cli.main(["bench", "--n", "150", "--samples", "40", "--out", str(tmp_path)]) == 0
    r = json.loads((tmp_path / "benchmark.json").read_text())
    assert r["universe"]["bonds"] == 150 and r["reference_engine"]["samples"] == 40
    assert r["parity"]["max_rel_price_diff"] < 1e-10
    assert r["parity"]["max_abs_yield_diff"] < 1e-10
    assert r["batch_engine"]["price_throughput_bonds_per_s"] > 0
