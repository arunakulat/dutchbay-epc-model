"""A global sensitivity result says what its numbers mean (#1991, R09).

It gives each metric's unit, how to read the indices and the drivers the run held at base,
and it refuses a metric name that the evaluator does not return.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Mapping

import numpy as np
import pytest

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.scenario_loader import load_scenario_config
from analytics.sensitivity import global_sa
from analytics.sensitivity.global_sa import (
    INDEX_SCALES,
    UNIT_NOT_RECORDED,
    GlobalSAProblem,
    build_problem,
    run_morris,
    run_pawn,
    run_sobol,
)
from app.services.report_global_sa import compute_report_global_sa

pytest.importorskip("SALib")

ROOT = Path(__file__).resolve().parents[2]
WIND = ROOT / "scenarios" / "mullikulam_2x50mw_mannar.yaml"
BATTERY = ROOT / "scenarios" / "nso250_ltl_unit_base.yaml"
PROBLEM = GlobalSAProblem(names=["a", "b"], bounds=[(0.0, 1.0), (0.0, 2.0)])
RUNS = {
    "sobol": lambda **kw: run_sobol(n=8, **kw),
    "morris": lambda **kw: run_morris(n_trajectories=4, **kw),
    "pawn": lambda **kw: run_pawn(n=32, **kw),
}


def _model(overrides: Mapping[str, float]) -> Dict[str, Any]:
    value = overrides["a"] + 2 * overrides["b"]
    return {"project_npv": 1e6 * value, "project_irr": 0.01 * value, "y": value}


@pytest.mark.parametrize("method", sorted(RUNS))
def test_every_method_states_units_and_how_to_read_its_indices(method: str) -> None:
    result = RUNS[method](
        problem=PROBLEM,
        evaluate_fn=_model,
        metrics=("project_npv", "project_irr", "y"),
    )
    assert result["response_units"] == {
        "project_npv": "usd",
        "project_irr": "pct",
        "y": UNIT_NOT_RECORDED,
    }
    assert result["index_scale"] == INDEX_SCALES[method]
    assert result["drivers_not_varied"] == {}


@pytest.mark.parametrize("method", sorted(RUNS))
def test_a_metric_the_model_does_not_return_is_refused_after_one_run(
    method: str,
) -> None:
    calls = []

    def _counted(overrides: Mapping[str, float]) -> Dict[str, Any]:
        calls.append(overrides)
        return _model(overrides)

    with pytest.raises(ValueError, match=r"unknown metric\(s\) \['project_ir'\]"):
        RUNS[method](
            problem=PROBLEM, evaluate_fn=_counted, metrics=("project_npv", "project_ir")
        )
    assert len(calls) == 1


def test_an_undefined_metric_of_the_contract_is_not_a_mistake() -> None:
    """The engine leaves an undefined IRR out of its result; that is not a wrong name."""
    result = run_morris(
        problem=PROBLEM,
        evaluate_fn=lambda o: {"project_npv": o["a"]},
        metrics=("project_npv", "project_irr"),
        n_trajectories=4,
    )
    assert result["metrics"]["project_irr"]["nan_poisoned"] is True


def test_every_result_of_the_engine_is_a_known_name_on_every_project() -> None:
    """A name is accepted whatever the first row holds, so no project can refuse it."""
    returned: set[str] = set()
    for name in (
        "dutchbay_equitycase_2025Q4",  # equity pays back
        "blue_whale_solar_bess_lot5b_2026",  # a hybrid with a price-indexed tariff
        "ceb_bess_10mw_capacity_charge",  # storage alone
        "mullikulam_2x50mw_mannar",
    ):
        path = str(ROOT / "scenarios" / f"{name}.yaml")
        returned |= set(evaluate_with_overrides(path, overrides={}))
    assert "equity_payback_period_years" in returned
    global_sa._refuse_unknown_metrics({}, sorted(returned))


def test_a_payback_that_never_comes_is_undefined_not_unknown() -> None:
    """Mullikulam's equity never pays back, so the engine leaves the figure out."""
    result = run_morris(
        str(WIND),
        params=[
            {"name": "tariff.lkr_per_kwh", "low": 20.0, "high": 21.0},
            {"name": "project.capacity_factor", "low": 0.30, "high": 0.31},
        ],
        metrics=("equity_payback_period_years",),
        n_trajectories=2,
    )
    block = result["metrics"]["equity_payback_period_years"]
    assert block["nan_poisoned"] is True
    assert result["response_units"] == {"equity_payback_period_years": "years"}


def test_morris_effects_are_in_the_metrics_unit_over_the_whole_range() -> None:
    """``b`` runs over 2.0, so its effect on y = a + 2b is 4.0, not the slope 2.0."""
    drivers = run_morris(
        problem=PROBLEM, evaluate_fn=_model, metrics=("y",), n_trajectories=4
    )["metrics"]["y"]["drivers"]
    assert np.isclose(drivers["a"]["mu_star"], 1.0)
    assert np.isclose(drivers["b"]["mu_star"], 4.0)


@pytest.mark.parametrize("path", [WIND, BATTERY], ids=["wind", "battery"])
def test_drivers_without_a_range_are_listed_for_any_scenario(path: Path) -> None:
    config = load_scenario_config(path)
    params = [
        {"name": "capex.usd_total", "low": 1.0, "high": 2.0},
        {"name": "opex.usd_per_year", "low": 1.0, "high": 2.0},
        {"name": "fx.start_lkr_per_usd", "distribution": "fx_calibrated"},
    ]
    problem = build_problem(str(path), params=params, config=config)
    assert "calibrated" in problem.not_varied["fx.start_lkr_per_usd"]
    assert "tax.corporate_tax_rate" in problem.not_varied
    assert "capex.usd_total" not in problem.not_varied


def test_the_report_block_carries_the_unit_and_the_list() -> None:
    def _runner(path: str, **kwargs: Any) -> Mapping[str, Any]:
        problem = GlobalSAProblem(
            names=PROBLEM.names, bounds=PROBLEM.bounds, not_varied={"c": "no range"}
        )
        return run_morris(problem=problem, evaluate_fn=_model, **kwargs)

    block = compute_report_global_sa({}, metric="project_npv", runner=_runner)
    assert block is not None
    assert (block.metric_label, block.metric_unit) == ("Project NPV", "usd")
    assert block.drivers_not_varied == {"c": "no range"}
