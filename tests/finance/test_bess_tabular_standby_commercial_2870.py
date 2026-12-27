"""Independent TEST-01 suite for BESS-1 (#2870): tabular curves, standby, held/combined."""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from analytics.evaluation_v14 import evaluate_with_overrides
from finance.bess_lcos import compute_lcos, compute_lcos_suite, resolve_lcos_specs
from finance.bess_revenue import (
    BESS_PROFILE_SCHEMA,
    SUPPORTED_BESS_REVENUE_MODELS,
    SUPPORTED_SOH_MODELS,
    bess_revenue_lkr_for_year,
    bess_rte_for_year,
    bess_standby_cost_lkr_for_year,
    bol_overbuild_diagnostics,
    load_bess_profile,
    mdsc_soh_for_year,
    resolve_bess_specs,
)
from finance.cashflow_v14 import build_annual_rows, build_annual_rows_efficient
from finance.cashflow_v14_production import validate_storage_capex_declared

REPO_ROOT = Path(__file__).resolve().parents[2]
ENVISION_PROFILE_REL = (
    "config/bess_profiles/envision_11mw_44mwh_synthetic_placeholder.yaml"
)
ENVISION_SOH_CURVE = (
    1.000,
    0.982,
    0.957,
    0.937,
    0.918,
    0.900,
    0.884,
    0.869,
    0.854,
    0.840,
    0.827,
    0.814,
    0.802,
    0.790,
    0.778,
    0.767,
)
ENVISION_RTE_CURVE = (
    0.869,
    0.866,
    0.864,
    0.862,
    0.861,
    0.860,
    0.858,
    0.857,
    0.856,
    0.855,
    0.854,
    0.853,
    0.852,
    0.851,
    0.850,
    0.850,
)


def _load_scenario(rel_path: str) -> Dict[str, Any]:
    raw = yaml.safe_load((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def _minimal_bess_cfg(
    revenue: Dict[str, Any],
    *,
    power_mw: float = 11.0,
    duration_h: float = 4.0,
    capex_usd: float | None = 15_000_000.0,
    standby: Dict[str, Any] | None = None,
    project_life: int = 15,
    extra_block: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    block: Dict[str, Any] = {
        "type": "bess",
        "power_mw": power_mw,
        "duration_h": duration_h,
        "revenue": revenue,
    }
    if capex_usd is not None:
        block["capex_usd"] = capex_usd
    if standby is not None:
        block["standby"] = standby
    if extra_block:
        block.update(extra_block)
    return {
        "project": {"life_years": project_life},
        "generation": {"technologies": {"bess_unit": block}},
    }


def test_supported_enums_expose_new_models() -> None:
    assert "tabular_curve" in SUPPORTED_SOH_MODELS
    assert "held" in SUPPORTED_BESS_REVENUE_MODELS
    assert "capacity_charge_plus_night_peak" in SUPPORTED_BESS_REVENUE_MODELS


def test_envision_placeholder_profile_loads_with_provenance() -> None:
    profile = load_bess_profile(ENVISION_PROFILE_REL)
    assert profile["schema"] == BESS_PROFILE_SCHEMA
    assert profile["status"] == "synthetic_placeholder"
    assert "SYNTHETIC PLACEHOLDER" in profile["disclaimer"]
    assert profile["source_sha256"] == (
        "0cf77ec5d7615c611e0a5cbbf7ab8c3f8a6a722e5b31e42a25fad27f88841e86"
    )
    assert profile["soh_curve"] == ENVISION_SOH_CURVE
    assert profile["rte_ac_incl_aux_curve"] == ENVISION_RTE_CURVE
    assert profile["installed_energy_mwh"] == pytest.approx(48.2)
    assert profile["bol_usable_ratio"] == pytest.approx(0.91078838)


def test_tabular_curve_profile_and_augmentation_reset() -> None:
    cfg = _minimal_bess_cfg(
        {
            "model": "capacity_charge",
            "capacity_charge_lkr_per_mw_month": 5_000_000.0,
            "contract_years": 15,
            "soh_model": "tabular_curve",
            "profile_path": ENVISION_PROFILE_REL,
            "augmentation_schedule": [{"year": 8, "capex_usd": 2_000_000.0}],
        },
        project_life=20,
    )
    specs = resolve_bess_specs(cfg)
    assert specs is not None
    spec = specs[0]
    assert spec["soh_model"] == "tabular_curve"
    assert spec["profile_path"] == ENVISION_PROFILE_REL
    assert spec["soh_curve"] == ENVISION_SOH_CURVE
    assert spec["rte_curve"] == ENVISION_RTE_CURVE
    assert spec["installed_energy_mwh"] == pytest.approx(48.2)
    assert spec["bol_usable_ratio"] == pytest.approx(0.91078838)

    # Pre-augmentation: year_index 0..6 follows ENVISION_SOH_CURVE[0..6].
    for y in range(7):
        assert mdsc_soh_for_year(spec, y) == pytest.approx(ENVISION_SOH_CURVE[y])
        assert bess_rte_for_year(spec, y) == pytest.approx(ENVISION_RTE_CURVE[y])

    # Year 8 (0-based index 7) resets fade origin to index 0 of the curve.
    assert mdsc_soh_for_year(spec, 7) == pytest.approx(1.000)
    assert bess_rte_for_year(spec, 7) == pytest.approx(0.869)
    assert mdsc_soh_for_year(spec, 8) == pytest.approx(0.982)
    assert bess_rte_for_year(spec, 8) == pytest.approx(0.866)
    assert mdsc_soh_for_year(spec, 14) == pytest.approx(ENVISION_SOH_CURVE[7])

    # Beyond curve end clamps to last entry (bounded by mdsc_floor_soh).
    no_aug = copy.deepcopy(spec)
    no_aug["augmentation_events"] = []
    assert mdsc_soh_for_year(no_aug, 20) == pytest.approx(ENVISION_SOH_CURVE[-1])
    assert bess_rte_for_year(no_aug, 20) == pytest.approx(ENVISION_RTE_CURVE[-1])


def test_tabular_curve_inline_normalizes_and_respects_floor() -> None:
    cfg = _minimal_bess_cfg(
        {
            "model": "energy_tariff",
            "tariff_lkr_per_kwh": 45.0,
            "cycles_per_year": 300.0,
            "soh_model": "tabular_curve",
            "soh_curve": [0.95, 0.90, 0.80, 0.60],
            "rte_curve": [0.88, 0.86, 0.84],
            "mdsc_floor_soh": 0.75,
        }
    )
    specs = resolve_bess_specs(cfg)
    assert specs is not None
    spec = specs[0]
    assert mdsc_soh_for_year(spec, 0) == pytest.approx(1.0)
    assert mdsc_soh_for_year(spec, 1) == pytest.approx(0.90 / 0.95)
    assert mdsc_soh_for_year(spec, 2) == pytest.approx(0.80 / 0.95)
    assert mdsc_soh_for_year(spec, 3) == pytest.approx(
        0.75
    )  # floor wins over 0.60/0.95
    assert bess_rte_for_year(spec, 2) == pytest.approx(0.84)
    assert bess_rte_for_year(spec, 10) == pytest.approx(0.84)

    # Energy tariff revenue uses year-indexed RTE and normalized SoH.
    expected_y1 = 44.0 * 1000.0 * 300.0 * 0.86 * 1.0 * 45.0 * (0.90 / 0.95)
    assert bess_revenue_lkr_for_year(specs, 1) == pytest.approx(expected_y1)


def test_held_model_zero_revenue_capex_exemption_and_lcos() -> None:
    cfg = _minimal_bess_cfg(
        {
            "model": "held",
            "soh_model": "tabular_curve",
            "profile_path": ENVISION_PROFILE_REL,
            "standby_load_kw": 100.0,
            "standby_tariff_lkr_per_kwh": 25.0,
        },
        capex_usd=None,
    )
    # Non-revenue-producing held units are exempt from the BESS-3 positive-capex guard.
    validate_storage_capex_declared(cfg)

    specs = resolve_bess_specs(cfg)
    assert specs is not None
    assert bess_revenue_lkr_for_year(specs, 0) == 0.0
    assert bess_revenue_lkr_for_year(specs, 5) == 0.0
    assert bess_standby_cost_lkr_for_year(specs, 0) == pytest.approx(
        100.0 * 8760.0 * 25.0
    )

    lcos_results = compute_lcos_suite(cfg, wacc=0.10, project_years=15)
    assert len(lcos_results) == 1
    assert lcos_results[0].pv_discharged_mwh == 0.0
    assert lcos_results[0].lcos_usd_per_mwh is None
    assert any("held BESS" in n for n in lcos_results[0].notes)

    # Revenue-producing models still fail BESS-3 without positive capex_usd.
    rev_cfg = _minimal_bess_cfg(
        {
            "model": "capacity_charge_plus_night_peak",
            "capacity_charge_lkr_per_mw_month": 1_000_000.0,
            "tariff_lkr_per_kwh": 40.0,
        },
        capex_usd=None,
    )
    with pytest.raises(ValueError, match="BESS-3"):
        validate_storage_capex_declared(rev_cfg)


def test_capacity_charge_plus_night_peak_closed_form_and_lcos() -> None:
    cfg = _minimal_bess_cfg(
        {
            "model": "capacity_charge_plus_night_peak",
            "capacity_charge_lkr_per_mw_month": 2_000_000.0,
            "dispatchable_ratio": 0.95,
            "availability_factor": 0.98,
            "tariff_lkr_per_kwh": 42.0,
            "cycles_per_year": 250.0,
            "depth_of_discharge": 0.50,
            "soh_model": "tabular_curve",
            "profile_path": ENVISION_PROFILE_REL,
            "contract_years": 15,
        },
        power_mw=10.0,
        duration_h=4.0,
    )
    specs = resolve_bess_specs(cfg)
    assert specs is not None
    cap_part = 2_000_000.0 * 10.0 * 12.0 * 0.98 * 0.95
    for y in (0, 5, 14):
        np_part = 40.0 * 1000.0 * 250.0 * 0.50 * ENVISION_RTE_CURVE[y] * 0.98 * 42.0
        expected = (cap_part + np_part) * ENVISION_SOH_CURVE[y]
        assert bess_revenue_lkr_for_year(specs, y) == pytest.approx(expected)

    # LCOS uses DoD=0.50 and the year-indexed RTE + SoH curve identically.
    lcos_specs = resolve_lcos_specs(cfg)
    assert lcos_specs is not None
    res = compute_lcos(lcos_specs[0], wacc=0.0, project_years=15)
    expected_mwh = sum(
        40.0 * 250.0 * 0.50 * ENVISION_RTE_CURVE[y] * ENVISION_SOH_CURVE[y]
        for y in range(15)
    )
    assert res.pv_discharged_mwh == pytest.approx(expected_mwh)
    assert res.lcos_usd_per_mwh == pytest.approx(res.pv_costs_usd / expected_mwh)


def test_standby_cost_fixed_and_scenario_tariff_modes() -> None:
    fixed_cfg = _minimal_bess_cfg(
        {"model": "capacity_charge", "capacity_charge_lkr_per_mw_month": 1_000_000.0},
        power_mw=10.0,
        standby={
            "standby_load_kw": 120.0,
            "converter_idle_loss_pct": 0.005,  # 0.5% * 10 MW * 1000 = 50 kW
            "standby_hours_per_year": 4000.0,
            "standby_tariff_lkr_per_kwh": 30.0,
        },
    )
    fixed_specs = resolve_bess_specs(fixed_cfg)
    assert fixed_specs is not None
    assert fixed_specs[0]["total_standby_kw"] == pytest.approx(170.0)
    assert bess_standby_cost_lkr_for_year(fixed_specs, 0, 99.0) == pytest.approx(
        170.0 * 4000.0 * 30.0
    )

    scen_cfg = _minimal_bess_cfg(
        {
            "model": "capacity_charge",
            "capacity_charge_lkr_per_mw_month": 1_000_000.0,
            "converter_idle_loss_pct": 0.002,  # 20 kW
            "standby_tariff_from_scenario_tariff": True,
        },
        power_mw=10.0,
    )
    scen_specs = resolve_bess_specs(scen_cfg)
    assert scen_specs is not None
    assert bess_standby_cost_lkr_for_year(scen_specs, 0, 36.5) == pytest.approx(
        20.0 * 8760.0 * 36.5
    )


def test_bol_overbuild_diagnostics_surfaces_1_1_times_0_91_trap() -> None:
    trap_spec = {
        "energy_mwh": 40.0,
        "installed_energy_mwh": 44.0,  # 1.1x nameplate overbuild
        "bol_usable_ratio": 0.91,  # 44.0 * 0.91 = 40.04 MWh at BoL
        "soh_model": "geometric",
        "mdsc_fade_pct_annual": 0.015,
        "mdsc_floor_soh": 0.70,
    }
    bol = bol_overbuild_diagnostics(trap_spec, horizon_years=0)
    assert bol["bol_usable_mwh"] == pytest.approx(40.04)
    assert bol["meets_eol_requirement"] is True
    assert bol["shortfall_mwh"] == 0.0

    eol = bol_overbuild_diagnostics(trap_spec, horizon_years=15)
    expected_soh = (1.0 - 0.015) ** 15
    assert eol["eol_soh"] == pytest.approx(expected_soh)
    assert eol["eol_usable_mwh"] == pytest.approx(40.04 * expected_soh)
    assert eol["meets_eol_requirement"] is False
    assert eol["shortfall_mwh"] == pytest.approx(40.0 - 40.04 * expected_soh)

    env_cfg = _minimal_bess_cfg(
        {
            "model": "capacity_charge",
            "capacity_charge_lkr_per_mw_month": 1_000_000.0,
            "soh_model": "tabular_curve",
            "profile_path": ENVISION_PROFILE_REL,
        },
        power_mw=11.0,
        duration_h=4.0,
    )
    env_spec = resolve_bess_specs(env_cfg)
    assert env_spec is not None
    env_eol = bol_overbuild_diagnostics(env_spec[0], horizon_years=15)
    assert env_eol["eol_soh"] == pytest.approx(0.767)
    assert env_eol["eol_usable_mwh"] == pytest.approx(48.2 * 0.91078838 * 0.767)
    assert env_eol["meets_eol_requirement"] is False


def test_both_cashflow_builders_match_and_respond_monotonically(tmp_path: Path) -> None:
    base_cfg = _load_scenario("scenarios/ceb_bess_10mw_capacity_charge.yaml")
    cfg = copy.deepcopy(base_cfg)
    bess_rev = cfg["generation"]["technologies"]["bess_unit"]["revenue"]
    bess_rev["model"] = "capacity_charge_plus_night_peak"
    bess_rev["tariff_lkr_per_kwh"] = 45.0
    bess_rev["cycles_per_year"] = 200.0
    bess_rev["depth_of_discharge"] = 0.45
    bess_rev["soh_model"] = "tabular_curve"
    bess_rev["profile_path"] = ENVISION_PROFILE_REL
    bess_rev.pop("mdsc_fade_pct_annual", None)
    bess_rev["standby_load_kw"] = 150.0
    bess_rev["converter_idle_loss_pct"] = 0.004
    bess_rev["standby_tariff_lkr_per_kwh"] = 28.0

    base_rows = build_annual_rows(cfg)
    eff_rows = build_annual_rows_efficient(cfg)
    assert len(base_rows) == len(eff_rows)
    for row_s, row_e in zip(base_rows, eff_rows, strict=True):
        assert set(row_s.keys()) == set(row_e.keys())
        for key in row_s:
            assert row_s[key] == pytest.approx(row_e[key], rel=1e-12, abs=1e-6)
        assert row_e["bess_standby_cost_lkr"] == pytest.approx(
            (150.0 + 0.004 * 10.0 * 1000.0) * 8760.0 * 28.0
        )

    def _eval(data: Dict[str, Any], label: str) -> Dict[str, Any]:
        path = tmp_path / f"{label}.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        return evaluate_with_overrides(str(path), {})

    # Responsiveness guards via evaluate_with_overrides (standby up => IRR down;
    # capacity charge or tariff up => IRR up).
    res_base = _eval(cfg, "base")
    cfg_high_standby = copy.deepcopy(cfg)
    cfg_high_standby["generation"]["technologies"]["bess_unit"]["revenue"][
        "standby_load_kw"
    ] = 500.0
    res_standby = _eval(cfg_high_standby, "high_standby")
    assert res_standby["project_irr"] < res_base["project_irr"]

    cfg_high_cap = copy.deepcopy(cfg)
    cfg_high_cap["generation"]["technologies"]["bess_unit"]["revenue"][
        "capacity_charge_lkr_per_mw_month"
    ] *= 1.15
    res_cap = _eval(cfg_high_cap, "high_cap")
    assert res_cap["project_irr"] > res_base["project_irr"]

    cfg_high_tariff = copy.deepcopy(cfg)
    cfg_high_tariff["generation"]["technologies"]["bess_unit"]["revenue"][
        "tariff_lkr_per_kwh"
    ] = 55.0
    res_tariff = _eval(cfg_high_tariff, "high_tariff")
    assert res_tariff["project_irr"] > res_base["project_irr"]

    # Stronger SoH fade lowers project_irr monotonically.
    cfg_faster_fade = copy.deepcopy(cfg)
    rev_f = cfg_faster_fade["generation"]["technologies"]["bess_unit"]["revenue"]
    rev_f.pop("profile_path")
    rev_f["soh_curve"] = [v * (0.98**i) for i, v in enumerate(ENVISION_SOH_CURVE)]
    res_fade = _eval(cfg_faster_fade, "faster_fade")
    assert res_fade["project_irr"] < res_base["project_irr"]


@pytest.mark.parametrize(
    ("revenue", "standby", "match"),
    [
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
                "soh_curve": [1.0, 0.9],
                "mdsc_fade_pct_annual": 0.02,
            },
            None,
            "cannot be combined",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
                "soh_curve": [1.0, 0.9],
                "calendar_fade_pct_annual": 0.01,
            },
            None,
            "cannot be combined",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "geometric",
                "soh_curve": [1.0, 0.9],
            },
            None,
            "tabular_curve",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
            },
            None,
            "either 'soh_curve' or 'profile_path'",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
                "soh_curve": [1.0, 0.9],
                "profile_path": ENVISION_PROFILE_REL,
            },
            None,
            "not both",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
                "soh_curve": [],
            },
            None,
            "non-empty",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
                "soh_curve": [1.0, 1.05],
            },
            None,
            r"\(0, 1\]",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
                "soh_curve": [0.95, 0.97],
            },
            None,
            "non-increasing",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "soh_model": "tabular_curve",
                "soh_curve": [1.0, float("nan")],
            },
            None,
            r"\(0, 1\]",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "standby_load_kw": 50.0,
            },
            None,
            "standby_tariff_lkr_per_kwh",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "standby_load_kw": 50.0,
                "standby_tariff_lkr_per_kwh": 20.0,
                "standby_tariff_from_scenario_tariff": True,
            },
            None,
            "mutually exclusive",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "standby_load_kw": 50.0,
                "standby_tariff_lkr_per_kwh": 20.0,
            },
            {"standby_load_kw": 60.0},
            "both 'revenue' and 'standby'",
        ),
        (
            {
                "model": "capacity_charge",
                "capacity_charge_lkr_per_mw_month": 1.0,
                "standby_hours_per_year": 8785.0,
            },
            None,
            "8784",
        ),
    ],
)
def test_fail_loud_validation_guards(
    revenue: Dict[str, Any], standby: Dict[str, Any] | None, match: str
) -> None:
    cfg = _minimal_bess_cfg(revenue, standby=standby)
    with pytest.raises(ValueError, match=match):
        resolve_bess_specs(cfg)


def test_load_bess_profile_rejects_missing_wrong_schema_and_symlink(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        load_bess_profile(tmp_path / "missing.yaml", allow_external=True)

    bad_schema = tmp_path / "bad_schema.yaml"
    bad_schema.write_text("schema: wrong.v1\nsoh_curve: [1.0, 0.9]\n", encoding="utf-8")
    with pytest.raises(ValueError, match=BESS_PROFILE_SCHEMA):
        load_bess_profile(bad_schema, allow_external=True)

    # Leaf symlink rejected.
    link_path = tmp_path / "link.yaml"
    link_path.symlink_to(bad_schema)
    with pytest.raises(ValueError, match="symlink"):
        load_bess_profile(link_path, allow_external=True)

    # Parent-directory symlink rejected (A2874-01).
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    profile_inside = real_dir / "valid.yaml"
    profile_inside.write_text(
        f"schema: {BESS_PROFILE_SCHEMA}\nsoh_curve: [1.0, 0.9]\n",
        encoding="utf-8",
    )
    parent_link = tmp_path / "dir_link"
    parent_link.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        load_bess_profile(parent_link / "valid.yaml", allow_external=True)

    # Relative path traversal rejected.
    with pytest.raises(ValueError, match="escapes repository root"):
        load_bess_profile("../../etc/passwd")

    # Absolute path outside REPO_ROOT rejected by default and via resolve_bess_specs.
    with pytest.raises(ValueError, match="escapes repository root"):
        load_bess_profile(profile_inside)
    with pytest.raises(ValueError, match="escapes repository root"):
        resolve_bess_specs(
            _minimal_bess_cfg(
                {
                    "model": "capacity_charge",
                    "capacity_charge_lkr_per_mw_month": 1.0,
                    "soh_model": "tabular_curve",
                    "profile_path": str(profile_inside),
                }
            )
        )


def test_scalar_rte_and_rte_curve_mutual_exclusion() -> None:
    # Inline rte_curve + scalar round_trip_efficiency refused (A2874-02).
    with pytest.raises(ValueError, match="round_trip_efficiency"):
        resolve_bess_specs(
            _minimal_bess_cfg(
                {
                    "model": "energy_tariff",
                    "tariff_lkr_per_kwh": 45.0,
                    "round_trip_efficiency": 0.85,
                    "rte_curve": [0.88, 0.86],
                }
            )
        )

    # Profile rte_ac_incl_aux_curve + scalar round_trip_efficiency refused (A2874-02).
    with pytest.raises(ValueError, match="round_trip_efficiency"):
        resolve_bess_specs(
            _minimal_bess_cfg(
                {
                    "model": "capacity_charge_plus_night_peak",
                    "capacity_charge_lkr_per_mw_month": 1_000_000.0,
                    "tariff_lkr_per_kwh": 45.0,
                    "round_trip_efficiency": 0.85,
                    "soh_model": "tabular_curve",
                    "profile_path": ENVISION_PROFILE_REL,
                }
            )
        )


def test_spv_waterfall_extract_conserves_standby_cost_outflow() -> None:
    from finance.spv_land_lease_waterfall import _extract_spv_cashflow_series

    fx = 300.0
    rev_usd = 1_000_000.0
    opex_usd = 100_000.0
    stat_usd = 20_000.0
    sfee_usd = 5_000.0
    standby_usd = 35_000.0
    baug_usd = 10_000.0
    tax_usd = 50_000.0
    ds_usd = 200_000.0
    cf_pre_debt_usd = (
        rev_usd - opex_usd - stat_usd - sfee_usd - standby_usd - baug_usd - tax_usd
    )
    cf_after_debt_usd = cf_pre_debt_usd - ds_usd
    annual_rows = [
        {
            "year": 1.0,
            "fx_rate": fx,
            "revenue_usd": rev_usd,
            "opex_usd": opex_usd,
            "opex_lkr": opex_usd * fx,
            "total_statutory_deductions_lkr": stat_usd * fx,
            "senior_fee_lkr": sfee_usd * fx,
            "bess_standby_cost_lkr": standby_usd * fx,
            "bess_augmentation_capex_lkr": baug_usd * fx,
            "tax_lkr": tax_usd * fx,
            "risk_haircut_pct": 0.0,
            "debt_service_total": ds_usd,
            "wht_on_interest": 0.0,
            "balloon_resolution": 0.0,
        }
    ]
    equity_rows = [
        {
            "cf_pre_debt_usd": cf_pre_debt_usd,
            "cf_after_debt_usd": cf_after_debt_usd,
            "debt_service_usd": ds_usd,
            "balloon_resolution_usd": 0.0,
            "wht_on_interest_usd": 0.0,
        }
    ]
    wf = {
        "cash_conservation_abs_tol_usd": 1e-6,
        "opex_reconciliation_mode": "scenario_opex_inclusive_no_double_count",
    }
    series = _extract_spv_cashflow_series(
        annual_rows=annual_rows,
        equity_distributions=equity_rows,
        tax_cfg={"wht_gross_up": False},
        wf=wf,
        tl={},
        wind_ltsa_target=0.0,
        bess_ltsa_target=0.0,
        base_lease_target=0.0,
    )
    assert series["others"][0] == pytest.approx(
        stat_usd + sfee_usd + standby_usd + baug_usd
    )
    total_accounted = (
        series["debt_svc"][0]
        + series["wind_ltsa"][0]
        + series["bess_ltsa"][0]
        + series["local_om"][0]
        + series["taxes"][0]
        + series["others"][0]
        + cf_after_debt_usd
    )
    assert total_accounted == pytest.approx(rev_usd)


def test_committed_scenarios_zero_standby_and_kpi_invariance() -> None:
    from tests._canon import LENDER_EQUITY_IRR, LENDER_MIN_DSCR, LENDER_PROJECT_IRR

    expected = {
        "scenarios/dutchbay_lendercase_2025Q4.yaml": (
            LENDER_PROJECT_IRR,
            LENDER_EQUITY_IRR,
            LENDER_MIN_DSCR,
        ),
        "scenarios/ceb_bess_10mw_capacity_charge.yaml": (
            -0.05603868408711746,
            -0.11538645631082123,
            0.9022464554800647,
        ),
        "scenarios/ceb_solar_bess_nightpeak_10mw.yaml": (
            0.13581674060456753,
            0.1469001727500454,
            0.9806797288987376,
        ),
    }
    for rel_path, (exp_pirr, exp_eirr, exp_min_dscr) in expected.items():
        cfg = _load_scenario(rel_path)
        specs = resolve_bess_specs(cfg)
        assert math.isclose(bess_standby_cost_lkr_for_year(specs, 0, 50.0), 0.0)
        res = evaluate_with_overrides(str(REPO_ROOT / rel_path), {})
        assert res["project_irr"] == pytest.approx(exp_pirr, rel=0.0, abs=1e-12)
        assert res["equity_irr"] == pytest.approx(exp_eirr, rel=0.0, abs=1e-12)
        assert res["min_dscr"] == pytest.approx(exp_min_dscr, rel=0.0, abs=1e-12)
