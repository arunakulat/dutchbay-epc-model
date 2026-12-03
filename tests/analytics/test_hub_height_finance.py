"""Real-gateway, independent-oracle, and negative-control tests for CAMP-03D.

Covers ``analytics.hub_height_finance``:
- Default-off config opt-in parity and fail-loud when enabled with missing prerequisites
- Explicit owner-reviewed fixed WACC, prudential spread, valuation date, currency, horizon
- Real canonical gateway invocation (``evaluate_with_overrides``) + independent CFADS NPV replay oracle
- Refusal of fallback-zero/defaulted/unreliable/mismatched equity IRR & manifest drift
- Engineering feasibility before financial ranking (FAIL exclusion, BLOCKED prevents optimum)
- Ranking by common after-tax unlevered project NPV, Pareto frontier, and heterogeneous basis refusal
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from analytics.hub_height_finance import (
    EngineeringGateDisposition,
    FinancialCandidateSpec,
    ValuationBasis,
    compute_pareto_frontier,
    evaluate_financial_candidate,
    hub_height_finance_screening_enabled,
    rank_hub_height_financial_candidates,
    validate_canonical_financial_result,
    validate_valuation_basis,
)

BASIS = ValuationBasis(
    basis_id="SYNTHETIC_FIXED_WACC_10PCT",
    owner_review_ref="OWNER_REVIEW_SYNTHETIC_01",
    discount_rate=0.10,
    prudential_spread_bps=100.0,
    valuation_currency="USD",
    valuation_date="2026-12-03",
    economic_horizon_years=20,
)

BASE_CANDIDATE = FinancialCandidateSpec(
    candidate_id="C_115M_BASE",
    capex_usd=120_000_000.0,
    capacity_factor_pct=45.0,
    engineering_disposition=EngineeringGateDisposition.PASS,
    engineering_evidence_id="EV_ENG_115M_PASS",
)


@pytest.fixture(scope="module")
def strict_config() -> dict[str, Any]:
    raw = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "scenarios/example_a.yaml").read_text()
    )
    assert isinstance(raw, dict)
    raw["wacc"] = {
        "mode": "fixed",
        "discount_rate": 0.10,
        "drives_discount_rate": True,
        "prudential_spread_bps": 100.0,
    }
    raw["hub_height_finance"] = {"enabled": True}
    return raw


@pytest.fixture(scope="module")
def baseline_full_result(strict_config: dict[str, Any]) -> dict[str, Any]:
    return evaluate_with_overrides(raw_config=strict_config, return_full_result=True)


def test_default_off_opt_in_and_fail_loud_missing_basis(
    strict_config: dict[str, Any],
) -> None:
    """Default-off config returns disabled report; enabled without basis fails loud."""
    cfg_off = deepcopy(strict_config)
    del cfg_off["hub_height_finance"]
    assert hub_height_finance_screening_enabled(cfg_off) is False

    disabled = rank_hub_height_financial_candidates(
        config=cfg_off,
        candidates=(BASE_CANDIDATE,),
        baseline_candidate_id="C_115M_BASE",
        basis=None,
    )
    assert disabled.enabled is False
    assert disabled.best is None
    assert disabled.optimum_selection_allowed is False

    with pytest.raises(ValueError, match="ValuationBasis is missing"):
        rank_hub_height_financial_candidates(
            config=strict_config,
            candidates=(BASE_CANDIDATE,),
            baseline_candidate_id="C_115M_BASE",
            basis=None,
        )


def test_basis_validation_refuses_missing_decorative_or_mismatched_wacc(
    strict_config: dict[str, Any],
) -> None:
    """Refuse missing WACC, non-driving WACC, rate drift, and horizon mismatch."""
    cfg = deepcopy(strict_config)
    del cfg["wacc"]
    with pytest.raises(ValueError, match="explicit WACC"):
        validate_valuation_basis(cfg, BASIS)

    cfg = deepcopy(strict_config)
    cfg["wacc"]["drives_discount_rate"] = False
    with pytest.raises(ValueError, match="drive the discount rate"):
        validate_valuation_basis(cfg, BASIS)

    cfg = deepcopy(strict_config)
    cfg["wacc"]["discount_rate"] = 0.11
    with pytest.raises(ValueError, match="WACC discount_rate"):
        validate_valuation_basis(cfg, BASIS)

    with pytest.raises(ValueError, match="economic horizon mismatch"):
        validate_valuation_basis(
            strict_config, replace(BASIS, economic_horizon_years=25)
        )


def test_real_gateway_npv_replay_and_monotonic_cost_energy_responsiveness(
    strict_config: dict[str, Any],
    baseline_full_result: dict[str, Any],
) -> None:
    """Real canonical gateway matches independent CFADS NPV replay and responds to CAPEX/CF."""
    base_val = validate_canonical_financial_result(
        baseline_full_result, BASE_CANDIDATE, BASIS
    )
    costlier = evaluate_financial_candidate(
        strict_config,
        FinancialCandidateSpec(
            candidate_id="C_COSTLIER",
            capex_usd=125_000_000.0,
            capacity_factor_pct=45.0,
            engineering_disposition=EngineeringGateDisposition.PASS,
            engineering_evidence_id="EV_ENG_COSTLIER",
        ),
        BASIS,
    )
    higher_yield = evaluate_financial_candidate(
        strict_config,
        FinancialCandidateSpec(
            candidate_id="C_HIGHER_CF",
            capex_usd=120_000_000.0,
            capacity_factor_pct=47.0,
            engineering_disposition=EngineeringGateDisposition.PASS,
            engineering_evidence_id="EV_ENG_HIGHER_CF",
        ),
        BASIS,
    )

    # Independent monotonicity oracle: higher CAPEX reduces NPV; higher CF increases NPV
    assert costlier.project_npv_usd < base_val.project_npv_usd
    assert higher_yield.project_npv_usd > base_val.project_npv_usd
    assert costlier.config_sha256 != base_val.config_sha256
    assert base_val.finance_eligible is False
    assert base_val.approval_claim is False
    assert base_val.evidence_grade == "SCREENING_ONLY"


@pytest.mark.parametrize("status", ["disabled", "failed", "defaulted"])
def test_refuses_non_computed_equity_waterfall(
    baseline_full_result: dict[str, Any], status: str
) -> None:
    """Fallback-zero or non-computed equity waterfall must fail loud."""
    payload = deepcopy(baseline_full_result)
    payload["equity_distribution"]["status"] = status
    payload["kpis"]["equity_irr"] = 0.0
    with pytest.raises(ValueError, match="not computed"):
        validate_canonical_financial_result(payload, BASE_CANDIDATE, BASIS)


def test_refuses_unreliable_defaulted_mismatched_irr_and_npv_sentinel(
    baseline_full_result: dict[str, Any],
) -> None:
    """Refuse defaulted investment, unreliable IRR, KPI mismatch, NPV sentinel, manifest drift."""
    p_defaulted = deepcopy(baseline_full_result)
    p_defaulted["equity_distribution"]["equity_summary"][
        "equity_investment_source"
    ] = "defaulted"
    with pytest.raises(ValueError, match="defaulted equity investment"):
        validate_canonical_financial_result(p_defaulted, BASE_CANDIDATE, BASIS)

    p_unreliable = deepcopy(baseline_full_result)
    p_unreliable["equity_distribution"]["equity_summary"][
        "equity_irr_ranks_reliably"
    ] = False
    with pytest.raises(ValueError, match="not reliable"):
        validate_canonical_financial_result(p_unreliable, BASE_CANDIDATE, BASIS)

    p_mismatch = deepcopy(baseline_full_result)
    p_mismatch["kpis"]["equity_irr"] = 0.0
    with pytest.raises(ValueError, match="equity IRR parity"):
        validate_canonical_financial_result(p_mismatch, BASE_CANDIDATE, BASIS)

    p_npv_zero = deepcopy(baseline_full_result)
    p_npv_zero["kpis"]["project_npv"] = 0.0
    with pytest.raises(ValueError, match="project NPV replay parity"):
        validate_canonical_financial_result(p_npv_zero, BASE_CANDIDATE, BASIS)

    p_manifest = deepcopy(baseline_full_result)
    p_manifest["run_manifest"]["config_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_canonical_financial_result(p_manifest, BASE_CANDIDATE, BASIS)


def test_engineering_feasibility_gates_ranking_and_blocked_prevents_optimum(
    strict_config: dict[str, Any],
) -> None:
    """FAIL excludes candidate; unresolved BLOCKED prevents optimum designation."""
    c_tall_pass = FinancialCandidateSpec(
        candidate_id="C_125M_PASS",
        capex_usd=122_000_000.0,
        capacity_factor_pct=47.0,
        engineering_disposition=EngineeringGateDisposition.PASS,
        engineering_evidence_id="EV_ENG_125M_PASS",
    )
    c_fail = FinancialCandidateSpec(
        candidate_id="C_150M_FAIL",
        capex_usd=100_000_000.0,
        capacity_factor_pct=60.0,
        engineering_disposition=EngineeringGateDisposition.FAIL,
        engineering_evidence_id="EV_ENG_150M_FAIL",
    )
    c_blocked = FinancialCandidateSpec(
        candidate_id="C_135M_BLOCKED",
        capex_usd=124_000_000.0,
        capacity_factor_pct=48.0,
        engineering_disposition=EngineeringGateDisposition.BLOCKED,
        engineering_evidence_id="EV_ENG_135M_BLOCKED",
    )

    # With FAIL only: complete=True, optimum allowed, C_150M_FAIL excluded despite high CF
    report_complete = rank_hub_height_financial_candidates(
        config=strict_config,
        candidates=(BASE_CANDIDATE, c_tall_pass, c_fail),
        baseline_candidate_id="C_115M_BASE",
        basis=BASIS,
    )
    assert report_complete.complete is True
    assert report_complete.optimum_selection_allowed is True
    assert report_complete.best is not None
    assert report_complete.best.candidate_id == "C_125M_PASS"
    assert [e.candidate_id for e in report_complete.excluded] == ["C_150M_FAIL"]
    assert [r.candidate_id for r in report_complete.ranked] == [
        "C_125M_PASS",
        "C_115M_BASE",
    ]

    # With BLOCKED candidate present: ranked still populated, but best=None and complete=False
    report_blocked = rank_hub_height_financial_candidates(
        config=strict_config,
        candidates=(BASE_CANDIDATE, c_tall_pass, c_fail, c_blocked),
        baseline_candidate_id="C_115M_BASE",
        basis=BASIS,
    )
    assert report_blocked.complete is False
    assert report_blocked.optimum_selection_allowed is False
    assert report_blocked.best is None
    assert {e.candidate_id for e in report_blocked.excluded} == {
        "C_150M_FAIL",
        "C_135M_BLOCKED",
    }

    payload = json.loads(json.dumps(report_blocked.to_dict()))
    assert payload["optimum_selection_allowed"] is False
    assert payload["best"] is None


def test_pareto_frontier_and_refusal_of_heterogeneous_bases(
    baseline_full_result: dict[str, Any],
) -> None:
    """Pareto maximizes (project_npv_usd, min_dscr) and refuses heterogeneous bases."""
    base_val = validate_canonical_financial_result(
        baseline_full_result, BASE_CANDIDATE, BASIS
    )
    dominant = replace(
        base_val,
        candidate_id="C_DOMINANT",
        project_npv_usd=base_val.project_npv_usd + 1_000_000.0,
    )
    safer = replace(
        base_val,
        candidate_id="C_SAFER_DSCR",
        min_dscr=base_val.min_dscr + 0.15,
    )
    frontier = compute_pareto_frontier((base_val, dominant, safer))
    assert [v.candidate_id for v in frontier] == ["C_DOMINANT", "C_SAFER_DSCR"]

    with pytest.raises(ValueError, match="heterogeneous valuation bases"):
        compute_pareto_frontier((base_val, replace(safer, valuation_currency="EUR")))
