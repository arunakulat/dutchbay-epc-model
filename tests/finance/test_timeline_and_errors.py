"""Unit tests for the Timeline skeleton and structured error hierarchy.

Confirms the additive institutional-hardening foundation modules import cleanly,
validate inputs fail-closed, and have no side effects on existing finance engines.
"""

from __future__ import annotations

import pytest

from finance.errors import (
    ConfigurationError,
    ConvergenceError,
    DutchBayError,
    JurisdictionUnsupported,
    NonUniqueIRR,
    ResourceAssessmentError,
)
from finance.period_grid_v14 import ANNUAL, PeriodGrid
from finance.timeline_v14 import Timeline, build_timeline


def test_timeline_annual_basic() -> None:
    tl = build_timeline(construction_periods=2, operating_years=20, has_bridge=True)
    assert isinstance(tl, Timeline)
    assert tl.operating_grid is ANNUAL
    assert tl.operating_periods == 20
    assert tl.total_periods == 2 + 1 + 20
    assert list(tl.operating_period_range()) == list(range(3, 23))
    assert tl.year_index_for_operating_period(0) == 0
    assert tl.year_index_for_operating_period(5) == 5
    assert tl.year_index_for_operating_period(19) == 19


def test_timeline_quarterly() -> None:
    grid = PeriodGrid(resolution="quarterly", periods_per_year=4)
    tl = build_timeline(
        construction_periods=1, operating_years=5, has_bridge=False, operating_grid=grid
    )
    assert tl.operating_periods == 20
    assert tl.total_periods == 1 + 0 + 20
    assert list(tl.operating_period_range()) == list(range(1, 21))
    assert tl.year_index_for_operating_period(0) == 0
    assert tl.year_index_for_operating_period(7) == 1
    assert tl.year_index_for_operating_period(19) == 4


def test_timeline_zero_operating_edge() -> None:
    tl = build_timeline(construction_periods=0, operating_years=0, has_bridge=False)
    assert tl.operating_periods == 0
    assert tl.total_periods == 0
    assert list(tl.operating_period_range()) == []
    with pytest.raises(ValueError, match="out of range"):
        tl.year_index_for_operating_period(0)


def test_timeline_validation() -> None:
    with pytest.raises(ValueError, match="construction_periods"):
        build_timeline(construction_periods=-1, operating_years=10)
    with pytest.raises(ValueError, match="operating_years"):
        Timeline(construction_periods=0, has_bridge=False, operating_years=-1)
    with pytest.raises(ValueError, match="construction_periods"):
        build_timeline(construction_periods=True, operating_years=5)
    with pytest.raises(ValueError, match="operating_years"):
        build_timeline(construction_periods=1, operating_years=False)
    with pytest.raises(ValueError, match="has_bridge"):
        Timeline(
            construction_periods=1,
            has_bridge=1,  # type: ignore[arg-type]
            operating_years=5,
        )
    with pytest.raises(ValueError, match="operating_grid"):
        Timeline(
            construction_periods=1,
            has_bridge=False,
            operating_years=5,
            operating_grid="annual",  # type: ignore[arg-type]
        )

    tl = build_timeline(construction_periods=1, operating_years=3)
    with pytest.raises(ValueError, match="out of range"):
        tl.year_index_for_operating_period(-1)
    with pytest.raises(ValueError, match="out of range"):
        tl.year_index_for_operating_period(3)
    with pytest.raises(ValueError, match="period_index"):
        tl.year_index_for_operating_period(True)


def test_error_hierarchy() -> None:
    err = ConfigurationError("bad yaml", code="YAML_INVALID")
    assert isinstance(err, DutchBayError)
    assert err.code == "YAML_INVALID"
    assert str(err) == "bad yaml"

    conv = ConvergenceError("no root", residual=1e-4, iterations=200)
    assert isinstance(conv, DutchBayError)
    assert conv.code == "ConvergenceError"
    assert conv.residual == 1e-4
    assert conv.iterations == 200

    irr_err = NonUniqueIRR("multiple roots")
    assert isinstance(irr_err, DutchBayError)
    assert irr_err.code == "NonUniqueIRR"

    jur_err = JurisdictionUnsupported("missing pack", code="JUR_MISSING")
    assert isinstance(jur_err, DutchBayError)
    assert jur_err.code == "JUR_MISSING"

    res_err = ResourceAssessmentError("stale assessment")
    assert isinstance(res_err, DutchBayError)
    assert res_err.code == "ResourceAssessmentError"
