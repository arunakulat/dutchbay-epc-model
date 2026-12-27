"""Independent annual charge identity, opt-in refusal and canonical KPI responsiveness."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.bess_synthetic_assessment import (
    AssessmentSpec,
    evaluate_synthetic_case,
    synthetic_scenario,
)
from finance.bess_revenue import (
    bess_revenue_lkr_for_year,
    mdsc_soh_for_year,
    resolve_bess_specs,
)

ROOT = Path(__file__).resolve().parents[2]


def inputs(
    base_scenario: str = "scenarios/ceb_bess_10mw_capacity_charge.yaml",
) -> tuple[dict[str, Any], AssessmentSpec]:
    raw = yaml.safe_load((ROOT / "conf/bess_synthetic_assessment.yaml").read_text())
    if raw.get("base_scenario") is None:
        raw["base_scenario"] = base_scenario
    spec = AssessmentSpec.model_validate(
        {key: value for key, value in raw.items() if key not in {"defaults", "hydra"}}
    )
    assert spec.base_scenario is not None
    return yaml.safe_load((ROOT / spec.base_scenario).read_text()), spec


def test_closed_form_contract_payment_separate_physics_and_both_consumers() -> None:
    base, spec = inputs()
    payload, pipeline = evaluate_synthetic_case(base, spec)
    # Under compliant availability/storage and no RTE shortfall the independent oracle is R*MW*12.
    expected = 1_752_500 * 10 * 12
    assert [
        row["net_payment_lkr"] for row in payload["settlement"]["annual"]
    ] == pytest.approx([expected] * 15)
    assert [
        row["bess_revenue_lkr"] for row in pipeline["annual_rows"]
    ] == pytest.approx([expected] * 15)
    assert payload["bess_project_economics"]["projects"][0][
        "revenue_lkr"
    ] == pytest.approx([expected] * 15)
    config, _ = synthetic_scenario(base, spec)
    specs = resolve_bess_specs(config)
    assert specs is not None
    assert mdsc_soh_for_year(specs[0], 8) < 1
    assert mdsc_soh_for_year(specs[0], 9) == 1
    # Existing augmentation cost remains a real cash outflow in the synthetic scenario.
    assert pipeline["annual_rows"][9]["bess_augmentation_capex_lkr"] > 0


def test_gateway_finance_and_risk_respond_to_operating_shortfall() -> None:
    base, spec = inputs()
    good, _ = evaluate_synthetic_case(base, spec)
    downside, pipeline = evaluate_synthetic_case(base, spec, export_loss_fraction=0.25)
    assert sum(
        row["net_payment_lkr"] for row in downside["settlement"]["annual"]
    ) < sum(row["net_payment_lkr"] for row in good["settlement"]["annual"])
    assert downside["kpis"]["project_npv"] < good["kpis"]["project_npv"]
    assert downside["kpis"]["total_cfads_usd"] < good["kpis"]["total_cfads_usd"]
    assert pipeline["kpis"]["max_debt_usd"] <= good["kpis"]["max_debt_usd"]


def test_opt_in_hash_sizing_and_explicit_mode_refusals() -> None:
    base, spec = inputs()
    config, _ = synthetic_scenario(base, spec)
    for mutate in ("hash", "size", "derate", "name", "metadata"):
        changed = copy.deepcopy(config)
        tech = changed["generation"]["technologies"]["bess_unit"]
        if mutate == "hash":
            tech["revenue"]["synthetic_settlement"]["request_sha256"] = "0" * 64
        elif mutate == "size":
            tech["power_mw"] = 9.0
        elif mutate == "derate":
            tech["revenue"]["availability_factor"] = 0.9
        elif mutate == "name":
            changed["project"]["name"] = "Ordinary scenario"
        else:
            changed["metadata"].pop("synthetic_bess_assessment_evidence_kind")
        with pytest.raises(ValueError):
            resolve_bess_specs(changed)
    specs = resolve_bess_specs(base)
    assert specs is not None
    assert "synthetic_annual_settlement_lkr" not in specs[0]
    assert sum(bess_revenue_lkr_for_year(specs, i) for i in range(15)) == pytest.approx(
        3039129051.551512
    )


def test_refuses_unapplied_capex_price_basis() -> None:
    """BESS economics must not copy a stated price-year capex (#1899, D2063-01)."""
    from finance.capex_price_basis import UnappliedCapexPriceBasisError

    base, spec = inputs()
    stated = copy.deepcopy(base)
    stated["capex"]["price_basis"] = {"price_year": 2024}
    with pytest.raises(
        UnappliedCapexPriceBasisError, match="bess_synthetic_assessment"
    ):
        synthetic_scenario(stated, spec)
