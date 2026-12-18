"""ARCH-01 group cash calendar bounds (#2617)."""

import pytest

from analytics.contracts.ann_c_group_cash_bounds import (
    calendar_year_in_range,
    committed_group_cash_bounds,
    load_group_cash_bounds,
)


def test_committed_bounds_match_fixture_era():
    bounds = committed_group_cash_bounds()
    assert bounds.min_calendar_year == 2023
    assert bounds.max_calendar_year == 9900


def test_calendar_year_in_range_respects_bounds():
    bounds = committed_group_cash_bounds()
    assert calendar_year_in_range(2030, bounds)
    assert not calendar_year_in_range(2022, bounds)
    assert not calendar_year_in_range(9901, bounds)


def test_loader_rejects_invalid_range(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text(
        "schema: dutchbay.ann_c.group_cash_bounds.v1\n"
        "synthetic_only: true\n"
        "min_calendar_year: 3000\n"
        "max_calendar_year: 2000\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must be ints"):
        load_group_cash_bounds(path)
