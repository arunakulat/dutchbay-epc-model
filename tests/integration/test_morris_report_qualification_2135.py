"""Positive and negative Morris report-qualification oracles (#2135)."""

from __future__ import annotations

from typing import Any, Mapping

from analytics.sensitivity.global_sa import run_morris
from app.services.report_global_sa import compute_report_global_sa


def _analytical_scenario() -> dict[str, Any]:
    return {
        "monte_carlo": {
            "parameters": [
                {"name": "tariff.lkr_per_kwh", "low": 10.0, "high": 20.0},
                {"name": "opex.usd_per_year", "low": 1.0, "high": 2.0},
            ]
        }
    }


def test_compute_report_global_sa_positive_analytical_oracle() -> None:
    """Finite analytical model ranks the dominant driver first with exact run count."""

    def _linear_eval(params: Mapping[str, float]) -> dict[str, float]:
        irr = 3.0 * float(params["tariff.lkr_per_kwh"]) + float(
            params["opex.usd_per_year"]
        )
        return {"project_irr": irr}

    def _runner(config_path: str, **kwargs: Any) -> dict[str, Any]:
        return run_morris(config_path, evaluate_fn=_linear_eval, **kwargs)

    block = compute_report_global_sa(
        _analytical_scenario(), n_trajectories=8, runner=_runner
    )
    assert block is not None
    assert block.method == "morris"
    assert block.n_runs == 24
    assert [d.name for d in block.drivers] == [
        "tariff.lkr_per_kwh",
        "opex.usd_per_year",
    ]
    assert (block.drivers[0].mu_star or 0.0) > (block.drivers[1].mu_star or 0.0)


def test_compute_report_global_sa_negative_poisoned_irr_oracle() -> None:
    """Majority-nonfinite trajectories trigger nan_poisoned omission (no zero table)."""

    row_index = 0
    metric: dict[str, Any] = {}

    def _poisoned_eval(params: Mapping[str, float]) -> dict[str, float | None]:
        nonlocal row_index
        trajectory, row = divmod(row_index, 3)  # Two drivers plus the start row.
        row_index += 1
        if trajectory < 5 and row == 0:
            return {"project_irr": None}
        return {
            "project_irr": 3 * params["tariff.lkr_per_kwh"]
            + params["opex.usd_per_year"]
        }

    def _runner(config_path: str, **kwargs: Any) -> dict[str, Any]:
        result = run_morris(config_path, evaluate_fn=_poisoned_eval, **kwargs)
        metric.update(result["metrics"]["project_irr"])
        return result

    block = compute_report_global_sa(
        _analytical_scenario(), n_trajectories=8, runner=_runner
    )
    assert row_index == 24
    assert metric["nan_poisoned"] is True
    assert metric["flat_metric"] is False
    assert metric["coverage"]["n_nonfinite_rows"] == 5
    assert metric["coverage"]["n_retained_trajectories"] == 3
    assert metric["coverage"]["n_analyzed_rows"] == 0
    assert block is None
