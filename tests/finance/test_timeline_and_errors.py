"""Minimal tests for the new Timeline skeleton and error hierarchy.

These confirm the foundation modules import and behave as documented.
No interaction with existing engines.
"""

from __future__ import annotations

import pytest

from finance.errors import (
    ConfigurationError,
    ConvergenceError,
    DutchBayError,
    NonUniqueIRR,
)
from finance.period_grid_v14 import ANNUAL, PeriodGrid
from finance.timeline_v14 import Timeline, build_timeline


def test_timeline_annual_basic() -> None:
    tl = build_timeline(construction_periods=2, operating_years=20, has_bridge=True)
    assert isinstance(tl, Timeline)
    assert tl.operating_grid is ANNUAL
    assert tl.total_periods == 2 + 1 + 20
    assert list(tl.operating_period_range()) == list(range(3, 23))
    assert tl.year_index_for_operating_period(0) == 0
    assert tl.year_index_for_operating_period(5) == 5


def test_timeline_quarterly() -> None:
    grid = PeriodGrid(resolution="quarterly", periods_per_year=4)
    tl = build_timeline(
        construction_periods=1, operating_years=5, has_bridge=False, operating_grid=grid
    )
    assert tl.total_periods == 1 + 0 + 20
    assert tl.year_index_for_operating_period(7) == 1


def test_timeline_validation() -> None:
    with pytest.raises(ValueError):
        build_timeline(construction_periods=-1, operating_years=10)
    with pytest.raises(ValueError):
        Timeline(construction_periods=0, has_bridge=False, operating_years=-1)


def test_error_hierarchy() -> None:
    err = ConfigurationError("bad yaml", code="YAML_INVALID")
    assert isinstance(err, DutchBayError)
    assert err.code == "YAML_INVALID"

    conv = ConvergenceError("no root", residual=1e-4, iterations=200)
    assert conv.residual == 1e-4
    assert conv.iterations == 200
    assert isinstance(conv, DutchBayError)

    irr_err = NonUniqueIRR("multiple roots")
    assert irr_err.code == "NonUniqueIRR"
