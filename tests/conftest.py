"""Run test-side Decimal arithmetic at the engine's precision (34 digits, half-even),
so exact-equality invariants compare like with like."""

import decimal

import pytest

from bondora.precision import CONTEXT


@pytest.fixture(autouse=True)
def engine_decimal_context():
    with decimal.localcontext(CONTEXT):
        yield
