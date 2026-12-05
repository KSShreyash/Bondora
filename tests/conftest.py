"""Shared test configuration.

* Test-side Decimal arithmetic runs at the engine's precision (34 digits, half-even),
  so exact-equality invariants compare like with like.
* Hypothesis profiles: ``dev`` (default, randomised exploration) and ``ci`` (derandomised,
  so a reviewer's run is reproducible). Neither profile has a timing deadline, so a slow
  machine cannot cause a flaky failure.
"""

import decimal
import os

import pytest
from hypothesis import settings

from bondora.precision import CONTEXT

settings.register_profile("dev", deadline=None)
settings.register_profile("ci", deadline=None, derandomize=True, print_blob=True)
settings.register_profile("deep", deadline=None, max_examples=1000)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


@pytest.fixture(autouse=True)
def engine_decimal_context():
    with decimal.localcontext(CONTEXT):
        yield
