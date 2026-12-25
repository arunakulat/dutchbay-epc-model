"""Cross-surface MC populations with the merged #2007 producer contract."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from analytics.capital_risk_layer_v14 import (
    _risk_config_from_scenario,
    build_capital_risk_report_from_mc_result,
)
from analytics.casper.casper_payload import _json_safe_cell, build_casper_payload
from analytics.contracts_v14 import MonteCarloResult
from analytics.mc.aggregate import aggregate_trials
from analytics.mc.exports import CovenantSpec, build_casper_risk_blocks
from app.reports.report_model import WhatIfLenderRiskBlock
from app.reports.what_if_lender_risk_section import (
    WhatIfLenderRiskSettings,
    build_what_if_lender_risk_section,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_CFG = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _result() -> MonteCarloResult:
    return MonteCarloResult(
        iterations=5,
        trials={
            "project_irr": [0.1, None, 0.3, None, None],
            "dscr_min": [1.1, 1.4, 1.3, None, 1.5],
        },
        metadata={
            "trial_population": {
                "schema": "dutchbay.mc.trial_population.v1",
                "requested_count": 3,
                "effective_count": 5,
                "toy_count": 1,
            },
            "statistic_population_schema": "dutchbay.mc.statistic_population.v1",
            "statistic_population": {
                "project_irr": {
                    "mean_count": 2,
                    "percentile_population_count": 5,
                    "defined_toy_count": 1,
                    "percentile_basis": "excluded_trials_ranked_worst",
                    "percentile_direction": "raw",
                },
                "dscr_min": {
                    "mean_count": 4,
                    "percentile_population_count": 4,
                    "defined_toy_count": 0,
                    "percentile_basis": "defined_trials",
                    "percentile_direction": "raw",
                },
            },
            "var_confidence": 0.75,
            "var_cvar": {"project_irr": {"var": 0.15, "cvar": 0.1}},
            "var_cvar_coverage": {
                "schema": "dutchbay.mc.tail_population.v1",
                "confidence": 0.75,
                "metrics": {
                    "project_irr": {
                        "finite_count": 2,
                        "tail_count": 1,
                        "finite_toy_count": 1,
                    }
                },
            },
            "fixed_debt_stress": {
                "status": "unavailable",
                "reason": "incomplete_coverage",
                "effective_trial_count": 5,
                "complete_coverage_count": 4,
                "breach_denominator_count": None,
            },
        },
    )


def test_json_and_csv_denominator_and_direction_agree() -> None:
    result = _result()
    blocks = build_casper_risk_blocks(result)
    payload = build_casper_payload(scenario="synthetic", monte_carlo=result)
    json.dumps(payload, allow_nan=False)
    mc = payload["monte_carlo"]
    assert mc["trial_population"]["effective_count"] == 5
    assert mc["statistic_population"]["project_irr"]["percentile_direction"] == "raw"
    assert mc["var_cvar_coverage"]["metrics"]["project_irr"]["tail_count"] == 1
    assert mc["fixed_debt_stress"]["breach_denominator_count"] is None
    assert (
        payload["mc_risk"]["population_disclosure"] == blocks["population_disclosure"]
    )
    rows = {r["metric"]: r for r in payload["mc_risk"]["lender_risk_table"]}
    irr = rows["Project IRR"]
    assert irr["P90"] is None and irr["P50"] is None
    assert irr["mean"] == pytest.approx(0.2)
    assert type(irr["mean_count"]) is int and irr["mean_count"] == 2
    assert (
        type(irr["percentile_population_count"]) is int
        and irr["percentile_population_count"] == 5
    )
    assert irr["percentile_direction"] == "exceedance"
    assert type(irr["defined_toy_count"]) is int and irr["defined_toy_count"] == 1
    # The bare-name scenario states no covenant, so its payload counts no breach.
    assert not any(metric.startswith("Prob(") for metric in rows)
    stated = build_casper_risk_blocks(result, covenant=CovenantSpec(dscr_floor=1.30))
    table = stated["lender_risk_table"].to_dict(orient="records")
    rows = {
        r["metric"]: {k: _json_safe_cell(k, v) for k, v in r.items()} for r in table
    }
    assert rows["Prob(DSCR < 1.30)"]["mean"] == pytest.approx(0.25)
    assert (
        type(rows["Prob(DSCR < 1.30)"]["mean_count"]) is int
        and rows["Prob(DSCR < 1.30)"]["mean_count"] == 4
    )
    assert rows["Prob(DSCR < 1.30)"]["percentile_population_count"] is None
    raw_json = json.dumps(payload, allow_nan=False)
    assert '"percentile_population_count": 5' in raw_json
    assert '"percentile_population_count": 5.0' not in raw_json
    csv = blocks["lender_risk_table"].to_csv(index=False)
    assert (
        "percentile_population_count" in csv and "excluded_trials_ranked_worst" in csv
    )


def test_legacy_no_metadata_does_not_invent_toy_count() -> None:
    result = MonteCarloResult(trials={"dscr_min": [None, None]})
    payload = build_casper_payload(scenario="synthetic", monte_carlo=result)
    json.dumps(payload, allow_nan=False)
    assert "trial_population" not in payload["monte_carlo"]
    rows = payload["mc_risk"]["lender_risk_table"]
    assert all(r["mean"] is None and r["defined_toy_count"] is None for r in rows)


def test_mismatching_engine_population_fails_loud() -> None:
    result = _result()
    result.metadata["statistic_population"]["project_irr"]["mean_count"] = 3
    with pytest.raises(ValueError, match="population disagrees"):
        build_casper_risk_blocks(result)


def test_unavailable_fixed_debt_never_republishes_stale_values() -> None:
    result = _result()
    result.metadata["fixed_debt_stress"].update(
        breach_probability=0.0, min_dscr_p50=1.3, breach_denominator_count=4
    )
    payload = build_casper_payload(scenario="synthetic", monte_carlo=result)
    fixed = payload["monte_carlo"]["fixed_debt_stress"]
    assert fixed["breach_probability"] is None
    assert fixed["min_dscr_p50"] is None
    assert fixed["breach_denominator_count"] is None
    assert result.metadata["fixed_debt_stress"]["breach_probability"] == 0.0


def test_live_2007_aggregate_trials_handoff_to_all_2008_consumers(
    tmp_path: Path,
) -> None:
    """Real merged #2007 aggregate_trials output flows cleanly into CASPER, CapitalRisk, and What-If."""
    n = 1000
    trial_metrics: list[Mapping[str, Any]] = []
    for idx in range(n):
        irr_val: float | None = None if idx < 200 else 0.02 + 0.0001 * idx
        trial_metrics.append(
            {
                "project_irr": irr_val,
                "equity_irr": irr_val,
                "project_npv": -40_000_000.0 + 10_000.0 * idx,
                "equity_npv": -50_000_000.0 + 10_000.0 * idx,
                "dscr_min": 1.15 + 0.0005 * idx,
                "llcr": 1.20 + 0.0004 * idx,
                "plcr": 1.25 + 0.0004 * idx,
            }
        )
    mc = aggregate_trials(
        trial_metrics=trial_metrics,
        base_config={},
        param_names=["x"],
        samples=np.zeros((n, 1)),
        meta={
            "n_trials": n,
            "n_trials_requested": 997,
            "toy_fallback_count": 0,
            "allow_toy_fallback": False,
        },
        percentiles=[5, 10, 50, 90, 95],
    )
    mc.metadata["fixed_debt_stress"] = {
        "status": "unavailable",
        "reason": "incomplete_coverage",
        "effective_trial_count": n,
        "complete_coverage_count": n - 2,
        "breach_denominator_count": None,
    }
    payload = build_casper_payload(scenario="live_2007_handoff", monte_carlo=mc)
    serialized = json.dumps(payload, allow_nan=False)
    assert '"percentile_population_count": 1000' in serialized
    casper_pop = payload["monte_carlo"]["trial_population"]
    assert casper_pop["requested_count"] == 997
    assert casper_pop["effective_count"] == 1000
    assert casper_pop["toy_count"] == 0
    rows = {r["metric"]: r for r in payload["mc_risk"]["lender_risk_table"]}
    assert type(rows["Project IRR"]["mean_count"]) is int
    assert rows["Project IRR"]["mean_count"] == 800
    assert type(rows["Project IRR"]["percentile_population_count"]) is int
    assert rows["Project IRR"]["percentile_population_count"] == 1000
    assert rows["Project IRR"]["percentile_basis"] == "excluded_trials_ranked_worst"
    assert rows["Project IRR"]["percentile_direction"] == "exceedance"

    cr = build_capital_risk_report_from_mc_result(
        mc, tmp_path, risk_config=_risk_config_from_scenario(str(LENDER_CFG))
    )
    cr_pop = cr.engine_population_disclosure["trial_population"]
    assert cr_pop["requested_count"] == 997
    assert cr_pop["effective_count"] == 1000
    assert cr_pop["toy_count"] == 0
    assert (
        cr.engine_population_disclosure["fixed_debt_stress"]["status"] == "unavailable"
    )

    scenario_cfg = yaml.safe_load(LENDER_CFG.read_text(encoding="utf-8"))
    block = build_what_if_lender_risk_section(
        LENDER_CFG,
        scenario_cfg,
        WhatIfLenderRiskSettings(enabled=True, what_if_dir=None, mc_trials=n),
        mc_result=mc,
    )
    assert isinstance(block, WhatIfLenderRiskBlock)
    assert block.casper_lender_risk is not None
    what_if_pop = block.casper_lender_risk.population_disclosure["trial_population"]
    assert what_if_pop["requested_count"] == 997
    assert what_if_pop["effective_count"] == 1000
    assert what_if_pop["toy_count"] == 0
    what_if_irr = next(
        r for r in block.casper_lender_risk.rows if r.metric == "Project IRR"
    )
    assert what_if_irr.mean_count == 800
    assert what_if_irr.percentile_population_count == 1000


def test_casper_json_safe_cell_refuses_non_integer_count() -> None:
    from analytics.casper.casper_payload import _json_safe_cell

    assert _json_safe_cell("percentile_population_count", 5.0) == 5
    assert type(_json_safe_cell("percentile_population_count", 5.0)) is int
    with pytest.raises(ValueError, match="Non-integer value"):
        _json_safe_cell("percentile_population_count", 5.5)
    with pytest.raises(ValueError, match="Boolean value"):
        _json_safe_cell("percentile_population_count", True)
    with pytest.raises(ValueError, match="Non-integer value"):
        _json_safe_cell("mean_count", -5.0)


def test_export_population_strict_int_rejects_bool_and_float() -> None:
    from analytics.mc.exports import _export_population

    coverage = {"defined_trials": 1, "total_trials": 1, "unavailable_trials": 0}
    for bad_field, bad_val in (
        ("mean_count", True),
        ("mean_count", 1.0),
        ("percentile_population_count", True),
        ("percentile_population_count", 1.0),
    ):
        facts: dict[str, Any] = {
            "mean_count": 1,
            "percentile_population_count": 1,
            "defined_toy_count": 0,
        }
        facts[bad_field] = bad_val
        mc = MonteCarloResult(
            scenario_name="strict_int",
            iterations=1,
            failed_iterations=0,
            metadata={
                "statistic_population_schema": "dutchbay.mc.statistic_population.v1",
                "statistic_population": {"dscr_min": facts},
            },
        )
        with pytest.raises(ValueError, match="disagrees with exported trials"):
            _export_population(mc, "dscr_min", coverage, ranked=False)


def test_what_if_population_count_strict_int_guards() -> None:
    from app.reports.what_if_lender_risk_section import _population_count

    assert _population_count(None) is None
    assert _population_count(float("nan")) is None
    assert _population_count(0) == 0
    assert _population_count(12) == 12
    assert _population_count(12.0) == 12
    assert type(_population_count(12.0)) is int

    for bad in (True, False, -1, -1.0, 1.5, float("inf"), float("-inf"), "12"):
        with pytest.raises(ValueError, match="invalid CASPER population count"):
            _population_count(bad)
