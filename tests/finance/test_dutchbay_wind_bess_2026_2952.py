"""Validation tests for the reconciled DutchBay Wind + BESS 2026 scenario (#2952)."""

from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.run_identity import HOLD_UNION
from analytics.scenario_coherence import PASS as COHERENCE_PASS
from analytics.scenario_coherence import coherence_report
from analytics.scenario_loader import load_scenario_config
from analytics.schema_guard import validate_config_for_v14
from analytics.tariff_legal_status import resolve_scenario_status
from finance.cashflow_v14_fx import _fx_curve

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_REL = "scenarios/dutchbay_wind_bess_2026.yaml"
SCENARIO_PATH = REPO_ROOT / SCENARIO_REL
BESS_PRICING_PATH = REPO_ROOT / "conf" / "blue_whale_pv_bess_pricing.yaml"
WEB_BASE_SCENARIOS_PATH = REPO_ROOT / "conf" / "web_base_scenarios.yaml"

BYTE_PINNED_SCENARIO_SHA256: dict[str, str] = {
    "scenarios/blue_whale_wind_lot5b_2026.yaml": (
        "c5daa73959e094a969183521f754c52a6f778bb68d6ef1f0085e242f9e3113ac"
    ),
    "scenarios/blue_whale_solar_bess_lot5b_2026.yaml": (
        "085db228a7f5d961aab37ff30dc4dbb32e7a32a73aa4e98de2dd40f6384397f2"
    ),
    "scenarios/dutchbay_lendercase_2025Q4.yaml": (
        "d830d4954e50deb9cb747fb629e9137185ee2bfdc75bc1607f30b5d960181a67"
    ),
}

_REQUIRED_FINITE_KPIS = (
    "project_irr",
    "equity_irr",
    "project_npv",
    "min_dscr",
    "avg_dscr",
    "llcr",
    "plcr",
    "max_debt_usd",
    "total_cfads_usd",
)


def _load_raw_yaml() -> dict[str, Any]:
    raw = yaml.safe_load(SCENARIO_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_strict_schema_coherence_and_pipeline_execution() -> None:
    """Strict v14 schema guard, coherence report, and pipeline succeed cleanly."""
    raw = _load_raw_yaml()
    assert coherence_report(raw)["status"] == COHERENCE_PASS

    loaded = load_scenario_config(SCENARIO_PATH)
    validate_config_for_v14(
        raw_config=loaded,
        config_path=str(SCENARIO_PATH),
        modules=["cashflow", "debt"],
    )

    result = run_v14_pipeline(config=SCENARIO_PATH, validation_mode="strict")
    assert result["status"] == "success"
    assert result["validation_mode"] == "strict"
    assert tuple(result["hold_union"]) == tuple(HOLD_UNION)

    kpis = result["kpis"]
    for key in _REQUIRED_FINITE_KPIS:
        val = kpis.get(key)
        assert isinstance(val, (int, float)) and not isinstance(val, bool), key
        assert math.isfinite(float(val)), key

    assert float(kpis["min_dscr"]) >= float(raw["Financing_Terms"]["target_dscr"])
    assert float(kpis["max_debt_usd"]) > 0.0
    assert float(kpis["total_cfads_usd"]) > 0.0

    # Registered in web_base_scenarios and tariff_legal_status.
    web_reg = yaml.safe_load(WEB_BASE_SCENARIOS_PATH.read_text(encoding="utf-8"))
    assert web_reg["variants"].get("dutchbay_wind_bess_2026") == SCENARIO_REL
    tariff_status = resolve_scenario_status(raw, "dutchbay_wind_bess_2026")
    assert tariff_status.recorded is True
    assert tariff_status.headline.status == "unconfirmed"


def test_wind_bess_capex_and_generation_invariants() -> None:
    """Wind + BESS blocks reconcile cleanly with no solar block and BESS-3 roll-up."""
    raw = _load_raw_yaml()
    techs = raw["generation"]["technologies"]
    assert "wind" in techs
    assert "bess_1" in techs
    assert "solar" not in techs
    assert "solar" not in (raw.get("resource") or {})

    wind = techs["wind"]
    bess = techs["bess_1"]
    assert bess["type"] == "bess"
    assert bess["energy_mwh"] == pytest.approx(
        bess["power_mw"] * bess["duration_h"], abs=1e-9
    )

    bess_pricing = yaml.safe_load(BESS_PRICING_PATH.read_text(encoding="utf-8"))
    blend_mode_usd_per_kwh = float(bess_pricing["bess"]["all_in_usd_per_kwh"]["mode"])
    expected_bess_capex = bess["energy_mwh"] * 1000.0 * blend_mode_usd_per_kwh
    assert bess["capex_usd"] == pytest.approx(expected_bess_capex, abs=1.0)

    capex = raw["capex"]
    breakdown = capex["breakdown"]
    assert breakdown["bess_turnkey_usd"] == bess["capex_usd"]
    assert capex["usd_total"] == pytest.approx(sum(breakdown.values()), abs=1.0)
    assert capex["usd_total"] == pytest.approx(
        wind["capex_usd"] + bess["capex_usd"], abs=1.0
    )
    assert capex["capex_per_kw_usd"] == pytest.approx(
        capex["usd_total"] / (wind["capacity_mw"] * 1000.0), abs=0.01
    )
    assert raw["taxes_indirect"]["import_share_pct"] == pytest.approx(
        breakdown["wtg_supply_usd"] / capex["usd_total"], abs=1e-4
    )

    # Confirm Owner Wariyapola 220 kV & USD 12.768M DutchBay substation parameters.
    assert "Wariyapola South 220kV" in raw["project"]["grid_poi"]
    substation_usd = breakdown["grid_connection_usd"] + breakdown["substation_usd"]
    assert substation_usd == 12_768_000


def test_owner_substation_bess_and_fx_responsiveness_guards() -> None:
    """TEST-01 responsiveness: BESS revenue, capex, and -0.6785%/yr FX drive KPIs."""
    base_cfg = copy.deepcopy(dict(load_scenario_config(SCENARIO_PATH)))
    base_fx = float(base_cfg["fx"]["annual_depr"])
    assert base_fx == pytest.approx(-0.006785459727779635, abs=1e-12)

    # MC fx.annual_depr band must be centred on the Owner -0.6785%/yr base.
    fx_mc = next(
        p
        for p in base_cfg["monte_carlo"]["parameters"]
        if p["name"] == "fx.annual_depr"
    )
    assert 0.5 * (float(fx_mc["low"]) + float(fx_mc["high"])) == pytest.approx(
        base_fx, abs=1e-12
    )

    base_res = run_v14_pipeline(config=base_cfg, validation_mode="strict")
    base_kpis = base_res["kpis"]

    # 1. FX responsiveness & closed-form curve oracle.
    years = int(base_cfg["project"]["life_years"])
    offset = int(base_cfg["Financing_Terms"]["construction_periods"])
    s0 = float(base_cfg["fx"]["start_lkr_per_usd"])
    curve = _fx_curve(base_cfg, years, period_offset=offset)
    oracle = [s0 * ((1.0 + base_fx) ** (t + offset)) for t in range(years)]
    for got, exp in zip(curve, oracle, strict=True):
        assert got == pytest.approx(exp, rel=1e-12)

    depr_cfg = copy.deepcopy(base_cfg)
    depr_cfg["fx"]["annual_depr"] = 0.0589
    depr_res = run_v14_pipeline(config=depr_cfg, validation_mode="strict")
    assert float(depr_res["kpis"]["project_irr"]) < float(base_kpis["project_irr"])
    assert float(depr_res["kpis"]["project_npv"]) < float(base_kpis["project_npv"])

    # 2. BESS capacity-charge revenue responsiveness.
    no_bess_rev_cfg = copy.deepcopy(base_cfg)
    no_bess_rev_cfg["generation"]["technologies"]["bess_1"]["revenue"][
        "capacity_charge_lkr_per_mw_month"
    ] = 0.0
    no_bess_rev_res = run_v14_pipeline(config=no_bess_rev_cfg, validation_mode="strict")
    assert float(no_bess_rev_res["kpis"]["total_cfads_usd"]) < float(
        base_kpis["total_cfads_usd"]
    )
    assert float(no_bess_rev_res["kpis"]["project_irr"]) < float(
        base_kpis["project_irr"]
    )

    # 3. Substation / capex responsiveness (varying grid_connection + substation costs).
    higher_sub_cfg = copy.deepcopy(base_cfg)
    delta_usd = 5_492_000.0
    higher_sub_cfg["capex"]["breakdown"]["substation_usd"] += delta_usd
    higher_sub_cfg["capex"]["usd_total"] += delta_usd
    higher_sub_res = run_v14_pipeline(config=higher_sub_cfg, validation_mode="strict")
    assert float(higher_sub_res["kpis"]["project_irr"]) < float(
        base_kpis["project_irr"]
    )
    assert float(higher_sub_res["kpis"]["project_npv"]) < float(
        base_kpis["project_npv"]
    )


def test_active_hold_wording_and_byte_pinned_scenarios_intact() -> None:
    """No stale active F-5 wording, HOLD_UNION preserved, and 3 pinned files untouched."""
    text = SCENARIO_PATH.read_text(encoding="utf-8")
    assert "the F-5 HOLD still applies" not in text
    assert "#1110" in HOLD_UNION
    assert "v15.6.1" in HOLD_UNION
    assert "F-5" not in HOLD_UNION

    for rel, expected_sha in BYTE_PINNED_SCENARIO_SHA256.items():
        actual_sha = hashlib.sha256((REPO_ROOT / rel).read_bytes()).hexdigest()
        assert actual_sha == expected_sha, f"Byte-pinned scenario mutated: {rel}"
