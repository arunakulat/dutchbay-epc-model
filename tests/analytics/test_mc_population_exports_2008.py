"""Cross-surface MC populations with the prospective #2007 producer contract."""

from __future__ import annotations

import json

import pytest

from analytics.casper.casper_payload import build_casper_payload
from analytics.contracts_v14 import MonteCarloResult
from analytics.mc.exports import build_casper_risk_blocks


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
    assert irr["mean_count"] == 2
    assert irr["percentile_population_count"] == 5
    assert irr["percentile_direction"] == "exceedance"
    assert irr["defined_toy_count"] == 1
    assert rows["Prob(DSCR < 1.30)"]["mean"] == pytest.approx(0.25)
    assert rows["Prob(DSCR < 1.30)"]["mean_count"] == 4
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
