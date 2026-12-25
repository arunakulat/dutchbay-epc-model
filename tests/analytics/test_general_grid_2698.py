"""Every scenario gets the two-driver sensitivity grid, or a reason (#2698)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from analytics.emit_selection import STATUS_NOT_RUN, STATUS_RUN, plan_emitters
from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.scenario_loader import load_scenario_config
from analytics.sensitivity import general_grid
from app.reports.interaction_grid_emit import (
    build_interaction_grid_for_scenario,
    emit_interaction_grid_report_from_pipeline,
)

SCENARIOS = Path(__file__).resolve().parents[2] / "scenarios"
FLAG = "emit_interaction_grid"


def _runs(path: Path) -> bool:
    """Whether the scenario gives a result at all; some files are fragments or test inputs."""
    try:
        config = dict(load_scenario_config(str(path)))
        evaluate_with_overrides(config_path=None, raw_config=config, overrides={})
    except Exception:  # noqa: BLE001 - any refusal means there is nothing to sweep
        return False
    return True


RUNNABLE = [path.stem for path in sorted(SCENARIOS.glob("*.yaml")) if _runs(path)]


def _config(name: str) -> dict[str, Any]:
    return dict(load_scenario_config(str(SCENARIOS / f"{name}.yaml")))


def test_the_committed_scenarios_are_covered() -> None:
    assert len(RUNNABLE) > 30


@pytest.mark.parametrize("name", RUNNABLE)
def test_every_scenario_that_runs_has_a_grid(name: str) -> None:
    config = _config(name)
    assert plan_emitters({}, config)[FLAG].status == STATUS_RUN
    grid = build_interaction_grid_for_scenario(SCENARIOS / f"{name}.yaml")
    assert not grid.metadata["base_mismatch"]  # the scenario's own figures are the base
    assert grid.max_abs_interaction > 0
    own_block = "interaction_grid" in config
    assert ("ranges_note" in grid.metadata) is not own_block


@pytest.mark.parametrize(
    ("name", "drivers"),
    [
        ("mullikulam_2x50mw_mannar", ("project.capacity_factor", "tariff.lkr_per_kwh")),
        # Paid for its capacity: neither the capacity factor nor the energy tariff counts.
        ("nso250_ltl_unit_base", ("capex.usd_total", "opex.usd_per_year")),
    ],
)
def test_the_drivers_are_the_ones_that_move_this_project(
    name: str, drivers: tuple[str, str]
) -> None:
    grid = build_interaction_grid_for_scenario(SCENARIOS / f"{name}.yaml")
    assert (grid.param_a_name, grid.param_b_name) == drivers


def test_the_report_says_that_the_ranges_are_general(tmp_path: Path) -> None:
    pages = {}
    for name in ("mullikulam_2x50mw_mannar", "blue_whale_wind_lot5b_2026"):
        written = emit_interaction_grid_report_from_pipeline(
            {"kpis": {"project_irr": 0.05}},
            SCENARIOS / f"{name}.yaml",
            tmp_path / f"{name}.html",
        )
        pages[name] = written.read_text(encoding="utf-8")
    assert "nobody chose them for this project" in pages["mullikulam_2x50mw_mannar"]
    assert "General ranges" not in pages["blue_whale_wind_lot5b_2026"]


def test_a_scenario_with_too_few_drivers_is_listed_with_the_reason() -> None:
    plan = plan_emitters(
        {}, {"capex": {"usd_total": 1e6}, "tariff": {"lkr_per_kwh": 0}}
    )
    assert plan[FLAG].status == STATUS_NOT_RUN
    assert "it states capex.usd_total" in str(plan[FLAG].reason)


def test_drivers_that_move_nothing_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        general_grid,
        "evaluate_with_overrides",
        lambda **_: {"kpis": {"project_irr": 0.1}},
    )
    with pytest.raises(ValueError, match="project.capacity_factor does not move it"):
        general_grid.build_general_interaction_grid(
            _config("dutchbay_lendercase_2025Q4"), scenario_path="x"
        )
