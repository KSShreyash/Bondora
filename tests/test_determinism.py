"""Determinism: identical inputs give bit-identical outputs, whatever the order or chunking."""

import random
from datetime import date

import numpy as np

from bondora.batch import CashflowMatrix, batch_price, batch_yield
from bondora.calendar import HolidayCalendar
from bondora.pricing import BondPricer
from bondora.sample import generate_term_sheets

CAL = HolidayCalendar()
SETTLE = date(2025, 6, 30)


def _universe(n=300):
    specs = generate_term_sheets(n, seed=11, asof=SETTLE)
    pricers = [BondPricer(s, CAL) for s in specs]
    tls = [p.timeline(SETTLE) for p in pricers]
    ys = np.linspace(0.055, 0.105, n)
    return tls, ys


def test_batch_results_are_permutation_invariant_bitwise():
    tls, ys = _universe()
    base = batch_price(CashflowMatrix.from_timelines(tls), ys)
    order = list(range(len(tls)))
    random.Random(5).shuffle(order)
    shuffled = batch_price(CashflowMatrix.from_timelines([tls[i] for i in order]), ys[order])
    assert np.array_equal(shuffled[np.argsort(order)], base)


def test_batch_results_are_chunk_size_invariant_bitwise():
    tls, ys = _universe()
    whole = batch_price(CashflowMatrix.from_timelines(tls), ys)
    for chunk in (1, 7, 64):
        parts = [batch_price(CashflowMatrix.from_timelines(tls[i:i + chunk]), ys[i:i + chunk])
                 for i in range(0, len(tls), chunk)]
        assert np.array_equal(np.concatenate(parts), whole)


def test_batch_yield_is_chunk_invariant_bitwise():
    tls, ys = _universe(120)
    m = CashflowMatrix.from_timelines(tls)
    dirty = batch_price(m, ys)
    whole = batch_yield(m, dirty)
    parts = np.concatenate([batch_yield(CashflowMatrix.from_timelines(tls[i:i + 9]), dirty[i:i + 9])
                            for i in range(0, len(tls), 9)])
    assert np.array_equal(parts, whole)


def test_sample_generator_is_seed_deterministic():
    a = generate_term_sheets(50, seed=3, asof=SETTLE)
    b = generate_term_sheets(50, seed=3, asof=SETTLE)
    c = generate_term_sheets(50, seed=4, asof=SETTLE)
    assert a == b and a != c
