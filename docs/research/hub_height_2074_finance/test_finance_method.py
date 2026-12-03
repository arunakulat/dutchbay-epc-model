"""Synthetic and real-gateway verification, no actual project data."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from finance_method import (
    Basis,
    Candidate,
    evaluate_candidate,
    pareto,
    validate_basis,
    validate_result,
)

from analytics.evaluation_v14 import evaluate_with_overrides

BASIS = Basis("synthetic-fixed-rate", 0.10)
BASE = Candidate("base", 120_000_000.0, 45.0)


@pytest.fixture(scope="module")
def config() -> dict[str, Any]:
    raw = yaml.safe_load(
        (Path(__file__).resolve().parents[3] / "scenarios/example_a.yaml").read_text()
    )
    assert isinstance(raw, dict)
    raw["wacc"] = {
        "mode": "fixed",
        "discount_rate": 0.10,
        "drives_discount_rate": True,
        "prudential_spread_bps": 100,
    }
    return raw


@pytest.fixture(scope="module")
def full(config: dict[str, Any]) -> dict[str, Any]:
    return evaluate_with_overrides(raw_config=config, return_full_result=True)


def test_missing_wacc_refused_before_gateway(config: dict[str, Any]) -> None:
    raw = deepcopy(config)
    del raw["wacc"]
    with pytest.raises(ValueError, match="explicit WACC"):
        evaluate_candidate(raw, BASE, BASIS)


def test_wrong_or_decorative_rate(config: dict[str, Any]) -> None:
    raw = deepcopy(config)
    raw["wacc"]["drives_discount_rate"] = False
    with pytest.raises(ValueError, match="drive"):
        validate_basis(raw, BASIS)
    raw["wacc"]["drives_discount_rate"] = True
    raw["wacc"]["discount_rate"] = 0.11
    with pytest.raises(ValueError, match="WACC rate"):
        validate_basis(raw, BASIS)


def test_actual_gateway_and_cost_tradeoff(
    config: dict[str, Any], full: dict[str, Any]
) -> None:
    base = validate_result(full, BASE, BASIS)
    # Actual kernel, not a mocked NPV. Same energy, more capex.
    higher = evaluate_candidate(
        config, Candidate("costlier", 125_000_000.0, 45.0), BASIS
    )
    assert higher.project_npv_usd < base.project_npv_usd
    assert higher.config_sha256 != base.config_sha256
    assert base.equity_irr == pytest.approx(
        full["equity_distribution"]["equity_summary"]["equity_irr"]
    )
    assert base.equity_irr != 0.0


@pytest.mark.parametrize("status", ["disabled", "failed", "defaulted"])
def test_waterfall_not_computed(full: dict[str, Any], status: str) -> None:
    result = deepcopy(full)
    result["equity_distribution"]["status"] = status
    result["kpis"]["equity_irr"] = 0.0
    with pytest.raises(ValueError, match="not computed"):
        validate_result(result, BASE, BASIS)


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), True, "0.0"])
def test_invalid_final_irr(full: dict[str, Any], value: Any) -> None:
    result = deepcopy(full)
    result["equity_distribution"]["equity_summary"]["equity_irr"] = value
    result["kpis"]["equity_irr"] = 0.0
    with pytest.raises(ValueError, match="computed equity IRR"):
        validate_result(result, BASE, BASIS)


def test_missing_irr_and_mismatched_placeholder(full: dict[str, Any]) -> None:
    result = deepcopy(full)
    del result["equity_distribution"]["equity_summary"]["equity_irr"]
    with pytest.raises(ValueError, match="computed equity IRR"):
        validate_result(result, BASE, BASIS)
    result = deepcopy(full)
    result["kpis"]["equity_irr"] = 0.0
    with pytest.raises(ValueError, match="equity IRR"):
        validate_result(result, BASE, BASIS)


def test_genuine_zero_not_rejected_by_value_alone(full: dict[str, Any]) -> None:
    # Simulated final payload tests the discriminator, not a cashflow IRR oracle.
    result = deepcopy(full)
    result["equity_distribution"]["equity_summary"]["equity_irr"] = 0.0
    result["kpis"]["equity_irr"] = 0.0
    assert validate_result(result, BASE, BASIS).equity_irr == 0.0


def test_unreliable_irr_refused(full: dict[str, Any]) -> None:
    result = deepcopy(full)
    result["equity_distribution"]["equity_summary"]["equity_irr_ranks_reliably"] = False
    with pytest.raises(ValueError, match="ranking"):
        validate_result(result, BASE, BASIS)


def test_npv_sentinel_rate_drift_and_manifest_refused(full: dict[str, Any]) -> None:
    for key, value, match in (
        ("project_npv", 0.0, "NPV replay"),
        ("discount_rate_used", 0.11, "used discount"),
    ):
        result = deepcopy(full)
        result["kpis"][key] = value
        with pytest.raises(ValueError, match=match):
            validate_result(result, BASE, BASIS)
    result = deepcopy(full)
    result["run_manifest"]["config_sha256"] = "wrong"
    with pytest.raises(ValueError, match="digest"):
        validate_result(result, BASE, BASIS)


def test_pareto_tradeoff_and_basis_refusal(full: dict[str, Any]) -> None:
    base = validate_result(full, BASE, BASIS)
    dominant = replace(
        base, candidate_id="better", project_npv_usd=base.project_npv_usd + 1
    )
    trade = replace(base, candidate_id="safer", min_dscr=base.min_dscr + 1)
    assert {v.candidate_id for v in pareto((base, dominant, trade))} == {
        "better",
        "safer",
    }
    with pytest.raises(ValueError, match="incomparable"):
        pareto((base, replace(trade, basis_id="wrong")))
