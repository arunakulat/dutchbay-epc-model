"""Tests for the config-first SPV landowner-majority & 22-yr lease waterfall (#2541).

Covers TEST-01 independent closed-form arithmetic, driver responsiveness, live scenario
integration, optional ``schema_guard`` validation, and strict hostile/negative controls.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.schema_guard import ConfigValidationError, validate_config_for_v14
from finance.irr import irr, npv
from finance.spv_land_lease_waterfall import (
    SpvLandOwnershipWaterfallError,
    _allocate_opex_lines,
    _extract_spv_cashflow_series,
    _resolve_scenario_capacities,
    compute_spv_land_lease_waterfall,
    evaluate_spv_land_lease_waterfall_for_scenario,
    load_spv_waterfall_config,
    validate_spv_commercial_structure_block,
    validate_spv_waterfall_config,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LEASE_CONFIG_REL = Path("config/spv/land_ownership_lease_waterfall.yaml")
SPV_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_spv_blue_whale_basis_2026.yaml"
AGG_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_aggregate_123p5mw_2032.yaml"
BW_2032_SCENARIO = REPO_ROOT / "scenarios" / "blue_whale_wind_10mw_2032.yaml"
T15_2032_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_spv_t15_10mw_2032.yaml"
CONS_2032_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_consolidated_130mw_2032.yaml"


def _base_cfg() -> dict[str, Any]:
    return load_spv_waterfall_config(LEASE_CONFIG_REL, repo_root=REPO_ROOT)


def _flat_inputs(
    years: int = 20,
    *,
    revenue: float = 1_000_000.0,
    debt: float = 300_000.0,
    wind_ltsa: float = 50_000.0,
    bess_ltsa: float = 10_000.0,
    local_om: float = 40_000.0,
    tax: float = 80_000.0,
) -> dict[str, list[float]]:
    return {
        "revenues_usd": [revenue] * years,
        "debt_service_usd": [debt] * years,
        "wind_ltsa_usd": [wind_ltsa] * years,
        "bess_ltsa_usd": [bess_ltsa] * years,
        "local_om_and_insurance_usd": [local_om] * years,
        "direct_tax_usd": [tax] * years,
    }


def test_closed_form_oracle_and_22yr_cash_conservation() -> None:
    cfg = _base_cfg()
    inputs = _flat_inputs()
    res = compute_spv_land_lease_waterfall(cfg, **inputs, discount_rate=0.10)

    # Independent closed-form derivation for default optimized_residual_sweep (Dolphin 3).
    pre_fee_net = 1_000_000.0 - (300_000.0 + 50_000.0 + 10_000.0 + 40_000.0 + 80_000.0)
    base_lease = 334_340.0 / 334.34
    var_lease = 0.0
    total_lease = base_lease + var_lease
    after_lease = pre_fee_net - total_lease
    land_eq = 334_340.0 / 334.34
    net_eq = land_eq / 0.51
    interm_eq = net_eq * 0.49
    fee = after_lease - net_eq

    assert len(res["annual_rows"]) == 22
    assert res["intermediary_fee_mode"] == "optimized_residual_sweep"
    assert res["land_covenant"] == {
        "pad_lease_area_acres": 3.0,
        "safety_margin_setback_m": 253.0,
        "non_resale_covenant": True,
        "no_habitable_building_covenant": True,
        "agricultural_use_only_in_setback": True,
        "applies_to_turbine_count": 14,
    }
    assert res["totals"]["construction_lease_capitalized_usd"] == pytest.approx(
        40_000.0
    )
    assert res["totals"]["total_22yr_lease_paid_usd"] == pytest.approx(
        40_000.0 + 20.0 * total_lease
    )
    assert res["totals"]["variable_lease_usd"] == pytest.approx(0.0, abs=1e-9)
    assert res["totals"]["intermediary_fee_usd"] == pytest.approx(20.0 * fee)
    assert res["totals"]["effective_intermediary_fee_pct_of_revenue"] == pytest.approx(
        fee / 1_000_000.0
    )
    assert res["totals"]["landowner_operating_lease_fixed_lkr_yr"] == pytest.approx(
        334_340.0
    )
    assert res["totals"]["landowner_target_equity_fixed_lkr_yr"] == pytest.approx(
        334_340.0
    )
    assert res["totals"]["landowner_equity_cf_usd"] == pytest.approx(20.0 * land_eq)
    assert res["totals"]["intermediary_equity_cf_usd"] == pytest.approx(
        20.0 * interm_eq
    )
    assert interm_eq < land_eq
    assert res["totals"]["operating_life_conservation_err_usd"] == pytest.approx(
        0.0, abs=1e-6
    )
    assert res["totals"]["max_annual_conservation_err_usd"] <= 1e-6

    lease_series = [20_000.0, 20_000.0] + [total_lease] * 20
    assert res["metrics"]["landowner_lease_npv_usd"] == pytest.approx(
        npv(0.10, lease_series)
    )
    eq_series = [0.0, 0.0] + [land_eq] * 20
    assert res["metrics"]["landowner_equity_irr"] == irr(eq_series)


def test_fixed_pct_legacy_mode_and_fx_depreciation_lkr_fixed() -> None:
    # Legacy fixed_pct_of_revenue mode remains available for comparison.
    legacy_cfg = copy.deepcopy(_base_cfg())
    legacy_cfg["intermediary_waterfall"][
        "intermediary_fee_mode"
    ] = "fixed_pct_of_revenue"
    legacy_cfg["lease_timeline"]["landowner_payments_fixed_in_lkr"] = False
    res_leg = compute_spv_land_lease_waterfall(
        legacy_cfg, **_flat_inputs(), discount_rate=0.10
    )
    fee = 1_000_000.0 * 0.25
    pre_lease = 1_000_000.0 - (
        300_000.0 + 50_000.0 + 10_000.0 + 40_000.0 + 80_000.0 + fee
    )
    assert res_leg["intermediary_fee_mode"] == "fixed_pct_of_revenue"
    assert res_leg["totals"]["intermediary_fee_usd"] == pytest.approx(20.0 * fee)
    assert res_leg["totals"]["landowner_operating_lease_fixed_lkr_yr"] is None
    assert res_leg["totals"]["landowner_target_equity_fixed_lkr_yr"] is None
    assert res_leg["totals"]["landowner_equity_cf_usd"] == pytest.approx(
        20.0 * (pre_lease - 1_000.0) * 0.51
    )

    # Under 2x LKR depreciation, LKR-fixed lease and 51% landowner equity halve in USD.
    cfg = _base_cfg()
    fx_2x = [334.34 * 2.0] * 20
    res_fx = compute_spv_land_lease_waterfall(cfg, **_flat_inputs(), fx_rates=fx_2x)
    assert res_fx["totals"]["base_lease_paid_usd"] == pytest.approx(20.0 * 500.0)
    assert res_fx["totals"]["landowner_equity_cf_usd"] == pytest.approx(20.0 * 500.0)
    assert res_fx["totals"]["intermediary_equity_cf_usd"] == pytest.approx(
        20.0 * 500.0 * (0.49 / 0.51)
    )
    assert res_fx["totals"]["operating_life_conservation_err_usd"] == pytest.approx(
        0.0, abs=1e-6
    )

    # Tight surplus year below equity pool target: intermediary fee flexes to 0.0.
    tight = compute_spv_land_lease_waterfall(
        cfg,
        **_flat_inputs(
            revenue=102_000.0,
            debt=100_000.0,
            wind_ltsa=0.0,
            bess_ltsa=0.0,
            local_om=0.0,
            tax=0.0,
        ),
    )
    assert tight["totals"]["intermediary_fee_usd"] == 0.0
    assert tight["totals"]["base_lease_paid_usd"] == pytest.approx(20.0 * 1_000.0)
    assert tight["totals"]["net_equity_cf_usd"] == pytest.approx(20.0 * 1_000.0)

    # deduct_intermediary_fee=False sweeps zero fee even with large surplus.
    no_fee_cfg = copy.deepcopy(cfg)
    no_fee_cfg["intermediary_waterfall"]["deduct_intermediary_fee"] = False
    res_no_fee = compute_spv_land_lease_waterfall(no_fee_cfg, **_flat_inputs())
    assert res_no_fee["totals"]["intermediary_fee_usd"] == 0.0
    assert res_no_fee["totals"]["net_equity_cf_usd"] == pytest.approx(
        20.0 * (520_000.0 - 1_000.0)
    )

    # Legacy fixed_pct_of_revenue with allow_negative_variable_lease=True.
    leg_neg_cfg = copy.deepcopy(legacy_cfg)
    leg_neg_cfg["intermediary_waterfall"]["variable_lease_share_of_net_surplus"] = 0.25
    leg_neg_cfg["intermediary_waterfall"]["allow_negative_variable_lease"] = True
    res_leg_neg = compute_spv_land_lease_waterfall(
        leg_neg_cfg,
        **_flat_inputs(
            revenue=100_000.0,
            debt=200_000.0,
            wind_ltsa=0.0,
            bess_ltsa=0.0,
            local_om=0.0,
            tax=0.0,
        ),
    )
    assert res_leg_neg["totals"]["base_lease_shortfall_usd"] == 0.0
    assert res_leg_neg["totals"]["variable_lease_usd"] < 0.0

    # Zero-revenue waterfall yields effective_intermediary_fee_pct_of_revenue == 0.0.
    res_zero = compute_spv_land_lease_waterfall(
        cfg,
        **_flat_inputs(
            revenue=0.0, debt=0.0, wind_ltsa=0.0, bess_ltsa=0.0, local_om=0.0, tax=0.0
        ),
    )
    assert res_zero["totals"]["effective_intermediary_fee_pct_of_revenue"] == 0.0


def test_driver_responsiveness_and_shortfall_and_negative_var_branch() -> None:
    cfg = _base_cfg()
    low_rev = compute_spv_land_lease_waterfall(
        cfg,
        **_flat_inputs(
            revenue=500_000.0,
            debt=500_000.0,
            tax=0.0,
            wind_ltsa=0.0,
            bess_ltsa=0.0,
            local_om=0.0,
        ),
    )
    high_rev = compute_spv_land_lease_waterfall(
        cfg, **_flat_inputs(revenue=1_500_000.0)
    )
    assert (
        high_rev["totals"]["total_22yr_lease_paid_usd"]
        > low_rev["totals"]["total_22yr_lease_paid_usd"]
    )
    assert low_rev["totals"]["base_lease_shortfall_usd"] > 0.0
    assert low_rev["totals"]["variable_lease_usd"] == 0.0

    # Higher variable share shifts cash from equity/fee to landowner lease.
    higher_share = copy.deepcopy(cfg)
    higher_share["intermediary_waterfall"]["variable_lease_share_of_net_surplus"] = 0.50
    res_high_share = compute_spv_land_lease_waterfall(higher_share, **_flat_inputs())
    res_base = compute_spv_land_lease_waterfall(cfg, **_flat_inputs())
    assert (
        res_high_share["totals"]["variable_lease_usd"]
        > res_base["totals"]["variable_lease_usd"]
    )
    assert (
        res_high_share["totals"]["intermediary_fee_usd"]
        < res_base["totals"]["intermediary_fee_usd"]
    )

    # allow_negative_variable_lease=True preserves base lease and allows negative variable.
    neg_var_cfg = copy.deepcopy(cfg)
    neg_var_cfg["intermediary_waterfall"]["variable_lease_share_of_net_surplus"] = 0.25
    neg_var_cfg["intermediary_waterfall"]["allow_negative_variable_lease"] = True
    res_neg = compute_spv_land_lease_waterfall(
        neg_var_cfg,
        **_flat_inputs(
            revenue=100_000.0,
            debt=200_000.0,
            wind_ltsa=0.0,
            bess_ltsa=0.0,
            local_om=0.0,
            tax=0.0,
        ),
    )
    assert res_neg["totals"]["base_lease_shortfall_usd"] == 0.0
    assert res_neg["totals"]["variable_lease_usd"] < 0.0
    assert res_neg["totals"]["operating_life_conservation_err_usd"] == pytest.approx(
        0.0, abs=1e-6
    )


def test_live_scenario_integration_spv_and_aggregate() -> None:
    spv_res = evaluate_spv_land_lease_waterfall_for_scenario(SPV_SCENARIO)
    assert len(spv_res["annual_rows"]) == 22
    assert spv_res["totals"]["construction_lease_capitalized_usd"] == pytest.approx(
        40_000.0
    )
    assert spv_res["totals"]["max_annual_conservation_err_usd"] <= 1e-6
    assert spv_res["totals"]["operating_life_conservation_err_usd"] == pytest.approx(
        0.0, abs=1e-6
    )
    assert spv_res["totals"]["local_om_and_insurance_usd"] + spv_res["reconciliation"][
        "base_lease_carved_from_opex_usd"
    ] == pytest.approx(spv_res["reconciliation"]["scenario_opex_total_usd"], abs=1e-6)
    assert spv_res["reconciliation"]["tax_basis"] == "levered_equity_rows"
    assert spv_res["reconciliation"]["wht_gross_up"] is False
    assert spv_res["reconciliation"]["resolved_wind_kw"] == pytest.approx(9_500.0)
    assert spv_res["reconciliation"]["resolved_bess_kwh"] == pytest.approx(500.0)
    assert spv_res["reconciliation"]["balloon_resolution_total_usd"] == 0.0
    assert spv_res["reconciliation"]["wht_on_interest_cash_total_usd"] == 0.0
    assert spv_res["reconciliation"]["scenario_opex_unrecoverable_vat_total_usd"] == (
        pytest.approx(0.0, abs=1e-6)
    )
    assert spv_res["reconciliation"]["max_pipeline_levered_cf_recon_err_usd"] <= 1e-6
    # Levered interest shield zeroes out operating year 1 (lease year 3) corporate tax.
    assert spv_res["annual_rows"][2]["direct_tax_usd"] == pytest.approx(0.0, abs=1e-6)

    agg_cfg = yaml.safe_load(AGG_SCENARIO.read_text(encoding="utf-8"))
    agg_res = evaluate_spv_land_lease_waterfall_for_scenario(
        agg_cfg, config_path=LEASE_CONFIG_REL, spv_count=13
    )
    assert agg_res["spv_count"] == 13
    assert agg_res["totals"]["construction_lease_capitalized_usd"] == pytest.approx(
        520_000.0
    )
    assert agg_res["reconciliation"]["tax_basis"] == "levered_equity_rows"
    assert agg_res["reconciliation"]["resolved_wind_kw"] == pytest.approx(123_500.0)
    assert agg_res["reconciliation"]["resolved_bess_kwh"] == pytest.approx(0.0)
    assert agg_res["reconciliation"]["scenario_opex_pre_vat_total_usd"] == (
        pytest.approx(53_866_660.0, abs=1.0)
    )
    assert agg_res["reconciliation"]["scenario_opex_unrecoverable_vat_total_usd"] == (
        pytest.approx(9_695_998.80, abs=1.0)
    )
    assert agg_res["reconciliation"]["balloon_resolution_total_usd"] == pytest.approx(
        21_691_967.81, abs=1.0
    )
    assert agg_res["reconciliation"]["max_pipeline_levered_cf_recon_err_usd"] <= 1e-6
    # Aggregate scenario has depreciating FX (5.89%/yr), so LKR-fixed base lease < $260k.
    expected_agg_carved = sum(
        r["base_lease_target_usd"] for r in agg_res["annual_rows"][2:]
    )
    assert agg_res["reconciliation"]["base_lease_carved_from_opex_usd"] == (
        pytest.approx(expected_agg_carved, abs=1e-6)
    )
    assert expected_agg_carved < 260_000.0
    assert agg_res["totals"]["max_annual_conservation_err_usd"] <= 1e-6

    wl, bl, lom, carved = _allocate_opex_lines(
        opex_total=100_000.0,
        base_lease_target=20_000.0,
        wind_ltsa_target=9_500.0,
        bess_ltsa_target=1_000.0,
        reconciliation_mode="additive_ltsa_on_top_of_scenario_opex",
    )
    assert (wl, bl, lom, carved) == (9_500.0, 1_000.0, 100_000.0, 0.0)


def test_positive_ltsa_rates_live_and_capacity_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_dir = tmp_path / "config" / "spv"
    cfg_dir.mkdir(parents=True)
    base = {k: v for k, v in _base_cfg().items() if k != "config_path"}

    for mode, expected_carved in (
        ("scenario_opex_inclusive_no_double_count", 20_000.0),
        ("additive_ltsa_on_top_of_scenario_opex", 0.0),
    ):
        pos_cfg = copy.deepcopy(base)
        pos_cfg["intermediary_waterfall"]["opex_reconciliation_mode"] = mode
        pos_cfg["intermediary_waterfall"]["wind_ltsa_usd_per_kw_yr"] = 12.0
        pos_cfg["intermediary_waterfall"]["bess_ltsa_usd_per_kwh_yr"] = 15.0
        rel = Path("config") / "spv" / f"pos_{mode}.yaml"
        (tmp_path / rel).write_text(yaml.safe_dump(pos_cfg), encoding="utf-8")

        res = evaluate_spv_land_lease_waterfall_for_scenario(
            SPV_SCENARIO, config_path=rel, repo_root=tmp_path
        )
        assert res["totals"]["wind_ltsa_usd"] == pytest.approx(20.0 * 12.0 * 9_500.0)
        assert res["totals"]["bess_ltsa_usd"] == pytest.approx(20.0 * 15.0 * 500.0)
        assert res["reconciliation"]["base_lease_carved_from_opex_usd"] == (
            pytest.approx(expected_carved)
        )
        if mode == "additive_ltsa_on_top_of_scenario_opex":
            assert res["totals"]["local_om_and_insurance_usd"] == pytest.approx(
                res["reconciliation"]["scenario_opex_total_usd"], abs=1e-6
            )

    # Aggregate scenario has 123.5 MW wind (fallback outside generation.technologies) and 0 BESS.
    agg_wind_cfg = copy.deepcopy(base)
    agg_wind_cfg["intermediary_waterfall"]["wind_ltsa_usd_per_kw_yr"] = 10.0
    agg_rel = Path("config") / "spv" / "agg_wind.yaml"
    (tmp_path / agg_rel).write_text(yaml.safe_dump(agg_wind_cfg), encoding="utf-8")
    agg_pos = evaluate_spv_land_lease_waterfall_for_scenario(
        AGG_SCENARIO, config_path=agg_rel, repo_root=tmp_path
    )
    assert agg_pos["totals"]["wind_ltsa_usd"] == pytest.approx(20.0 * 10.0 * 123_500.0)

    # Positive BESS LTSA rate fails closed on a wind-only scenario (0 kWh BESS).
    bess_fail_cfg = copy.deepcopy(base)
    bess_fail_cfg["intermediary_waterfall"]["bess_ltsa_usd_per_kwh_yr"] = 1.0
    bess_rel = Path("config") / "spv" / "bess_fail.yaml"
    (tmp_path / bess_rel).write_text(yaml.safe_dump(bess_fail_cfg), encoding="utf-8")
    with pytest.raises(SpvLandOwnershipWaterfallError, match="BESS energy"):
        evaluate_spv_land_lease_waterfall_for_scenario(
            AGG_SCENARIO, config_path=bess_rel, repo_root=tmp_path
        )

    # Positive wind LTSA rate fails closed when wind capacity resolves to zero.
    wind_fail_cfg = copy.deepcopy(base)
    wind_fail_cfg["intermediary_waterfall"]["wind_ltsa_usd_per_kw_yr"] = 1.0
    wind_rel = Path("config") / "spv" / "wind_fail.yaml"
    (tmp_path / wind_rel).write_text(yaml.safe_dump(wind_fail_cfg), encoding="utf-8")
    no_wind_scen = yaml.safe_load(AGG_SCENARIO.read_text(encoding="utf-8"))
    no_wind_scen.pop("turbine", None)
    no_wind_scen.get("resource", {}).pop("turbines", None)
    no_wind_scen["project"]["capacity_mw"] = 0.0
    monkeypatch.setattr(
        "analytics.evaluation_v14.evaluate_with_overrides",
        lambda *_args, **_kwargs: {"annual_rows": [{}] * 20},
    )
    with pytest.raises(SpvLandOwnershipWaterfallError, match="wind capacity"):
        evaluate_spv_land_lease_waterfall_for_scenario(
            no_wind_scen, config_path=wind_rel, repo_root=tmp_path
        )

    # Capacity fallback precedence coverage.
    assert _resolve_scenario_capacities({"turbine": {"total_capacity_mw": 9.5}}) == (
        9_500.0,
        0.0,
    )
    assert _resolve_scenario_capacities(
        {"resource": {"turbines": {"total_capacity_mw": 19.0}}}
    ) == (19_000.0, 0.0)
    assert _resolve_scenario_capacities({"project": {"capacity_mw": 10.0}}) == (
        10_000.0,
        0.0,
    )
    assert _resolve_scenario_capacities(
        {"generation": {"technologies": {"bad": "skip", "bess_x": {"energy_mwh": 2.0}}}}
    ) == (0.0, 2_000.0)


@pytest.mark.parametrize(
    (
        "scenario_path",
        "spv_count",
        "expected_wind_kw",
        "expected_bess_kwh",
        "expected_shortfall_usd",
    ),
    [
        (BW_2032_SCENARIO, 1, 9_500.0, 500.0, 1_000.0),
        (T15_2032_SCENARIO, 1, 9_500.0, 500.0, 1_000.0),
        (CONS_2032_SCENARIO, 13, 123_500.0, 6_500.0, 0.0),
    ],
    ids=["blue_whale_2032", "spv_t15_2032", "consolidated_130mw_2032"],
)
def test_live_edit01_2032_scenarios_waterfall(
    scenario_path: Path,
    spv_count: int,
    expected_wind_kw: float,
    expected_bess_kwh: float,
    expected_shortfall_usd: float,
) -> None:
    res = evaluate_spv_land_lease_waterfall_for_scenario(
        scenario_path, spv_count=spv_count
    )
    assert len(res["annual_rows"]) == 22
    assert res["spv_count"] == spv_count
    assert res["intermediary_fee_mode"] == "optimized_residual_sweep"
    assert res["totals"]["construction_lease_capitalized_usd"] == pytest.approx(
        40_000.0 * spv_count
    )
    assert res["totals"]["variable_lease_usd"] == pytest.approx(0.0, abs=1e-9)
    assert res["totals"]["base_lease_shortfall_usd"] == pytest.approx(
        expected_shortfall_usd, abs=1e-6
    )
    assert res["totals"]["landowner_operating_lease_fixed_lkr_yr"] == pytest.approx(
        334_340.0 * spv_count
    )
    assert res["totals"]["landowner_target_equity_fixed_lkr_yr"] == pytest.approx(
        334_340.0 * spv_count
    )
    assert res["totals"]["effective_intermediary_fee_pct_of_revenue"] == pytest.approx(
        res["totals"]["intermediary_fee_usd"] / res["totals"]["revenue_usd"], rel=1e-9
    )
    if spv_count == 13:
        assert res["totals"]["landowner_22yr_total_cf_usd"] == pytest.approx(
            1_040_000.0, abs=1e-6
        )
    assert res["totals"]["max_annual_conservation_err_usd"] <= 1e-6
    assert res["totals"]["operating_life_conservation_err_usd"] == pytest.approx(
        0.0, abs=1e-6
    )
    assert res["reconciliation"]["tax_basis"] == "levered_equity_rows"
    assert res["reconciliation"]["resolved_wind_kw"] == pytest.approx(expected_wind_kw)
    assert res["reconciliation"]["resolved_bess_kwh"] == pytest.approx(
        expected_bess_kwh
    )
    assert res["reconciliation"]["base_lease_carved_from_opex_usd"] == pytest.approx(
        20_000.0 * spv_count
    )
    assert res["reconciliation"]["max_pipeline_levered_cf_recon_err_usd"] <= 1e-6
    assert res["land_covenant"] == {
        "pad_lease_area_acres": 3.0,
        "safety_margin_setback_m": 253.0,
        "non_resale_covenant": True,
        "no_habitable_building_covenant": True,
        "agricultural_use_only_in_setback": True,
        "applies_to_turbine_count": 14,
    }


def test_extract_spv_cashflow_series_wht_vat_balloon_and_tax_shield() -> None:
    cfg = _base_cfg()
    wf = cfg["intermediary_waterfall"]
    tl = cfg["lease_timeline"]
    fx = 334.34

    row_base: dict[str, Any] = {
        "fx_rate": fx,
        "revenue_usd": 1_000.0,
        "opex_usd": 100.0,
        "opex_lkr": 118.0 * fx,
        "debt_service_total": 200.0,
        "tax_lkr": 99.0 * fx,
        "wht_on_interest": 1_000.0 * fx,
        "total_statutory_deductions_lkr": 0.0,
        "senior_fee_lkr": 0.0,
        "bess_augmentation_capex_lkr": 0.0,
        "risk_haircut_pct": 0.0,
    }

    # (a) wht_gross_up=False charges zero extra SPV WHT; (b) 18% VAT is tracked.
    res_off = _extract_spv_cashflow_series(
        annual_rows=[row_base],
        equity_distributions=[],
        tax_cfg={"wht_gross_up": False},
        wf=wf,
        tl=tl,
        wind_ltsa_target=0.0,
        bess_ltsa_target=0.0,
        base_lease_target=20.0,
    )
    assert res_off["tax_basis"] == "unlevered_annual_rows"
    assert res_off["wht_on_interest_cash_total_usd"] == 0.0
    assert res_off["opex_unrecoverable_vat_total_usd"] == pytest.approx(18.0)

    # wht_gross_up=True converts LKR wht_on_interest via fx (never 334.34x raw LKR).
    res_on_lkr = _extract_spv_cashflow_series(
        annual_rows=[row_base],
        equity_distributions=[],
        tax_cfg={"wht_gross_up": True},
        wf=wf,
        tl=tl,
        wind_ltsa_target=0.0,
        bess_ltsa_target=0.0,
        base_lease_target=20.0,
    )
    assert res_on_lkr["wht_on_interest_cash_total_usd"] == pytest.approx(1_000.0)
    assert res_on_lkr["others"][0] == pytest.approx(1_000.0)

    # ed_row supplies levered tax shield, wht_on_interest_usd, and balloon_resolution_usd.
    row_hc = {
        **row_base,
        "bess_augmentation_capex_lkr": 10.0 * fx,
        "risk_haircut_pct": 0.1,
    }
    # pre_tax = 1000 - 118 = 882; levered tax = 32 -> posttax_lev = 850
    # haircut_lev = 850 * 0.9 = 765; cf_pre_debt = 765 - 10 = 755
    ed_pos = {
        "debt_service_usd": 200.0,
        "wht_on_interest_usd": 12.0,
        "balloon_resolution_usd": 50.0,
        "cf_pre_debt_usd": 755.0,
        "cf_after_debt_usd": 755.0 - 200.0 - 12.0,
    }
    # Negative post-tax branch (haircut multiplies by 1 + h):
    row_neg = {
        **row_base,
        "revenue_usd": 100.0,
        "opex_usd": 200.0,
        "opex_lkr": 200.0 * fx,
        "risk_haircut_pct": 0.1,
    }
    # pre_tax = -100, tax = 0 -> haircut_lev = -110 -> cf_pre_debt = -110
    ed_neg = {
        "debt_service_usd": 20.0,
        "wht_on_interest_usd": 5.0,
        "balloon_resolution_usd": 0.0,
        "cf_pre_debt_usd": -110.0,
        "cf_after_debt_usd": -135.0,
    }
    res_ed = _extract_spv_cashflow_series(
        annual_rows=[row_hc, row_neg],
        equity_distributions=[ed_pos, ed_neg],
        tax_cfg={"wht_gross_up": True},
        wf=wf,
        tl=tl,
        wind_ltsa_target=0.0,
        bess_ltsa_target=0.0,
        base_lease_target=20.0,
    )
    assert res_ed["tax_basis"] == "levered_equity_rows"
    assert res_ed["taxes"] == [pytest.approx(32.0), pytest.approx(0.0)]
    assert res_ed["wht_on_interest_cash_total_usd"] == pytest.approx(17.0)
    assert res_ed["balloon_resolution_total_usd"] == pytest.approx(50.0)
    assert res_ed["max_pipeline_levered_cf_recon_err_usd"] <= 1e-9
    assert res_ed["others"][0] == pytest.approx(10.0 + 12.0 + 50.0)

    # Mixed levered/unlevered rows report "mixed"; missing opex_usd uses opex_lkr/fx.
    row_no_opex_usd = {k: v for k, v in row_base.items() if k != "opex_usd"}
    ed_pos_nowht = {**ed_pos, "wht_on_interest_usd": 0.0, "cf_after_debt_usd": 555.0}
    res_mix = _extract_spv_cashflow_series(
        annual_rows=[row_hc, row_no_opex_usd],
        equity_distributions=[ed_pos_nowht, {}],
        tax_cfg={"wht_gross_up": False},
        wf=wf,
        tl=tl,
        wind_ltsa_target=0.0,
        bess_ltsa_target=0.0,
        base_lease_target=20.0,
    )
    assert res_mix["tax_basis"] == "mixed"

    # Fail-closed checks on malformed inputs.
    with pytest.raises(SpvLandOwnershipWaterfallError, match="does not match"):
        _extract_spv_cashflow_series(
            annual_rows=[row_base, row_base],
            equity_distributions=[ed_pos],
            tax_cfg={},
            wf=wf,
            tl=tl,
            wind_ltsa_target=0.0,
            bess_ltsa_target=0.0,
            base_lease_target=20.0,
        )
    with pytest.raises(SpvLandOwnershipWaterfallError, match="fx_rate"):
        _extract_spv_cashflow_series(
            annual_rows=[{**row_base, "fx_rate": 0.0}],
            equity_distributions=[],
            tax_cfg={},
            wf=wf,
            tl=tl,
            wind_ltsa_target=0.0,
            bess_ltsa_target=0.0,
            base_lease_target=20.0,
        )
    with pytest.raises(SpvLandOwnershipWaterfallError, match="opex_lkr"):
        row_miss = {k: v for k, v in row_base.items() if k != "opex_lkr"}
        _extract_spv_cashflow_series(
            annual_rows=[row_miss],
            equity_distributions=[],
            tax_cfg={},
            wf=wf,
            tl=tl,
            wind_ltsa_target=0.0,
            bess_ltsa_target=0.0,
            base_lease_target=20.0,
        )
    with pytest.raises(SpvLandOwnershipWaterfallError, match="below pre-VAT"):
        _extract_spv_cashflow_series(
            annual_rows=[{**row_base, "opex_lkr": 50.0 * fx}],
            equity_distributions=[],
            tax_cfg={},
            wf=wf,
            tl=tl,
            wind_ltsa_target=0.0,
            bess_ltsa_target=0.0,
            base_lease_target=20.0,
        )
    with pytest.raises(SpvLandOwnershipWaterfallError, match="risk_haircut_pct"):
        _extract_spv_cashflow_series(
            annual_rows=[{**row_hc, "risk_haircut_pct": 1.0}],
            equity_distributions=[ed_pos],
            tax_cfg={},
            wf=wf,
            tl=tl,
            wind_ltsa_target=0.0,
            bess_ltsa_target=0.0,
            base_lease_target=20.0,
        )
    with pytest.raises(SpvLandOwnershipWaterfallError, match="negative levered tax"):
        _extract_spv_cashflow_series(
            annual_rows=[row_hc],
            equity_distributions=[{**ed_pos, "cf_pre_debt_usd": 999.0}],
            tax_cfg={},
            wf=wf,
            tl=tl,
            wind_ltsa_target=0.0,
            bess_ltsa_target=0.0,
            base_lease_target=20.0,
        )
    with pytest.raises(SpvLandOwnershipWaterfallError, match="reconciliation failed"):
        _extract_spv_cashflow_series(
            annual_rows=[row_hc],
            equity_distributions=[{**ed_pos, "cf_after_debt_usd": 999.0}],
            tax_cfg={"wht_gross_up": True},
            wf=wf,
            tl=tl,
            wind_ltsa_target=0.0,
            bess_ltsa_target=0.0,
            base_lease_target=20.0,
        )


def test_schema_guard_and_hostile_config_rejections(tmp_path: Path) -> None:
    spv_cfg = yaml.safe_load(SPV_SCENARIO.read_text(encoding="utf-8"))
    validate_config_for_v14(spv_cfg, str(SPV_SCENARIO), ["cashflow", "debt"])

    # Invalid spv_commercial_structure variants fail preflight cleanly.
    bad_scen = copy.deepcopy(spv_cfg)
    bad_scen["spv_commercial_structure"] = {
        "enabled": True,
        "config_path": "../escape.yaml",
    }
    with pytest.raises(ConfigValidationError, match="traverse"):
        validate_config_for_v14(bad_scen, "bad.yaml", ["cashflow", "debt"])

    for bad_block, needle in [
        ("not-a-dict", "mapping"),
        ({"enabled": "yes", "config_path": str(LEASE_CONFIG_REL)}, "boolean"),
        ({"enabled": True, "config_path": 123}, "string"),
        (
            {"enabled": True, "config_path": str(LEASE_CONFIG_REL), "extra": 1},
            "unknown",
        ),
        (
            {
                "enabled": True,
                "config_path": str(LEASE_CONFIG_REL),
                "spv_count": True,
            },
            "integer",
        ),
    ]:
        errs: list[str] = []
        validate_spv_commercial_structure_block(
            {"spv_commercial_structure": bad_block}, errs, repo_root=REPO_ROOT
        )
        assert any(needle in e for e in errs), (bad_block, errs)

    # Disabled block skips loading missing files but still validates path containment.
    errs_off: list[str] = []
    validate_spv_commercial_structure_block(
        {"spv_commercial_structure": {"enabled": False, "config_path": "missing.yaml"}},
        errs_off,
        repo_root=REPO_ROOT,
    )
    assert errs_off == []
    errs_off_bad: list[str] = []
    validate_spv_commercial_structure_block(
        {
            "spv_commercial_structure": {
                "enabled": False,
                "config_path": "../escape.yaml",
            }
        },
        errs_off_bad,
        repo_root=REPO_ROOT,
    )
    assert any("traverse" in e for e in errs_off_bad)

    # Path traversal, absolute path, symlink file, symlink ancestor dir, and missing file refused.
    for bad_path in ("", "/etc/passwd", "../outside.yaml", "config/spv/missing.yaml"):
        with pytest.raises(SpvLandOwnershipWaterfallError):
            load_spv_waterfall_config(bad_path, repo_root=tmp_path)
    target = tmp_path / "real.yaml"
    target.write_text("schema: x\n", encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(target)
    with pytest.raises(SpvLandOwnershipWaterfallError, match="symlink"):
        load_spv_waterfall_config("link.yaml", repo_root=tmp_path)
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    (real_dir / "nested.yaml").write_text("schema: x\n", encoding="utf-8")
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(SpvLandOwnershipWaterfallError, match="symlink"):
        load_spv_waterfall_config("sym_dir/nested.yaml", repo_root=tmp_path)

    # Refuses disabled scenario unless explicit config_path override is passed.
    disabled_scen = copy.deepcopy(spv_cfg)
    disabled_scen["spv_commercial_structure"] = {
        "enabled": False,
        "config_path": str(LEASE_CONFIG_REL),
    }
    with pytest.raises(SpvLandOwnershipWaterfallError, match="enabled is false"):
        evaluate_spv_land_lease_waterfall_for_scenario(disabled_scen)
    override_res = evaluate_spv_land_lease_waterfall_for_scenario(
        disabled_scen, config_path=LEASE_CONFIG_REL
    )
    assert override_res["reconciliation"]["tax_basis"] == "levered_equity_rows"

    # Strict schema rejections on config content.
    base = {k: v for k, v in _base_cfg().items() if k != "config_path"}

    with pytest.raises(SpvLandOwnershipWaterfallError, match="mapping"):
        validate_spv_waterfall_config([])

    bad_schema = copy.deepcopy(base)
    bad_schema["schema"] = "wrong.v1"
    with pytest.raises(SpvLandOwnershipWaterfallError, match="schema"):
        validate_spv_waterfall_config(bad_schema)

    bad_extra = copy.deepcopy(base)
    bad_extra["unexpected"] = 1
    with pytest.raises(SpvLandOwnershipWaterfallError, match="unknown"):
        validate_spv_waterfall_config(bad_extra)

    bad_missing = copy.deepcopy(base)
    del bad_missing["discounting"]
    with pytest.raises(SpvLandOwnershipWaterfallError, match="missing"):
        validate_spv_waterfall_config(bad_missing)

    bad_holder = copy.deepcopy(base)
    bad_holder["land_ownership"]["majority_holder"] = "intermediary"
    with pytest.raises(SpvLandOwnershipWaterfallError, match="landowner"):
        validate_spv_waterfall_config(bad_holder)

    bad_maj = copy.deepcopy(base)
    bad_maj["land_ownership"]["landowner_equity_share"] = 0.50
    bad_maj["land_ownership"]["intermediary_equity_share"] = 0.50
    with pytest.raises(SpvLandOwnershipWaterfallError, match="majority"):
        validate_spv_waterfall_config(bad_maj)

    bad_thresh = copy.deepcopy(base)
    bad_thresh["land_ownership"]["majority_threshold_exclusive"] = 0.40
    with pytest.raises(SpvLandOwnershipWaterfallError, match="threshold"):
        validate_spv_waterfall_config(bad_thresh)

    for bad_cod in ("2032/04/01", "2032-13-01"):
        bad_date = copy.deepcopy(base)
        bad_date["lease_timeline"]["cod_date"] = bad_cod
        with pytest.raises(SpvLandOwnershipWaterfallError, match="cod_date"):
            validate_spv_waterfall_config(bad_date)

    bad_sum = copy.deepcopy(base)
    bad_sum["land_ownership"]["intermediary_equity_share"] = 0.40
    with pytest.raises(SpvLandOwnershipWaterfallError, match="sum"):
        validate_spv_waterfall_config(bad_sum)

    bad_tl = copy.deepcopy(base)
    bad_tl["lease_timeline"]["total_lease_years"] = 25
    with pytest.raises(SpvLandOwnershipWaterfallError, match="total_lease_years"):
        validate_spv_waterfall_config(bad_tl)

    bad_fee = copy.deepcopy(base)
    bad_fee["intermediary_waterfall"]["intermediary_fee_pct_of_revenue"] = 1.0
    with pytest.raises(SpvLandOwnershipWaterfallError, match="intermediary_fee"):
        validate_spv_waterfall_config(bad_fee)

    bad_var = copy.deepcopy(base)
    bad_var["intermediary_waterfall"]["variable_lease_share_of_net_surplus"] = 1.2
    with pytest.raises(SpvLandOwnershipWaterfallError, match="variable_lease_share"):
        validate_spv_waterfall_config(bad_var)

    bad_mode = copy.deepcopy(base)
    bad_mode["intermediary_waterfall"]["opex_reconciliation_mode"] = "bogus"
    with pytest.raises(
        SpvLandOwnershipWaterfallError, match="opex_reconciliation_mode"
    ):
        validate_spv_waterfall_config(bad_mode)

    bad_bool = copy.deepcopy(base)
    bad_bool["lease_timeline"]["construction_years"] = True
    with pytest.raises(SpvLandOwnershipWaterfallError, match="integer"):
        validate_spv_waterfall_config(bad_bool)

    bad_flag = copy.deepcopy(base)
    bad_flag["intermediary_waterfall"]["deduct_direct_tax"] = 1
    with pytest.raises(SpvLandOwnershipWaterfallError, match="boolean"):
        validate_spv_waterfall_config(bad_flag)

    bad_nan = copy.deepcopy(base)
    bad_nan["lease_timeline"]["operating_lease_base_annual_usd"] = float("nan")
    with pytest.raises(SpvLandOwnershipWaterfallError, match="finite"):
        validate_spv_waterfall_config(bad_nan)

    bad_neg = copy.deepcopy(base)
    bad_neg["lease_timeline"]["construction_lease_annual_usd"] = -1.0
    with pytest.raises(SpvLandOwnershipWaterfallError, match=">= 0"):
        validate_spv_waterfall_config(bad_neg)

    bad_empty = copy.deepcopy(base)
    bad_empty["status"] = "   "
    with pytest.raises(SpvLandOwnershipWaterfallError, match="non-empty"):
        validate_spv_waterfall_config(bad_empty)

    bad_min = copy.deepcopy(base)
    bad_min["lease_timeline"]["operating_years"] = 0
    with pytest.raises(SpvLandOwnershipWaterfallError, match=">= 1"):
        validate_spv_waterfall_config(bad_min)

    # Strict validation of land_covenant section.
    bad_lc_missing = copy.deepcopy(base)
    del bad_lc_missing["land_covenant"]["pad_lease_area_acres"]
    with pytest.raises(SpvLandOwnershipWaterfallError, match="missing"):
        validate_spv_waterfall_config(bad_lc_missing)

    bad_lc_extra = copy.deepcopy(base)
    bad_lc_extra["land_covenant"]["extra"] = 1
    with pytest.raises(SpvLandOwnershipWaterfallError, match="unknown"):
        validate_spv_waterfall_config(bad_lc_extra)

    for field in ("pad_lease_area_acres", "safety_margin_setback_m"):
        for bad_val, needle in ((0.0, "> 0"), (-5.0, ">= 0")):
            bad_lc_num = copy.deepcopy(base)
            bad_lc_num["land_covenant"][field] = bad_val
            with pytest.raises(SpvLandOwnershipWaterfallError, match=needle):
                validate_spv_waterfall_config(bad_lc_num)

    for flag in (
        "non_resale_covenant",
        "no_habitable_building_covenant",
        "agricultural_use_only_in_setback",
    ):
        bad_lc_bool = copy.deepcopy(base)
        bad_lc_bool["land_covenant"][flag] = "yes"
        with pytest.raises(SpvLandOwnershipWaterfallError, match="boolean"):
            validate_spv_waterfall_config(bad_lc_bool)

    bad_lc_count = copy.deepcopy(base)
    bad_lc_count["land_covenant"]["applies_to_turbine_count"] = 0
    with pytest.raises(SpvLandOwnershipWaterfallError, match=">= 1"):
        validate_spv_waterfall_config(bad_lc_count)

    bad_lc_count_bool = copy.deepcopy(base)
    bad_lc_count_bool["land_covenant"]["applies_to_turbine_count"] = True
    with pytest.raises(SpvLandOwnershipWaterfallError, match="integer"):
        validate_spv_waterfall_config(bad_lc_count_bool)

    # Strict validation of Dolphin 3 LKR-fixed and intermediary_fee_mode fields.
    bad_fee_mode = copy.deepcopy(base)
    bad_fee_mode["intermediary_waterfall"]["intermediary_fee_mode"] = "bogus"
    with pytest.raises(SpvLandOwnershipWaterfallError, match="intermediary_fee_mode"):
        validate_spv_waterfall_config(bad_fee_mode)

    for bad_fx, needle in ((0.0, "> 0"), (-10.0, ">= 0")):
        bad_signing_fx = copy.deepcopy(base)
        bad_signing_fx["lease_timeline"]["lease_signing_fx_lkr_per_usd"] = bad_fx
        with pytest.raises(SpvLandOwnershipWaterfallError, match=needle):
            validate_spv_waterfall_config(bad_signing_fx)

    bad_fixed_flag = copy.deepcopy(base)
    bad_fixed_flag["lease_timeline"]["landowner_payments_fixed_in_lkr"] = "yes"
    with pytest.raises(SpvLandOwnershipWaterfallError, match="boolean"):
        validate_spv_waterfall_config(bad_fixed_flag)

    bad_lease_lkr = copy.deepcopy(base)
    bad_lease_lkr["lease_timeline"]["operating_lease_base_annual_lkr"] = -1.0
    with pytest.raises(SpvLandOwnershipWaterfallError, match=">= 0"):
        validate_spv_waterfall_config(bad_lease_lkr)

    bad_eq_lkr = copy.deepcopy(base)
    bad_eq_lkr["intermediary_waterfall"]["landowner_target_equity_annual_lkr"] = -1.0
    with pytest.raises(SpvLandOwnershipWaterfallError, match=">= 0"):
        validate_spv_waterfall_config(bad_eq_lkr)

    bad_sweep_unfixed = copy.deepcopy(base)
    bad_sweep_unfixed["intermediary_waterfall"][
        "intermediary_fee_mode"
    ] = "optimized_residual_sweep"
    bad_sweep_unfixed["lease_timeline"]["landowner_payments_fixed_in_lkr"] = False
    with pytest.raises(
        SpvLandOwnershipWaterfallError,
        match="landowner_payments_fixed_in_lkr=True",
    ):
        validate_spv_waterfall_config(bad_sweep_unfixed)

    with pytest.raises(SpvLandOwnershipWaterfallError, match="length 20"):
        compute_spv_land_lease_waterfall(base, **_flat_inputs(), fx_rates=[334.34] * 19)
    with pytest.raises(SpvLandOwnershipWaterfallError, match="> 0"):
        compute_spv_land_lease_waterfall(base, **_flat_inputs(), fx_rates=[0.0] * 20)
    with pytest.raises(SpvLandOwnershipWaterfallError, match=">= 0"):
        compute_spv_land_lease_waterfall(base, **_flat_inputs(), fx_rates=[-5.0] * 20)

    with pytest.raises(SpvLandOwnershipWaterfallError, match="length 20"):
        short = _flat_inputs(years=19)
        compute_spv_land_lease_waterfall(base, **short)

    with pytest.raises(SpvLandOwnershipWaterfallError, match="not match"):
        short_scen = copy.deepcopy(spv_cfg)
        short_scen["project"]["life_years"] = 15
        short_scen["returns"]["project_life_years"] = 15
        short_scen["timeline"]["ops_years"] = 15
        short_scen["timeline"]["lifetime_years"] = 17
        evaluate_spv_land_lease_waterfall_for_scenario(short_scen)

    bad_yaml = tmp_path / "list.yaml"
    bad_yaml.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(SpvLandOwnershipWaterfallError, match="YAML mapping"):
        evaluate_spv_land_lease_waterfall_for_scenario(bad_yaml)


@pytest.mark.parametrize(
    "scenario",
    [SPV_SCENARIO, AGG_SCENARIO, REPO_ROOT / "scenarios/mullikulam_2x50mw_mannar.yaml"],
    ids=lambda path: path.stem,
)
def test_a_scenario_that_names_no_lease_file_is_refused(scenario: Path) -> None:
    """No scenario is given another project's lease terms (#2698, item 10)."""
    raw = yaml.safe_load(scenario.read_text(encoding="utf-8"))
    raw.pop("spv_commercial_structure", None)
    with pytest.raises(SpvLandOwnershipWaterfallError, match="does not name its"):
        evaluate_spv_land_lease_waterfall_for_scenario(raw)

    raw["spv_commercial_structure"] = {"enabled": True, "spv_count": 1}
    errors: list[str] = []
    validate_spv_commercial_structure_block(raw, errors)
    assert errors == ["spv_commercial_structure.config_path must be a string."]


def test_every_committed_scenario_with_a_lease_waterfall_names_its_file() -> None:
    named = {}
    for path in sorted((REPO_ROOT / "scenarios").glob("*.yaml")):
        for raw in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(raw, dict) and raw.get("spv_commercial_structure"):
                named[path.stem] = raw["spv_commercial_structure"]["config_path"]
    assert len(named) >= 4
    assert all((REPO_ROOT / rel).is_file() for rel in named.values())
