"""Source-independent population and tail-denominator controls for #2007."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from analytics.mc import engine
from analytics.mc.aggregate import aggregate_trials


def _aggregate(rows: list[Mapping[str, Any]]) -> Any:
    return aggregate_trials(
        trial_metrics=rows,
        base_config={},
        param_names=["x"],
        samples=np.zeros((len(rows), 1)),
        meta={"n_trials": len(rows)},
        percentiles=[10, 50, 90],
    )


def test_ordered_vector_preserves_excluded_worst_and_denominators() -> None:
    result = _aggregate(
        [
            {"equity_irr": 0.1, "project_npv": 10},
            {"equity_irr": None, "project_npv": 20},
            {"equity_irr": 0.3, "project_npv": 30},
            {"equity_irr": float("nan"), "project_npv": 40},
            {"project_npv": 50},
        ]
    )
    assert result.summary["equity_irr"]["percentiles"] == {
        10: None,
        50: None,
        90: pytest.approx(0.22),
    }
    assert result.summary["project_npv"]["percentiles"] == {10: 14, 50: 30, 90: 46}
    population = result.metadata["trial_population"]
    assert population["requested_count"] is None
    assert population["effective_count"] == 5
    assert population["evaluation_exception_count"] is None
    assert population["failed_or_degraded_count"] == 1
    stats = result.metadata["statistic_population"]
    assert stats["equity_irr"]["mean_count"] == 2
    assert stats["equity_irr"]["percentile_population_count"] == 5
    assert stats["equity_irr"]["percentile_basis"] == "excluded_trials_ranked_worst"
    assert stats["project_npv"]["percentile_direction"] == "raw"
    assert stats["project_npv"]["mean_count"] == 5
    json.dumps(result.metadata, allow_nan=False)


def test_undefined_and_toy_observations_have_explicit_population() -> None:
    result = _aggregate(
        [
            {"equity_irr": None, "project_npv": 10},
            {"equity_irr": None, "project_npv": 20, "_toy_fallback": True},
        ]
    )
    stats = result.metadata["statistic_population"]
    assert stats["equity_irr"]["percentile_basis"] == "unavailable"
    assert stats["equity_irr"]["percentile_population_count"] == 0
    assert stats["project_npv"]["defined_toy_count"] == 1
    assert result.metadata["trial_population"]["toy_count"] == 1
    assert result.metadata["trial_population"]["nondegraded_count"] == 1


def test_tail_ties_exclusions_and_toy_counts_preserve_numeric_results() -> None:
    rows: list[Mapping[str, Any]] = [
        {"project_npv": 1, "equity_irr": None},
        {"project_npv": 1, "_toy_fallback": True},
        {"project_npv": 1},
        {"project_npv": 9},
        {"project_npv": "5"},
        {"project_npv": float("nan")},
        {},
    ]
    coverage: dict[str, Any] = {}
    result = engine._tail_risk(rows, 0.75, coverage=coverage)
    assert result == engine._tail_risk(rows, 0.75)
    assert result["project_npv"] == {"var": 1.0, "cvar": 1.0}
    assert coverage["raw_quantile_probability"] == 0.25
    facts = coverage["metrics"]["project_npv"]
    assert facts["finite_count"] == 4
    assert facts["excluded_count"] == 3
    assert facts["tail_count"] == 3
    assert facts["finite_toy_count"] == facts["tail_toy_count"] == 1
    assert coverage["metrics"]["equity_irr"]["status"] == "unavailable"
    assert "equity_irr" not in result
    json.dumps(coverage, allow_nan=False)


@pytest.mark.parametrize("missing", [False, True])
def test_sobol_fixed_stress_populations(
    monkeypatch: pytest.MonkeyPatch, missing: bool
) -> None:
    scenario = (
        Path(__file__).resolve().parents[2]
        / "scenarios/dutchbay_lendercase_2025Q4.yaml"
    )
    cfg = yaml.safe_load(scenario.read_text())
    cfg["monte_carlo"].update(
        sampler="sobol", fixed_debt_stress=True, allow_toy_fallback=True
    )
    monkeypatch.setattr(
        engine,
        "evaluate_with_overrides",
        lambda **kwargs: {"kpis": {"dscr_min": 1.3}, "debt_result": {}},
    )
    values = iter([1.5, 1.1, 1.2, None if missing else 1.3, 1.4])
    monkeypatch.setattr(
        engine, "_trial_fixed_debt_min_dscr", lambda *args: next(values)
    )
    result = engine.MonteCarloEngine(cfg, seed=1).run(n_trials=3)
    pop = result.metadata["trial_population"]
    assert pop["requested_count"] == 3
    assert pop["effective_count"] == 4
    assert pop["evaluation_exception_count"] == 0
    fixed = result.metadata["fixed_debt_stress"]
    assert fixed["requested_trial_count"] == 3
    assert fixed["effective_trial_count"] == 4
    assert fixed["complete_coverage_count"] == (3 if missing else 4)
    assert fixed["breach_denominator_count"] == (None if missing else 4)
    if missing:
        assert fixed["n_requested"] == 4  # preserved legacy effective alias
        assert "breach_probability" not in fixed
    else:
        assert fixed["percentile_direction"] == "raw"
        assert fixed["min_dscr_p50"] == pytest.approx(1.25)
