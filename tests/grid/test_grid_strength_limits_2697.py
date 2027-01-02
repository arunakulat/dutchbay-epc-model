"""The grid strength limits are the scenario's own, or named shared ones (ARCH-01, #2697).

Eight scenarios state ``grid.scr.gfl_min`` and ``gfl_comfortable``. The screens did not read
them and judged every project against 2, 5 and 3 written in the code.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from analytics.grid.capabilities.bess import screen_bess_capability
from analytics.grid.evaluate_grid import evaluate_grid
from analytics.grid.hybrid.poc_aggregation import aggregate_poc_capability
from analytics.grid.screening_defaults import grid_strength_limits
from app.reports.grid_screening_emit import (
    EMT_CONFIRMATION_STAMP,
    build_grid_screening_model,
    render_grid_screening_html,
)

#: Two projects at one ratio, 2.5, that state different limits.
CAUTIOUS = {"gfl_min": 3.0, "gfl_comfortable": 5.0}
TOLERANT = {"gfl_min": 1.5, "gfl_comfortable": 2.2, "emt_confirmation_below": 1.8}


def _grid(scr: Any = None, *, ratio: float = 2.5, **extra: Any) -> Dict[str, Any]:
    grid: Dict[str, Any] = {
        "study_enabled": True,
        "poc_voltage_kv": 132.0,
        "source_fault_level_mva": 100.0 * ratio,
        "source_rx": 0.1,
        "connection_r_ohm": 0.0,
        "connection_x_ohm": 0.0,
        "plant_rating_mva": 100.0,
        "poc": {"nominal_kv": 132.0, "plant_rated_mva": 100.0},
        "gridcode": {"pf_range": [-0.95, 0.95]},
        **extra,
    }
    if scr is not None:
        grid["scr"] = scr
    return grid


def _strength(scr: Any) -> Any:
    return evaluate_grid(
        {"grid": _grid(scr)}, use_pandapower=False, run_reactive=False
    ).strength


@pytest.mark.parametrize(
    ("scr", "band", "emt"),
    [(CAUTIOUS, "weak", True), (TOLERANT, "strong", False), (None, "marginal", True)],
)
def test_the_screen_judges_against_the_stated_limits(
    scr: Any, band: str, emt: bool
) -> None:
    result = _strength(scr)
    assert result.scr == pytest.approx(2.5)
    assert (result.scr_band, result.emt_confirmation_required) == (band, emt)


def test_a_run_names_the_shared_figures_that_it_used() -> None:
    assert "ASSUMED" not in _strength(TOLERANT).notes
    assert "scr_emt_confirmation_below = 3" in _strength(CAUTIOUS).notes
    assert "scr_weak_below" not in _strength(CAUTIOUS).notes
    notes = _strength(None).notes
    for text in ("scr_weak_below = 2", "scr_strong_above = 5"):
        assert text in notes


@pytest.mark.grid
def test_the_pandapower_worker_receives_the_limits() -> None:
    pytest.importorskip("pandapower")
    grid = _grid({**CAUTIOUS, "gfl_comfortable": 40.0}, connection_x_ohm=0.1)
    result = evaluate_grid({"grid": grid}, run_reactive=False).strength
    assert result.method == "pandapower_iec60909"
    assert "40 (strong above)" in result.notes


@pytest.mark.parametrize(
    ("scr", "band"), [(CAUTIOUS, "weak"), (TOLERANT, "strong"), (None, "marginal")]
)
def test_the_shared_connection_screen_uses_the_same_limits(scr: Any, band: str) -> None:
    resource = {
        "name": "wind",
        "tech": "wind",
        "converter_type": "type4_full_converter",
        "rated_mva": 100.0,
        "pf_range": [-0.95, 0.95],
    }
    result = aggregate_poc_capability({"grid": _grid(scr, resources=[resource])})
    assert result.composite_scr == pytest.approx(2.5)
    assert result.scr_band == band
    assert ("ASSUMED" in result.notes) is (scr is not TOLERANT)


@pytest.mark.parametrize(("scr", "band"), [(CAUTIOUS, "weak"), (TOLERANT, "strong")])
def test_the_battery_screen_uses_the_same_limits(scr: Any, band: str) -> None:
    grid = _grid(
        scr,
        type="bess",
        rated_mva=100.0,
        q_rated_mvar=30.0,
        sc_contribution_pu=0.0,
        pf_range=[-0.95, 0.95],
        soh_curve={1: 1.0, 15: 0.8},
        connection_x_ohm=0.001,
    )
    strength, _ = screen_bess_capability(grid, use_pandapower=False)
    assert strength.scr_band == band


def test_a_grid_that_states_no_limit_gets_the_shared_ones() -> None:
    limits = grid_strength_limits(None)
    assert limits == grid_strength_limits({"scr": {}})
    assert (
        limits.weak_below,
        limits.strong_above,
        limits.emt_confirmation_below,
    ) == (2.0, 5.0, 3.0)


def test_a_weak_grid_always_needs_emt_confirmation() -> None:
    limits = grid_strength_limits({"scr": {"gfl_min": 4.0, "gfl_comfortable": 6.0}})
    assert limits.emt_confirmation_below == 4.0
    assert limits.shared_figures == ()


@pytest.mark.parametrize(
    ("scr", "message"),
    [
        ([3.0, 5.0], "must be a mapping"),
        ({"gfl_min": True}, "gfl_min must be a number above zero"),
        ({"gfl_min": "3"}, "gfl_min must be a number above zero"),
        ({"gfl_comfortable": 0}, "gfl_comfortable must be a number above zero"),
        ({"emt_confirmation_below": float("nan")}, "must be a number above zero"),
        ({"gfl_min": 6.0}, "state both"),
        ({**CAUTIOUS, "emt_confirmation_below": 2.0}, "must not be below"),
    ],
)
def test_limits_that_cannot_be_used_are_refused(scr: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        grid_strength_limits({"scr": scr})


def test_the_report_states_the_limits_of_the_run() -> None:
    def model(scr: Any) -> Any:
        return build_grid_screening_model(
            {"grid": _grid(scr)},
            scenario_variant="any",
            generated_at="2020-01-01T00:00:00",
            use_pandapower=False,
        )

    stated = model({"gfl_min": 4.0, "gfl_comfortable": 6.0})
    assert "< 4)" in stated.emt_confirmation_stamp
    html = render_grid_screening_html(stated)
    assert "4 (weak below), 6 (strong above)" in html
    assert model(None).emt_confirmation_stamp == EMT_CONFIRMATION_STAMP
