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
    DEFAULT_CONFIG_REL,
    SpvLandOwnershipWaterfallError,
    compute_spv_land_lease_waterfall,
    evaluate_spv_land_lease_waterfall_for_scenario,
    load_spv_waterfall_config,
    validate_spv_commercial_structure_block,
    validate_spv_waterfall_config,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SPV_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_spv_blue_whale_basis_2026.yaml"
AGG_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_aggregate_123p5mw_2032.yaml"


def _base_cfg() -> dict[str, Any]:
    return load_spv_waterfall_config(DEFAULT_CONFIG_REL, repo_root=REPO_ROOT)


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

    # Independent closed-form derivation for every operating year.
    fee = 1_000_000.0 * 0.015
    pre_lease = 1_000_000.0 - (
        300_000.0 + 50_000.0 + 10_000.0 + 40_000.0 + 80_000.0 + fee
    )
    base_lease = 20_000.0
    var_lease = (pre_lease - base_lease) * 0.25
    total_lease = base_lease + var_lease
    net_eq = pre_lease - total_lease
    land_eq = net_eq * 0.51
    interm_eq = net_eq * 0.49

    assert len(res["annual_rows"]) == 22
    assert res["totals"]["construction_lease_capitalized_usd"] == pytest.approx(
        40_000.0
    )
    assert res["totals"]["total_22yr_lease_paid_usd"] == pytest.approx(
        40_000.0 + 20.0 * total_lease
    )
    assert res["totals"]["landowner_equity_cf_usd"] == pytest.approx(20.0 * land_eq)
    assert res["totals"]["intermediary_equity_cf_usd"] == pytest.approx(
        20.0 * interm_eq
    )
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


def test_driver_responsiveness_and_shortfall_and_negative_var_branch() -> None:
    cfg = _base_cfg()
    low_rev = compute_spv_land_lease_waterfall(
        cfg,
        **_flat_inputs(
            revenue=500_000.0,
            debt=490_000.0,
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

    # Higher variable share shifts cash from equity to landowner lease.
    higher_share = copy.deepcopy(cfg)
    higher_share["intermediary_waterfall"]["variable_lease_share_of_net_surplus"] = 0.50
    res_high_share = compute_spv_land_lease_waterfall(higher_share, **_flat_inputs())
    res_base = compute_spv_land_lease_waterfall(cfg, **_flat_inputs())
    assert (
        res_high_share["totals"]["variable_lease_usd"]
        > res_base["totals"]["variable_lease_usd"]
    )
    assert (
        res_high_share["totals"]["net_equity_cf_usd"]
        < res_base["totals"]["net_equity_cf_usd"]
    )

    # allow_negative_variable_lease=True preserves base lease and allows negative variable.
    neg_var_cfg = copy.deepcopy(cfg)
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

    agg_cfg = yaml.safe_load(AGG_SCENARIO.read_text(encoding="utf-8"))
    agg_res = evaluate_spv_land_lease_waterfall_for_scenario(agg_cfg, spv_count=13)
    assert agg_res["spv_count"] == 13
    assert agg_res["totals"]["construction_lease_capitalized_usd"] == pytest.approx(
        520_000.0
    )
    assert agg_res["reconciliation"][
        "base_lease_carved_from_opex_usd"
    ] == pytest.approx(5_200_000.0)
    assert agg_res["totals"]["max_annual_conservation_err_usd"] <= 1e-6

    # Additive reconciliation mode exercises explicit LTSA allocation without carving OPEX.
    add_cfg = copy.deepcopy(_base_cfg())
    add_mode = "additive_ltsa_on_top_of_scenario_opex"
    add_cfg["intermediary_waterfall"]["opex_reconciliation_mode"] = add_mode
    add_cfg["intermediary_waterfall"]["wind_ltsa_usd_per_kw_yr"] = 1.0
    tmp_path_cfg = REPO_ROOT / "config" / "spv" / "land_ownership_lease_waterfall.yaml"
    assert tmp_path_cfg.is_file()
    # Validate inline additive mode directly on compute helper using _allocate_opex_lines.
    from finance.spv_land_lease_waterfall import _allocate_opex_lines

    wl, bl, lom, carved = _allocate_opex_lines(
        opex_total=100_000.0,
        base_lease_target=20_000.0,
        wind_ltsa_target=9_500.0,
        bess_ltsa_target=1_000.0,
        reconciliation_mode="additive_ltsa_on_top_of_scenario_opex",
    )
    assert (wl, bl, lom, carved) == (9_500.0, 1_000.0, 100_000.0, 0.0)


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
        ({"enabled": "yes", "config_path": str(DEFAULT_CONFIG_REL)}, "boolean"),
        ({"enabled": True, "config_path": 123}, "string"),
        (
            {"enabled": True, "config_path": str(DEFAULT_CONFIG_REL), "extra": 1},
            "unknown",
        ),
        (
            {
                "enabled": True,
                "config_path": str(DEFAULT_CONFIG_REL),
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

    # Disabled block skips loading config_path.
    errs_off: list[str] = []
    validate_spv_commercial_structure_block(
        {"spv_commercial_structure": {"enabled": False, "config_path": "missing.yaml"}},
        errs_off,
        repo_root=REPO_ROOT,
    )
    assert errs_off == []

    # Path traversal, absolute path, symlink, and missing file refused.
    for bad_path in ("", "/etc/passwd", "../outside.yaml", "config/spv/missing.yaml"):
        with pytest.raises(SpvLandOwnershipWaterfallError):
            load_spv_waterfall_config(bad_path, repo_root=tmp_path)
    target = tmp_path / "real.yaml"
    target.write_text("schema: x\n", encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(target)
    with pytest.raises(SpvLandOwnershipWaterfallError, match="symlink"):
        load_spv_waterfall_config("link.yaml", repo_root=tmp_path)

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
