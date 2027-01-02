"""The strength screen judges the lowest fault level that a scenario states (#2697)."""

from __future__ import annotations

from typing import Any

import pytest

from analytics.grid.evaluate_grid import _stated_min_fault_level_mva, evaluate_grid


def _strength(
    stated: Any = None,
    *,
    source: float = 900.0,
    rating: float = 150.0,
    x_ohm: float = 0.0,
    use_pandapower: bool = False,
) -> Any:
    grid = {
        "study_enabled": True,
        "poc_voltage_kv": 132.0,
        "source_fault_level_mva": source,
        "source_rx": 0.1,
        "connection_r_ohm": 0.0,
        "connection_x_ohm": x_ohm,
        "plant_rating_mva": rating,
    }
    if stated is not None:
        grid["thevenin"] = {"short_circuit_mva_min": stated}
    return evaluate_grid(
        {"grid": grid}, use_pandapower=use_pandapower, run_reactive=False
    ).strength


@pytest.mark.parametrize(
    ("source", "rating", "stated", "ratio", "band"),
    [(900.0, 150.0, 600.0, 4.0, "marginal"), (80.0, 10.0, 15.0, 1.5, "weak")],
)
def test_the_stated_lowest_level_governs_for_two_projects(
    source: float, rating: float, stated: float, ratio: float, band: str
) -> None:
    result = _strength(stated, source=source, rating=rating)
    assert _strength(source=source, rating=rating).scr_band == "strong"
    assert result.scr == pytest.approx(ratio)
    assert result.fault_level_poc_mva == stated
    assert result.scr_band == band
    assert f"{stated:g} MVA, governs" in result.notes


def test_a_stated_level_never_raises_the_ratio() -> None:
    plain = _strength(x_ohm=20.0)
    result = _strength(850.0, x_ohm=20.0)
    assert result.scr == plain.scr
    assert "The calculated fault level governs" in result.notes
    assert "governs" not in plain.notes


@pytest.mark.parametrize("stated", [0, -5.0, True, "600", float("nan")])
def test_a_level_that_cannot_be_used_is_refused(stated: Any) -> None:
    with pytest.raises(ValueError, match="min"):
        _strength(stated)


@pytest.mark.parametrize("block", ["600", 600.0, False, []])
def test_a_block_that_is_no_mapping_is_refused(block: Any) -> None:
    with pytest.raises(ValueError, match="grid.thevenin must be a mapping"):
        _stated_min_fault_level_mva({"thevenin": block})


@pytest.mark.grid
def test_the_pandapower_worker_receives_the_stated_level() -> None:
    pytest.importorskip("pandapower")
    result = _strength(600.0, x_ohm=0.5, use_pandapower=True)
    assert result.method == "pandapower_iec60909"
    assert result.scr == pytest.approx(4.0)
