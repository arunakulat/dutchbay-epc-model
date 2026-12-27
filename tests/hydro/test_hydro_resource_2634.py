"""Independent TEST-01 oracles & integration tests for hydro_resource (#2634)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from omegaconf import OmegaConf
from pydantic import ValidationError

from analytics.portfolio.generation_aggregator import build_multi_tech_from_run
from analytics.portfolio.tech_wbs import build_multi_tech_wbs
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from finance.cashflow_v14_production import resolve_tech_generation_specs
from hydro_resource.cashflow_adapter import (
    HydroAdapterDriftError,
    HydroCashflowExport,
    build_hydro_cashflow_export,
    hydro_export_to_scenario_patch,
)
from hydro_resource.contracts import (
    DEFAULT_HYDRO_DEFAULTS_PATH,
    HYDRO_EXPORT_SCHEMA_ID,
    HydroAssessmentExport,
    HydroError,
    HydrologySeriesInput,
    HydroMonthlyResult,
    HydroPlantSpec,
    canonical_json_bytes,
    compute_hydro_export_sha256,
    load_hydro_physical_defaults,
    parse_strict_json_object,
    read_regular_file_bytes,
    write_regular_file_bytes,
)
from hydro_resource.hydro_producer import (
    compute_hydro_assessment,
    verify_hydro_assessment_export,
)
from scripts.run_hydro_assessment_hydra import main as hydra_main
from scripts.run_hydro_assessment_hydra import run_hydro_cli

REPO_ROOT = Path(__file__).resolve().parents[2]
HYDRO_SHA = "a" * 64


def _ror_plant(**overrides: Any) -> HydroPlantSpec:
    base: dict[str, Any] = {
        "gross_head_m": 100.0,
        "penstock_head_loss_pct": 5.0,
        "design_flow_m3s": 10.0,
        "min_turbine_flow_m3s": 2.0,
        "ecological_residual_flow_m3s": 1.0,
        "rated_capacity_mw": 8.0,
        "turbine_efficiency_pct": 90.0,
        "generator_efficiency_pct": 96.0,
        "transformer_availability_pct": 98.0,
        "scheme_type": "run_of_river",
    }
    base.update(overrides)
    return HydroPlantSpec(**base)


def _pondage_plant(**overrides: Any) -> HydroPlantSpec:
    base: dict[str, Any] = {
        "gross_head_m": 100.0,
        "penstock_head_loss_pct": 5.0,
        "design_flow_m3s": 10.0,
        "min_turbine_flow_m3s": 4.0,
        "ecological_residual_flow_m3s": 1.0,
        "rated_capacity_mw": 8.0,
        "turbine_efficiency_pct": 90.0,
        "generator_efficiency_pct": 96.0,
        "transformer_availability_pct": 98.0,
        "scheme_type": "pondage",
        "pondage_active_storage_m3": 15_000_000.0,
        "initial_pondage_storage_m3": 0.0,
    }
    base.update(overrides)
    return HydroPlantSpec(**base)


def _resign_export(payload: dict[str, Any]) -> dict[str, Any]:
    copy_d: dict[str, Any] = json.loads(json.dumps(payload))
    copy_d["export_sha256"] = compute_hydro_export_sha256(copy_d)
    return copy_d


def test_constant_flow_monthly_and_flat_fdc_closed_form_oracle(
    tmp_path: Path,
) -> None:
    """TEST-01 oracle: hand-derived hydraulic power law for constant monthly & flat FDC."""
    plant = _ror_plant()
    q_const = 6.0  # Q_eco=1.0 -> Q_above_eco=5.0 (>= Q_min=2.0, <= Q_design=10.0)
    h_net = 100.0 * (1.0 - 0.05)
    eta = 0.90 * 0.96
    p_mw_oracle = min(8.0, (eta * 1000.0 * 9.80665 * h_net * 5.0) / 1e6)
    e_gwh_oracle = (p_mw_oracle * 8760.0 * 0.98) / 1000.0
    cf_oracle = (e_gwh_oracle * 1000.0) / (8.0 * 8760.0)
    # Unclamped bypassed hydraulic potential of (Q_eco=1.0 + Q_spill=0.0), no avail derate
    bypass_gwh_oracle = ((eta * 1000.0 * 9.80665 * h_net * 1.0) / 1e6) * 8760.0 / 1000.0

    monthly_res = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(q_const,) * 12,
            source_locator="synthetic://const-monthly",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    gauge_csv = tmp_path / "gauge_2025.csv"
    gauge_bytes = b"quantile,flow_m3s\nQ5,6.0\nQ50,6.0\nQ95,6.0\n"
    gauge_csv.write_bytes(gauge_bytes)
    gauge_sha = hashlib.sha256(gauge_bytes).hexdigest()

    auth_hydrology = HydrologySeriesInput(
        series_mode="fdc_quantiles_m3s",
        fdc_quantiles_m3s={"Q5": q_const, "Q50": q_const, "Q95": q_const},
        source_locator=gauge_csv.as_uri(),
        hydrology_sha256=gauge_sha,
        data_mode="authenticated_gauge",
    )
    # Default-off gate refuses authenticated_gauge without explicit opt-in
    with pytest.raises(HydroError, match="allow_authenticated_gauge=True"):
        compute_hydro_assessment(plant, auth_hydrology)
    # Synthetic locator is refused even when allow_authenticated_gauge=True
    with pytest.raises(HydroError, match="refuses synthetic source_locator"):
        compute_hydro_assessment(
            plant,
            auth_hydrology.model_copy(
                update={"source_locator": "synthetic://flat-fdc"}
            ),
            allow_authenticated_gauge=True,
        )
    fdc_res = compute_hydro_assessment(
        plant, auth_hydrology, allow_authenticated_gauge=True
    )
    with pytest.raises(HydroError, match="allow_authenticated_gauge=True"):
        verify_hydro_assessment_export(fdc_res.model_dump(mode="json"))

    for exp, allow_auth in ((monthly_res, False), (fdc_res, True)):
        assert exp.schema_id == HYDRO_EXPORT_SCHEMA_ID
        assert exp.annual_hours == 8760
        assert exp.net_head_m == pytest.approx(h_net, rel=1e-12)
        assert exp.net_aep_p50_gwh == pytest.approx(e_gwh_oracle, rel=1e-12)
        assert exp.net_aep_p75_gwh == pytest.approx(e_gwh_oracle * 0.92, rel=1e-12)
        assert exp.net_aep_p90_gwh == pytest.approx(e_gwh_oracle * 0.85, rel=1e-12)
        assert exp.capacity_factor_p50_decimal == pytest.approx(cf_oracle, rel=1e-12)
        assert exp.capacity_factor_p50_pct == pytest.approx(
            cf_oracle * 100.0, rel=1e-12
        )
        assert exp.ecological_flow_spill_gwh == pytest.approx(
            bypass_gwh_oracle, rel=1e-12
        )
        assert exp.hold_union == HOLD_UNION
        assert exp.non_reliance_notice == F5_NON_RELIANCE_NOTICE
        assert exp.release_authorized is False
        assert (
            verify_hydro_assessment_export(
                exp.model_dump(mode="json"), allow_authenticated_gauge=allow_auth
            )
            == exp
        )

    assert monthly_res.bankable is False
    assert fdc_res.bankable is False  # active HOLD_UNION keeps bankable=False (#2958)
    assert len(monthly_res.monthly_results) == 12
    assert fdc_res.monthly_results == ()

    # Rated capacity clamp when high flow would exceed 8.0 MW nameplate
    clamped = compute_hydro_assessment(
        _ror_plant(design_flow_m3s=25.0),
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(20.0,) * 12,
            source_locator="synthetic://high-flow",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    assert clamped.net_aep_p50_gwh == pytest.approx((8.0 * 8760.0 * 0.98) / 1000.0)


def test_zero_flow_low_flow_shutdown_and_eco_dominance_oracles() -> None:
    """TEST-01 oracle: eco dominance (Q_in <= Q_eco) & shutdown (Q_avail < Q_min)."""
    plant = _ror_plant(ecological_residual_flow_m3s=2.0, min_turbine_flow_m3s=3.0)
    # Months: 0.0 (dry), 1.5 (eco dominant), 2.0 (exact eco), 4.0 (Q_avail=2.0 < Q_min=3.0 -> spill!)
    inflows = (0.0, 1.5, 2.0, 4.0) * 3
    res = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=inflows,
            source_locator="synthetic://eco-low",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    assert res.net_aep_p50_gwh == 0.0
    assert res.capacity_factor_p50_decimal == 0.0
    # Month 1 (0.0): all zero
    m0 = res.monthly_results[0]
    assert (
        m0.mean_eco_flow_m3s,
        m0.mean_turbined_flow_m3s,
        m0.mean_spill_flow_m3s,
    ) == (
        0.0,
        0.0,
        0.0,
    )
    # Month 2 (1.5 <= 2.0): all inflow goes to eco release, zero spill
    m1 = res.monthly_results[1]
    assert (
        m1.mean_eco_flow_m3s,
        m1.mean_turbined_flow_m3s,
        m1.mean_spill_flow_m3s,
    ) == (
        1.5,
        0.0,
        0.0,
    )
    # Month 4 (4.0): 2.0 eco, 0.0 turbined (< Q_min 3.0), 2.0 spilled
    m3 = res.monthly_results[3]
    assert (
        m3.mean_eco_flow_m3s,
        m3.mean_turbined_flow_m3s,
        m3.mean_spill_flow_m3s,
    ) == (
        2.0,
        0.0,
        2.0,
    )
    h_net = 100.0 * (1.0 - 0.05)
    eta = 0.90 * 0.96
    april_hours = 30.0 * 24.0
    m3_bypass_oracle = (
        ((eta * 1000.0 * 9.80665 * h_net * 4.0) / 1e6) * april_hours / 1000.0
    )
    assert m3.eco_spill_energy_gwh == pytest.approx(m3_bypass_oracle, rel=1e-12)

    # Unclamped bypass potential exceeds rated_capacity_mw at extreme flood flow
    flood = compute_hydro_assessment(
        _ror_plant(design_flow_m3s=10.0, ecological_residual_flow_m3s=1.0),
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(30.0,) * 12,
            source_locator="synthetic://flood",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    expected_flood_bypass = (
        ((eta * 1000.0 * 9.80665 * h_net * 20.0) / 1e6) * 8760.0 / 1000.0
    )
    assert flood.ecological_flow_spill_gwh == pytest.approx(
        expected_flood_bypass, rel=1e-12
    )
    assert flood.ecological_flow_spill_gwh > (8.0 * 8760.0) / 1000.0


def test_daily_common_leap_and_sloped_fdc_integration() -> None:
    plant = _ror_plant()
    # Common 365-day & leap 366-day constant flow -> identical CF
    common = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="daily_flow_m3s",
            daily_inflow_m3s=(6.0,) * 365,
            source_locator="synthetic://daily-365",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    leap = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="daily_flow_m3s",
            daily_inflow_m3s=(6.0,) * 366,
            source_locator="synthetic://daily-366",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    assert common.capacity_factor_p50_decimal == pytest.approx(
        leap.capacity_factor_p50_decimal, rel=1e-12
    )
    assert leap.net_aep_p50_gwh == pytest.approx(
        common.net_aep_p50_gwh * (366.0 / 365.0), rel=1e-12
    )

    # Exact kink-split analytical oracle on [Q50=6.0, Q90=2.0] with Q_eco=1.0, Q_min=2.0
    k_mw_per_m3s = (0.90 * 0.96 * 1000.0 * 9.80665 * 95.0) / 1e6
    seg_mean_mw = 0.3 * 3.5 * k_mw_per_m3s
    assert seg_mean_mw == pytest.approx(0.8451763236, rel=1e-12)
    fdc_kink = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="fdc_quantiles_m3s",
            fdc_quantiles_m3s={"Q50": 6.0, "Q90": 2.0},
            source_locator="synthetic://kink-fdc",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    # Full [0,1] clamped curve: [0,0.5] Q=6 -> 5*K; [0.5,0.8] Q:6->3+ -> 0.8451763236; [0.8,1.0] -> 0
    total_mean_mw = 0.5 * (5.0 * k_mw_per_m3s) + seg_mean_mw
    expected_kink_gwh = (total_mean_mw * 8760.0 * 0.98) / 1000.0
    assert fdc_kink.net_aep_p50_gwh == pytest.approx(expected_kink_gwh, rel=1e-12)
    # Bypass flow: [0,0.8] q_eco=1.0; [0.8,0.9] q_in:3->2 (mean 2.5); [0.9,1.0] q_in=2.0
    mean_bypass_flow = 0.8 * 1.0 + 0.1 * 2.5 + 0.1 * 2.0
    expected_kink_bypass_gwh = (mean_bypass_flow * k_mw_per_m3s * 8760.0) / 1000.0
    assert fdc_kink.ecological_flow_spill_gwh == pytest.approx(
        expected_kink_bypass_gwh, rel=1e-12
    )
    # Strictly below Q_eco + Q_min -> zero net energy
    fdc_submin = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="fdc_quantiles_m3s",
            fdc_quantiles_m3s={"Q10": 2.9, "Q90": 0.5},
            source_locator="synthetic://submin-fdc",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    assert fdc_submin.net_aep_p50_gwh == 0.0

    # Sloped FDC with high-flow spill and dry tail
    sloped = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="fdc_quantiles_m3s",
            fdc_quantiles_m3s={"Q10": 15.0, "Q50": 6.0, "Q90": 2.0},
            p75_multiplier=0.90,
            p90_multiplier=0.80,
            source_locator="synthetic://sloped-fdc",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    assert sloped.net_aep_p50_gwh > 0.0
    assert sloped.ecological_flow_spill_gwh > 0.0
    assert sloped.net_aep_p75_gwh == pytest.approx(sloped.net_aep_p50_gwh * 0.90)
    assert sloped.net_aep_p90_gwh == pytest.approx(sloped.net_aep_p50_gwh * 0.80)


def test_pondage_mass_balance_conservation_and_beats_ror() -> None:
    """TEST-01 oracle: exact step mass balance <= 1e-6 m3 & pondage > RoR on seasonal flow."""
    # Alternating wet (8.0 m3/s) and dry (3.5 m3/s -> below Q_min=4.0 after Q_eco=1.0)
    seasonal = (8.0, 3.5, 8.0, 3.5, 8.0, 3.5, 8.0, 3.5, 8.0, 3.5, 8.0, 3.5)
    hyd = HydrologySeriesInput(
        series_mode="monthly_flow_m3s",
        monthly_inflow_m3s=seasonal,
        source_locator="synthetic://seasonal",
        hydrology_sha256=HYDRO_SHA,
        data_mode="synthetic_screening",
    )
    pond_plant = _pondage_plant(initial_pondage_storage_m3=12_000_000.0)
    ror_equiv = _ror_plant(min_turbine_flow_m3s=4.0)

    pond_res = compute_hydro_assessment(pond_plant, hyd)
    ror_res = compute_hydro_assessment(ror_equiv, hyd)

    assert pond_res.max_mass_balance_residual_m3 <= 1e-6
    assert pond_res.net_aep_p50_gwh > ror_res.net_aep_p50_gwh
    for r in pond_res.monthly_results:
        assert 0.0 <= r.end_storage_m3 <= pond_plant.pondage_active_storage_m3  # type: ignore[operator]
        assert r.mass_balance_residual_m3 <= 1e-6

    # Pondage rejects FDC (no chronology)
    with pytest.raises(HydroError, match="only admitted for run_of_river"):
        compute_hydro_assessment(
            pond_plant,
            HydrologySeriesInput(
                series_mode="fdc_quantiles_m3s",
                fdc_quantiles_m3s={"Q10": 8.0, "Q90": 3.0},
                source_locator="synthetic://fdc",
                hydrology_sha256=HYDRO_SHA,
                data_mode="synthetic_screening",
            ),
        )


def test_cashflow_adapter_modes_import_isolation_and_portfolio_wiring() -> None:
    # Prove pure-dict import isolation in fresh subprocess
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import hydro_resource.cashflow_adapter; "
                "assert 'hydro_resource.hydro_producer' not in sys.modules; "
                "assert 'hydro_resource.contracts' not in sys.modules"
            ),
        ],
        cwd=str(REPO_ROOT),
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0

    plant = _ror_plant()
    raw_exp = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(6.0,) * 12,
            source_locator="synthetic://adapter",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    ).model_dump(mode="json")
    cf_exp_p50 = build_hydro_cashflow_export(raw_exp, scenario="P50")
    cf_exp_p75 = build_hydro_cashflow_export(raw_exp, scenario="P75")
    cf_exp_p90 = build_hydro_cashflow_export(raw_exp, scenario="P90")
    assert cf_exp_p75["scenario"] == "P75"
    assert cf_exp_p90["scenario"] == "P90"

    # Hybrid Wind + Solar + BESS + Hydro scenario
    base_hybrid: dict[str, Any] = {
        "project": {"capacity_mw": 38.0, "capacity_factor": 0.30},
        "expected_results": {"sentinel": 42},
        "resource": {"aep_summary_path": "sentinel.json"},
        "capex": {"usd_total": 100_000_000.0},
        "opex": {"annual_usd": 2_000_000.0},
        "generation": {
            "technologies": {
                "wind": {
                    "type": "wind",
                    "capacity_mw": 20.0,
                    "capacity_factor": 0.35,
                    "aep_gwh": 61.32,
                    "capex_usd": 45_000_000.0,
                    "opex_usd": 900_000.0,
                },
                "solar": {
                    "type": "solar",
                    "capacity_mw": 10.0,
                    "capacity_factor": 0.20,
                    "aep_gwh": 17.52,
                    "capex_usd": 12_000_000.0,
                    "opex_usd": 200_000.0,
                },
                "bess": {
                    "type": "bess",
                    "power_mw": 10.0,
                    "energy_mwh": 20.0,
                    "capex_usd": 10_000_000.0,
                },
            }
        },
    }
    snapshot = copy.deepcopy(base_hybrid)
    patched = hydro_export_to_scenario_patch(
        base_hybrid, cf_exp_p50, adapter_mode="fill_if_absent"
    )
    assert base_hybrid == snapshot  # caller untouched
    assert patched["expected_results"] == {"sentinel": 42}
    assert patched["resource"]["aep_summary_path"] == "sentinel.json"
    hydro_blk = patched["generation"]["technologies"]["hydro"]
    assert hydro_blk["type"] == "hydro"
    assert hydro_blk["allow_unvalidated_flat_cf"] is True
    assert hydro_blk["capacity_mw"] == 8.0
    expected_blend = (
        20.0 * 0.35 + 10.0 * 0.20 + 8.0 * cf_exp_p50["capacity_factor_p50_decimal"]
    ) / 38.0
    assert patched["project"]["capacity_factor"] == pytest.approx(expected_blend)

    # Engine resolves hydro spec cleanly alongside wind & solar (bess excluded)
    specs = resolve_tech_generation_specs(
        patched,
        {
            "capacity_mw": 38.0,
            "capacity_factor": patched["project"]["capacity_factor"],
            "degradation": 0.005,
        },
    )
    assert specs is not None
    assert {s["technology"] for s in specs} == {"wind", "solar", "hydro"}

    # Portfolio generation aggregator & tech WBS reconciliation
    patched["generation"]["technologies"]["hydro"]["capex_usd"] = 18_000_000.0
    patched["generation"]["technologies"]["hydro"]["opex_usd"] = 400_000.0
    agg, breakdown = build_multi_tech_from_run(
        {"mean_operational_cfads_usd": 10_000_000.0}, patched
    )
    assert agg is not None and breakdown is not None
    assert {b.technology for b in breakdown} == {"wind", "solar", "hydro"}
    assert sum(p.annual_cfads_usd for p in agg.technologies.values()) == pytest.approx(
        10_000_000.0
    )
    assert sum(b.share_of_cfads_pct or 0.0 for b in breakdown) == pytest.approx(100.0)
    wbs = build_multi_tech_wbs(patched)
    assert wbs is not None
    assert set(wbs.technologies.keys()) == {
        "wind",
        "solar",
        "hydro",
        "bess",
    }
    assert wbs.capex_residual_usd == pytest.approx(15_000_000.0)

    # validate_only passes on matched patched scenario, fill_if_absent does no write
    revalidated = hydro_export_to_scenario_patch(
        patched, cf_exp_p50, adapter_mode="validate_only"
    )
    assert revalidated["project"]["capacity_factor"] == pytest.approx(expected_blend)
    noop = hydro_export_to_scenario_patch(
        patched, cf_exp_p50, adapter_mode="fill_if_absent"
    )
    assert noop["project"]["capacity_factor"] == pytest.approx(expected_blend)

    # overwrite replaces with P75
    overwritten = hydro_export_to_scenario_patch(
        patched, cf_exp_p75, adapter_mode="overwrite", scenario="P75"
    )
    assert overwritten["generation"]["technologies"]["hydro"][
        "aep_gwh"
    ] == pytest.approx(cf_exp_p75["net_aep_p75_gwh"])
    overwritten_p90 = hydro_export_to_scenario_patch(
        patched, cf_exp_p90, adapter_mode="overwrite", scenario="P90"
    )
    assert overwritten_p90["generation"]["technologies"]["hydro"][
        "aep_gwh"
    ] == pytest.approx(cf_exp_p90["net_aep_p90_gwh"])

    # Drift & capacity mismatch errors
    with pytest.raises(HydroAdapterDriftError, match="drift"):
        hydro_export_to_scenario_patch(
            patched, cf_exp_p75, adapter_mode="validate_only", scenario="P75"
        )
    with pytest.raises(HydroAdapterDriftError, match="drift"):
        hydro_export_to_scenario_patch(
            patched, cf_exp_p75, adapter_mode="fill_if_absent", scenario="P75"
        )
    wrong_cap = copy.deepcopy(patched)
    wrong_cap["generation"]["technologies"]["hydro"]["capacity_mw"] = 12.0
    with pytest.raises(HydroAdapterDriftError, match="capacity_mw"):
        hydro_export_to_scenario_patch(wrong_cap, cf_exp_p50, adapter_mode="overwrite")
    with pytest.raises(HydroAdapterDriftError, match="missing"):
        hydro_export_to_scenario_patch({}, cf_exp_p50, adapter_mode="validate_only")
    with pytest.raises(HydroAdapterDriftError, match="missing"):
        hydro_export_to_scenario_patch(
            {"generation": {}}, cf_exp_p50, adapter_mode="validate_only"
        )
    with pytest.raises(HydroAdapterDriftError, match="missing"):
        hydro_export_to_scenario_patch(
            {"generation": {"technologies": {}}},
            cf_exp_p50,
            adapter_mode="validate_only",
        )
    missing_cf = copy.deepcopy(patched)
    missing_cf["generation"]["technologies"]["hydro"].pop("capacity_factor")
    with pytest.raises(HydroAdapterDriftError, match="missing"):
        hydro_export_to_scenario_patch(
            missing_cf, cf_exp_p50, adapter_mode="validate_only"
        )

    # Adapter input validation errors
    with pytest.raises(ValueError, match="scenario level"):
        build_hydro_cashflow_export(raw_exp, scenario="P99")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="mapping"):
        build_hydro_cashflow_export("bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid hydro assessment export"):
        build_hydro_cashflow_export({"rated_capacity_mw": -1})
    with pytest.raises(ValueError, match="disagrees with requested"):
        hydro_export_to_scenario_patch(
            patched, cf_exp_p75, adapter_mode="overwrite", scenario="P50"
        )
    bogus_mode: Any = "bogus"
    with pytest.raises(ValueError, match="adapter_mode"):
        hydro_export_to_scenario_patch(patched, cf_exp_p50, adapter_mode=bogus_mode)
    with pytest.raises(ValueError, match="tolerance_pct"):
        hydro_export_to_scenario_patch(patched, cf_exp_p50, tolerance_pct=-1.0)
    with pytest.raises(ValueError, match="tech_key"):
        hydro_export_to_scenario_patch(patched, cf_exp_p50, tech_key=" ")
    with pytest.raises(ValueError, match="export_sha256"):
        HydroCashflowExport.model_validate({**cf_exp_p50, "export_sha256": "bad"})
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate({**cf_exp_p50, "bankable": True})
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate({**cf_exp_p50, "net_aep_p90_gwh": 999.0})
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate(
            {**cf_exp_p50, "capacity_factor_p50_decimal": 1.5}
        )
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate({**cf_exp_p50, "rated_capacity_mw": 0.0})
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate({**cf_exp_p50, "rated_capacity_mw": True})


def test_pipeline_default_off_and_opt_in_helper(tmp_path: Path) -> None:
    import run_full_pipeline_v14 as rfp

    cfg = yaml.safe_load(
        (REPO_ROOT / "conf" / "run_full_pipeline_v14.yaml").read_text(encoding="utf-8")
    )
    assert cfg["hydro_assessment_json"] is None
    assert cfg["hydro_adapter_mode"] == "fill_if_absent"
    assert cfg["hydro_export_scenario"] == "P50"
    assert cfg["hydro_tech_key"] == "hydro"

    # Opt-in wrapper & patch helper smoke
    raw_exp = compute_hydro_assessment(
        _ror_plant(),
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(6.0,) * 12,
            source_locator="synthetic://pipe",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    ).model_dump(mode="json")
    cf_exp = build_hydro_cashflow_export(raw_exp, scenario="P50")
    exp_file = tmp_path / "hydro_export.json"
    exp_file.write_text(json.dumps({"cashflow_export": cf_exp}), encoding="utf-8")
    assert rfp._load_hydro_export(exp_file) == cf_exp

    scen_file = tmp_path / "scen.yaml"
    scen_file.write_text(
        yaml.safe_dump({"project": {"capacity_mw": 8.0, "capacity_factor": 0.5}}),
        encoding="utf-8",
    )
    patched_path = rfp._apply_hydro_to_scenario(
        scen_file, exp_file, "overwrite", 0.5, "P50", "hydro"
    )
    try:
        patched_doc = yaml.safe_load(patched_path.read_text(encoding="utf-8"))
        assert patched_doc["generation"]["technologies"]["hydro"]["type"] == "hydro"
        assert patched_doc["project"]["capacity_factor"] == pytest.approx(
            cf_exp["capacity_factor_p50_decimal"]
        )
    finally:
        patched_path.unlink(missing_ok=True)


def test_hydra_cli_and_tamper_hostile_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plant_file = tmp_path / "plant.json"
    hyd_file = tmp_path / "hydrology.json"
    out_exp = tmp_path / "export.json"
    out_cf = tmp_path / "cashflow.json"
    plant_file.write_text(
        json.dumps(_ror_plant().model_dump(mode="json")), encoding="utf-8"
    )
    hyd_file.write_text(
        json.dumps(
            {
                "series_mode": "monthly_flow_m3s",
                "monthly_inflow_m3s": [6.0] * 12,
                "source_locator": "synthetic://cli",
                "hydrology_sha256": HYDRO_SHA,
                "data_mode": "synthetic_screening",
            }
        ),
        encoding="utf-8",
    )

    code, payload = run_hydro_cli(
        OmegaConf.create(
            {
                "plant_json": str(plant_file),
                "hydrology_json": str(hyd_file),
                "output_export_json": str(out_exp),
                "output_cashflow_json": str(out_cf),
                "scenario": "P75",
            }
        )
    )
    assert code == 0
    assert verify_hydro_assessment_export(json.loads(out_exp.read_text("utf-8")))
    assert json.loads(out_cf.read_text("utf-8")) == payload["cashflow_export"]
    assert payload["cashflow_export"]["scenario"] == "P75"

    # Wrapped Hydra main success + error JSON exit 1
    hydra_main.__wrapped__(
        OmegaConf.create(
            {
                "plant_json": str(plant_file),
                "hydrology_json": str(hyd_file),
                "output_export_json": None,
                "output_cashflow_json": None,
                "scenario": "P50",
            }
        )
    )
    assert (
        json.loads(capsys.readouterr().out)["export"]["schema_id"]
        == HYDRO_EXPORT_SCHEMA_ID
    )

    with pytest.raises(SystemExit) as exc_info:
        hydra_main.__wrapped__(
            OmegaConf.create(
                {
                    "plant_json": None,
                    "hydrology_json": None,
                    "output_export_json": None,
                    "output_cashflow_json": None,
                    "scenario": "P50",
                }
            )
        )
    assert exc_info.value.code == 1
    assert json.loads(capsys.readouterr().out)["status"] == "ERROR"

    with pytest.raises(HydroError, match="unknown CLI config keys"):
        run_hydro_cli(OmegaConf.create({"rogue": 1}))
    with pytest.raises(HydroError, match="P50/P75/P90"):
        run_hydro_cli(
            OmegaConf.create(
                {
                    "plant_json": str(plant_file),
                    "hydrology_json": str(hyd_file),
                    "scenario": "P99",
                }
            )
        )
    with pytest.raises(HydroError, match="non-empty string"):
        run_hydro_cli(OmegaConf.create({"plant_json": ""}))

    # Tampered re-signed exports refused
    base_exp = json.loads(out_exp.read_text(encoding="utf-8"))
    tampers: list[tuple[Any, str]] = [
        (lambda d: d.update(hold_union=["F-5"]), "hold_union"),
        (lambda d: d.update(non_reliance_notice="bad"), "non_reliance_notice"),
        (lambda d: d.update(annual_hours=8000), "annual_hours"),
        (lambda d: d.update(capacity_factor_p50_decimal=0.9), "disagrees with AEP"),
        (
            lambda d: d.update(
                capacity_factor_p75_decimal=d["net_aep_p75_gwh"]
                * 1000.0
                / (8.0 * 8784.0),
                capacity_factor_p75_pct=d["net_aep_p75_gwh"]
                * 1000.0
                / (8.0 * 8784.0)
                * 100.0,
            ),
            "disagrees with AEP",
        ),
        (lambda d: d.update(capacity_factor_p50_pct=99.0), "disagrees with decimal"),
        (
            lambda d: d["monthly_results"][0].update(net_energy_gwh=99.0),
            "monthly net_energy_gwh sum",
        ),
        (
            lambda d: d["monthly_results"][0].update(eco_spill_energy_gwh=99.0),
            "eco_spill_energy_gwh sum",
        ),
        (
            lambda d: d.update(max_mass_balance_residual_m3=1e-7),
            "disagrees with monthly_results max",
        ),
        (
            lambda d: d["monthly_results"][0].update(end_storage_m3=10.0),
            "end_storage_m3 == 0.0",
        ),
        (
            lambda d: d["monthly_results"][0].update(mean_spill_flow_m3s=9.0),
            "flow conservation violated",
        ),
    ]
    for mut, match in tampers:
        d = json.loads(json.dumps(base_exp))
        mut(d)
        with pytest.raises(HydroError, match=match):
            verify_hydro_assessment_export(_resign_export(d))

    bad_sha = dict(base_exp, export_sha256="b" * 64)
    with pytest.raises(HydroError, match="export_sha256 mismatch"):
        verify_hydro_assessment_export(bad_sha)
    with pytest.raises(HydroError, match="expected HydroAssessmentExport"):
        verify_hydro_assessment_export(123)  # type: ignore[arg-type]

    # Contract & IO hostile refusals
    with pytest.raises(ValidationError):
        _ror_plant(pondage_active_storage_m3=100.0)
    with pytest.raises(ValidationError):
        _ror_plant(initial_pondage_storage_m3=1.0)
    with pytest.raises(ValidationError):
        _ror_plant(scheme_type="pondage", pondage_active_storage_m3=None)
    with pytest.raises(ValidationError):
        _ror_plant(
            scheme_type="pondage",
            pondage_active_storage_m3=100.0,
            initial_pondage_storage_m3=200.0,
        )
    with pytest.raises(ValidationError):
        _ror_plant(gross_head_m=True)
    with pytest.raises(ValidationError):
        _ror_plant(penstock_head_loss_pct=100.0)
    with pytest.raises(ValidationError):
        _ror_plant(min_turbine_flow_m3s=99.0)
    with pytest.raises(ValidationError):
        _ror_plant(turbine_efficiency_pct=0.0)
    with pytest.raises(ValidationError):
        HydrologySeriesInput(
            series_mode="fdc_quantiles_m3s",
            fdc_quantiles_m3s={"Q10": 1.0, "Q50": 5.0},  # non-monotonic!
            source_locator="s",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        )
    with pytest.raises(ValidationError):
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(1.0,) * 11,
            source_locator="s",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        )
    with pytest.raises(ValidationError):
        HydrologySeriesInput(
            series_mode="daily_flow_m3s",
            daily_inflow_m3s=(1.0,) * 10,
            source_locator="s",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        )
    with pytest.raises(ValidationError):
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(1.0,) * 12,
            daily_inflow_m3s=(1.0,) * 365,
            source_locator="s",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        )
    with pytest.raises(ValidationError):
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(1.0,) * 12,
            p75_multiplier=0.80,
            p90_multiplier=0.90,
            source_locator="s",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        )
    with pytest.raises(ValidationError):
        HydroMonthlyResult(
            month=13,
            mean_inflow_m3s=0.0,
            mean_turbined_flow_m3s=0.0,
            mean_eco_flow_m3s=0.0,
            mean_spill_flow_m3s=0.0,
            net_energy_gwh=0.0,
            eco_spill_energy_gwh=0.0,
            end_storage_m3=0.0,
            mass_balance_residual_m3=0.0,
        )
    with pytest.raises(ValidationError):
        HydroAssessmentExport.model_validate({**base_exp, "bankable": True})
    with pytest.raises(ValidationError):
        HydroAssessmentExport.model_validate({**base_exp, "release_authorized": True})
    with pytest.raises(ValidationError):
        HydroAssessmentExport.model_validate(
            {**base_exp, "max_mass_balance_residual_m3": 1.0}
        )

    # Duplicate YAML, FIFO, symlink, oversized IO, strict JSON
    dup = tmp_path / "dup.yaml"
    dup.write_text("a: 1\na: 2\n", encoding="utf-8")
    load_hydro_physical_defaults.cache_clear()
    with pytest.raises(HydroError, match="duplicate YAML key"):
        load_hydro_physical_defaults(dup)
    load_hydro_physical_defaults.cache_clear()
    assert (
        load_hydro_physical_defaults(DEFAULT_HYDRO_DEFAULTS_PATH).hours_per_year == 8760
    )

    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(HydroError, match="regular file"):
        read_regular_file_bytes(fifo, label="fifo")
    big = tmp_path / "big"
    big.write_bytes(b"x" * 20)
    with pytest.raises(HydroError, match="exceeds size limit"):
        read_regular_file_bytes(big, max_bytes=10, label="big")
    sym = tmp_path / "sym"
    sym.symlink_to(big)
    with pytest.raises(HydroError, match="symlink output path"):
        write_regular_file_bytes(sym, b"{}")
    for raw, match in [
        (b"\xff", "UTF-8"),
        (b"{bad", "malformed"),
        (b"[]", "JSON object"),
        (b'{"a":1,"a":2}', "duplicate JSON key"),
        (b'{"a":NaN}', "non-finite"),
    ]:
        with pytest.raises(HydroError, match=match):
            parse_strict_json_object(raw)
    assert hashlib.sha256(canonical_json_bytes({"b": 1, "a": 2})).hexdigest() == (
        hashlib.sha256(b'{"a":2,"b":1}').hexdigest()
    )


def test_comprehensive_branch_guards_2634(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise remaining validation, drift, IO, and CLI error branches."""
    import hydro_resource.cashflow_adapter as adapter_mod
    from hydro_resource.contracts import (
        HydroPhysicalDefaults,
        _check_hex64,
        write_regular_file_bytes,
    )
    from hydro_resource.hydro_producer import (
        _dispatch_pondage_step,
        _integrate_fdc_energy_gwh,
        _run_chronological,
    )
    from scripts.run_hydro_assessment_hydra import run_hydro_cli

    any_val: Any
    # 1. cashflow_adapter defaults YAML validation & drift error branches
    bad_defaults = tmp_path / "bad_defaults.yaml"
    bad_defaults.write_text("- not-a-mapping\n", encoding="utf-8")
    adapter_mod._load_adapter_defaults.cache_clear()
    monkeypatch.setattr(adapter_mod, "_DEFAULTS_PATH", bad_defaults)
    with pytest.raises(ValueError, match="invalid hydro defaults YAML"):
        adapter_mod._load_adapter_defaults()
    adapter_mod._load_adapter_defaults.cache_clear()
    monkeypatch.undo()
    adapter_mod._load_adapter_defaults()

    plant = _ror_plant()
    valid_exp = compute_hydro_assessment(
        plant,
        HydrologySeriesInput(
            series_mode="monthly_flow_m3s",
            monthly_inflow_m3s=(6.0,) * 12,
            source_locator="synthetic://branch",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    ).model_dump(mode="json")
    cf_exp = build_hydro_cashflow_export(valid_exp, scenario="P50")

    # HydroCashflowExport validator rejections
    for patch_dict in (
        {"rated_capacity_mw": True},
        {"rated_capacity_mw": 0.0},
        {"export_sha256": "BAD"},
        {"net_aep_p90_gwh": 999.0},
        {"capacity_factor_p50_decimal": 1.5},
        {"bankable": True},
    ):
        with pytest.raises(ValidationError):
            HydroCashflowExport.model_validate({**cf_exp, **patch_dict})

    # build_hydro_cashflow_export & hydro_export_to_scenario_patch argument checks
    any_val = "P99"
    with pytest.raises(ValueError, match="unsupported scenario"):
        build_hydro_cashflow_export(valid_exp, scenario=any_val)
    with pytest.raises(ValueError, match="unsupported scenario"):
        hydro_export_to_scenario_patch({}, cf_exp, scenario=any_val)
    any_val = []
    with pytest.raises(ValueError, match="scenario_config must be a mapping"):
        hydro_export_to_scenario_patch(any_val, cf_exp)
    with pytest.raises(ValueError, match="hydro_export must be a mapping"):
        hydro_export_to_scenario_patch({}, any_val)
    with pytest.raises(ValueError, match="invalid hydro_export payload"):
        hydro_export_to_scenario_patch({}, {"rated_capacity_mw": -1})
    with pytest.raises(ValueError, match="must be a mapping"):
        hydro_export_to_scenario_patch({"generation": "bad"}, cf_exp)
    with pytest.raises(ValueError, match="must be a mapping"):
        hydro_export_to_scenario_patch({"generation": {"technologies": "bad"}}, cf_exp)
    with pytest.raises(ValueError, match="must be a mapping"):
        hydro_export_to_scenario_patch(
            {"generation": {"technologies": {"hydro": "bad"}}}, cf_exp
        )

    # validate_only missing generation/technologies/hydro
    missing_cfg: dict[str, Any]
    for missing_cfg in (
        {},
        {"generation": {}},
        {"generation": {"technologies": {}}},
    ):
        with pytest.raises(HydroAdapterDriftError, match="missing"):
            hydro_export_to_scenario_patch(
                missing_cfg, cf_exp, adapter_mode="validate_only"
            )

    # Zero-zero drift helper and non-finite/drift errors in fill_if_absent & validate_only
    assert adapter_mod._symmetric_drift_pct(0.0, 0.0, 100.0) == 0.0
    adapter_mod._reblend_project_capacity_factor({})
    adapter_mod._reblend_project_capacity_factor(
        {"generation": {"technologies": {"hydro": {"type": "hydro"}}}}
    )
    with pytest.raises(ValueError, match="must be finite"):
        adapter_mod._reblend_project_capacity_factor(
            {
                "generation": {
                    "technologies": {
                        "hydro": {
                            "type": "hydro",
                            "capacity_mw": True,
                            "capacity_factor": 0.5,
                        }
                    }
                }
            }
        )
    # project is non-dict and total_cap > 0, no crash
    patched_nondict = hydro_export_to_scenario_patch(
        {"project": "non-dict"}, cf_exp, adapter_mode="overwrite"
    )
    assert patched_nondict["project"] == "non-dict"

    # Non-finite capacity_mw / aep_gwh in fill_if_absent & validate_only
    with pytest.raises(ValueError, match="capacity_mw must be finite"):
        hydro_export_to_scenario_patch(
            {"generation": {"technologies": {"hydro": {"capacity_mw": float("nan")}}}},
            cf_exp,
            adapter_mode="fill_if_absent",
        )
    with pytest.raises(ValueError, match="must be finite"):
        hydro_export_to_scenario_patch(
            {
                "generation": {
                    "technologies": {
                        "hydro": {
                            "capacity_mw": cf_exp["rated_capacity_mw"],
                            "capacity_factor": True,
                            "aep_gwh": cf_exp["net_aep_p50_gwh"],
                        }
                    }
                }
            },
            cf_exp,
            adapter_mode="fill_if_absent",
        )
    with pytest.raises(ValueError, match="must be finite"):
        hydro_export_to_scenario_patch(
            {
                "generation": {
                    "technologies": {
                        "hydro": {
                            "capacity_mw": cf_exp["rated_capacity_mw"],
                            "capacity_factor": True,
                            "aep_gwh": cf_exp["net_aep_p50_gwh"],
                        }
                    }
                }
            },
            cf_exp,
            adapter_mode="validate_only",
        )
    with pytest.raises(HydroAdapterDriftError, match="capacity_mw"):
        hydro_export_to_scenario_patch(
            {"generation": {"technologies": {"hydro": {"capacity_mw": 99.0}}}},
            cf_exp,
            adapter_mode="overwrite",
        )
    # Non-zero capacity blend with no existing tech dict
    empty_fill = hydro_export_to_scenario_patch(
        {}, cf_exp, adapter_mode="fill_if_absent"
    )
    assert empty_fill["project"]["capacity_factor"] == pytest.approx(
        cf_exp["capacity_factor_p50_decimal"]
    )
    # Missing project key in validate_only when fields match
    matched_only = {
        "generation": {
            "technologies": {
                "hydro": {
                    "capacity_mw": cf_exp["rated_capacity_mw"],
                    "capacity_factor": cf_exp["capacity_factor_p50_decimal"],
                    "aep_gwh": cf_exp["net_aep_p50_gwh"],
                }
            }
        }
    }
    assert (
        hydro_export_to_scenario_patch(
            matched_only, cf_exp, adapter_mode="validate_only"
        )["generation"]["technologies"]["hydro"]["capacity_mw"]
        == cf_exp["rated_capacity_mw"]
    )

    # 2. contracts.py validation, YAML, IO and model_validator branches
    unhash = tmp_path / "unhash.yaml"
    unhash.write_text("{[1, 2]: 3}\n", encoding="utf-8")
    load_hydro_physical_defaults.cache_clear()
    with pytest.raises(HydroError, match="unhashable YAML key"):
        load_hydro_physical_defaults(unhash)
    bad_utf8 = tmp_path / "bad_utf8.yaml"
    bad_utf8.write_bytes(b"\xff\xfe")
    load_hydro_physical_defaults.cache_clear()
    with pytest.raises(HydroError, match="not valid UTF-8"):
        load_hydro_physical_defaults(bad_utf8)
    load_hydro_physical_defaults.cache_clear()
    defaults = load_hydro_physical_defaults(DEFAULT_HYDRO_DEFAULTS_PATH)

    with pytest.raises(ValueError, match="64-character lowercase hex"):
        _check_hex64("NOTHEX", "digest")

    # Atomic write cleanup on os.replace failure
    target = tmp_path / "fail_write.json"
    with monkeypatch.context() as mp:

        def _boom(_src: Any, _dst: Any) -> None:
            raise OSError("disk full")

        mp.setattr(os, "replace", _boom)
        with pytest.raises(OSError, match="disk full"):
            write_regular_file_bytes(target, b"{}")
    assert not target.exists()

    # HydroPhysicalDefaults bounds
    base_defs = defaults.model_dump()
    for patch_defs in (
        {"gravity_m_s2": 0.0},
        {"default_tolerance_pct": -0.1},
        {"days_per_month": (31,) * 11},
        {"hours_per_year": 9999},
        {"p90_default_multiplier": 0.99, "p75_default_multiplier": 0.90},
    ):
        with pytest.raises(ValidationError):
            HydroPhysicalDefaults.model_validate({**base_defs, **patch_defs})

    # Load defaults file with invalid schema values via YAML
    bad_schema_defs = tmp_path / "bad_schema_defs.yaml"
    bad_schema_defs.write_text(
        yaml.safe_dump({**base_defs, "gravity_m_s2": -9.8}), encoding="utf-8"
    )
    load_hydro_physical_defaults.cache_clear()
    with pytest.raises(HydroError, match="invalid hydro physical defaults"):
        load_hydro_physical_defaults(bad_schema_defs)
    load_hydro_physical_defaults.cache_clear()
    load_hydro_physical_defaults(DEFAULT_HYDRO_DEFAULTS_PATH)

    # HydroPlantSpec bounds
    base_plant = plant.model_dump()
    for patch_p in (
        {"gross_head_m": 0.0},
        {"penstock_head_loss_pct": 100.0},
        {"design_flow_m3s": 0.0},
        {"min_turbine_flow_m3s": 99.0},
        {"ecological_residual_flow_m3s": -1.0},
        {"rated_capacity_mw": -1.0},
        {"transformer_availability_pct": 0.0},
        {"pondage_active_storage_m3": 10.0},
        {"initial_pondage_storage_m3": 1.0},
        {
            "scheme_type": "pondage",
            "pondage_active_storage_m3": 100.0,
            "initial_pondage_storage_m3": 200.0,
        },
    ):
        with pytest.raises(ValidationError):
            HydroPlantSpec.model_validate({**base_plant, **patch_p})

    # HydrologySeriesInput bounds
    base_h = {
        "series_mode": "monthly_flow_m3s",
        "monthly_inflow_m3s": (5.0,) * 12,
        "source_locator": "s",
        "hydrology_sha256": HYDRO_SHA,
        "data_mode": "synthetic_screening",
    }
    for patch_h in (
        {"monthly_inflow_m3s": "not-a-seq"},
        {"monthly_inflow_m3s": (-1.0,) * 12},
        {"source_locator": "   "},
        {"p75_multiplier": 1.5},
        {
            "daily_inflow_m3s": (-1.0,) * 365,
            "monthly_inflow_m3s": None,
            "series_mode": "daily_flow_m3s",
        },
        {
            "fdc_quantiles_m3s": "not-a-map",
            "monthly_inflow_m3s": None,
            "series_mode": "fdc_quantiles_m3s",
        },
        {
            "fdc_quantiles_m3s": {"BAD": 1.0, "Q50": 1.0},
            "monthly_inflow_m3s": None,
            "series_mode": "fdc_quantiles_m3s",
        },
        {
            "fdc_quantiles_m3s": {"Q10": -1.0, "Q50": 0.0},
            "monthly_inflow_m3s": None,
            "series_mode": "fdc_quantiles_m3s",
        },
        {
            "fdc_quantiles_m3s": {"Q10": 1.0},
            "monthly_inflow_m3s": None,
            "series_mode": "fdc_quantiles_m3s",
        },
    ):
        with pytest.raises(ValidationError):
            HydrologySeriesInput.model_validate({**base_h, **patch_h})

    # HydroMonthlyResult negative field
    with pytest.raises(ValidationError):
        HydroMonthlyResult(
            month=1,
            mean_inflow_m3s=-1.0,
            mean_turbined_flow_m3s=0.0,
            mean_eco_flow_m3s=0.0,
            mean_spill_flow_m3s=0.0,
            net_energy_gwh=0.0,
            eco_spill_energy_gwh=0.0,
            end_storage_m3=0.0,
            mass_balance_residual_m3=0.0,
        )

    # HydroAssessmentExport bounds
    for patch_e in (
        {"rated_capacity_mw": -1.0},
        {"rated_capacity_mw": 0.0},
        {"net_head_m": 0.0},
        {"net_aep_p90_gwh": 999.0},
        {"capacity_factor_p50_decimal": 1.2},
        {"capacity_factor_p50_pct": 120.0},
        {"penstock_loss_pct": 100.0},
        {"transformer_availability_pct": 0.0},
        {"monthly_results": valid_exp["monthly_results"][:3]},
    ):
        with pytest.raises(ValidationError):
            HydroAssessmentExport.model_validate({**valid_exp, **patch_e})

    # 3. hydro_producer.py defensive guards
    with pytest.raises(HydroError, match="pondage_active_storage_m3"):
        _dispatch_pondage_step(1.0, 0.0, 3600.0, plant=plant)
    bad_fdc_h = HydrologySeriesInput.model_construct(
        series_mode="fdc_quantiles_m3s",
        monthly_inflow_m3s=None,
        daily_inflow_m3s=None,
        fdc_quantiles_m3s=None,
        p75_multiplier=None,
        p90_multiplier=None,
        source_locator="s",
        hydrology_sha256=HYDRO_SHA,
        data_mode="synthetic_screening",
    )
    with pytest.raises(HydroError, match="fdc_quantiles_m3s missing"):
        _integrate_fdc_energy_gwh(
            plant,
            bad_fdc_h,
            eta_total=0.8,
            net_head_m=95.0,
            avail_frac=0.98,
            defaults=defaults,
        )
    bad_m_h = HydrologySeriesInput.model_construct(
        series_mode="monthly_flow_m3s",
        monthly_inflow_m3s=None,
        daily_inflow_m3s=None,
        fdc_quantiles_m3s=None,
        p75_multiplier=None,
        p90_multiplier=None,
        source_locator="s",
        hydrology_sha256=HYDRO_SHA,
        data_mode="synthetic_screening",
    )
    with pytest.raises(HydroError, match="monthly_inflow_m3s missing"):
        _run_chronological(
            plant,
            bad_m_h,
            eta_total=0.8,
            net_head_m=95.0,
            avail_frac=0.98,
            defaults=defaults,
        )
    bad_d_h = HydrologySeriesInput.model_construct(
        series_mode="daily_flow_m3s",
        monthly_inflow_m3s=None,
        daily_inflow_m3s=None,
        fdc_quantiles_m3s=None,
        p75_multiplier=None,
        p90_multiplier=None,
        source_locator="s",
        hydrology_sha256=HYDRO_SHA,
        data_mode="synthetic_screening",
    )
    with pytest.raises(HydroError, match="daily_inflow_m3s missing"):
        _run_chronological(
            plant,
            bad_d_h,
            eta_total=0.8,
            net_head_m=95.0,
            avail_frac=0.98,
            defaults=defaults,
        )
    valid_h = HydrologySeriesInput(
        series_mode="monthly_flow_m3s",
        monthly_inflow_m3s=(5.0,) * 12,
        source_locator="s",
        hydrology_sha256=HYDRO_SHA,
        data_mode="synthetic_screening",
    )
    any_val = "not-a-plant"
    with pytest.raises(HydroError, match="HydroPlantSpec"):
        compute_hydro_assessment(any_val, valid_h)
    with pytest.raises(HydroError, match="HydrologySeriesInput"):
        compute_hydro_assessment(plant, any_val)
    with pytest.raises(HydroError, match="invalid hydro assessment export"):
        verify_hydro_assessment_export({"rated_capacity_mw": -1})
    with pytest.raises(HydroError, match="expected HydroAssessmentExport"):
        verify_hydro_assessment_export(any_val)
    bad_auth = HydroAssessmentExport.model_construct(
        **{**valid_exp, "hold_union": HOLD_UNION, "release_authorized": True}
    )
    with pytest.raises(HydroError, match="release_authorized must be False"):
        verify_hydro_assessment_export(bad_auth)
    bad_bank = HydroAssessmentExport.model_construct(
        **{**valid_exp, "hold_union": HOLD_UNION, "bankable": True}
    )
    with pytest.raises(HydroError, match="bankable disagrees"):
        verify_hydro_assessment_export(bad_bank)

    # 4. Hydra CLI invalid input ValidationError & allow_authenticated_gauge checks
    bad_plant_json = tmp_path / "bad_plant.json"
    bad_plant_json.write_text('{"gross_head_m": -5}', encoding="utf-8")
    good_h_json = tmp_path / "good_h.json"
    good_h_json.write_text(json.dumps(base_h), encoding="utf-8")
    with pytest.raises(HydroError, match="invalid hydro CLI input"):
        run_hydro_cli(
            OmegaConf.create(
                {
                    "plant_json": str(bad_plant_json),
                    "hydrology_json": str(good_h_json),
                    "scenario": "P50",
                }
            )
        )
    with pytest.raises(HydroError, match="allow_authenticated_gauge must be a bool"):
        run_hydro_cli(
            OmegaConf.create(
                {
                    "plant_json": str(bad_plant_json),
                    "hydrology_json": str(good_h_json),
                    "allow_authenticated_gauge": "yes",
                }
            )
        )
    good_plant_json = tmp_path / "good_plant.json"
    good_plant_json.write_text(
        json.dumps(plant.model_dump(mode="json")), encoding="utf-8"
    )
    auth_gauge_csv = tmp_path / "g.csv"
    auth_gauge_bytes = b"month,flow_m3s\n1,5.0\n"
    auth_gauge_csv.write_bytes(auth_gauge_bytes)
    auth_gauge_sha = hashlib.sha256(auth_gauge_bytes).hexdigest()
    auth_h_json = tmp_path / "auth_h.json"
    auth_h_json.write_text(
        json.dumps(
            {
                **base_h,
                "data_mode": "authenticated_gauge",
                "source_locator": auth_gauge_csv.as_uri(),
                "hydrology_sha256": auth_gauge_sha,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(HydroError, match="allow_authenticated_gauge=True"):
        run_hydro_cli(
            OmegaConf.create(
                {"plant_json": str(good_plant_json), "hydrology_json": str(auth_h_json)}
            )
        )
    cli_code, cli_payload = run_hydro_cli(
        OmegaConf.create(
            {
                "plant_json": str(good_plant_json),
                "hydrology_json": str(auth_h_json),
                "allow_authenticated_gauge": True,
            }
        )
    )
    assert cli_code == 0
    assert cli_payload["export"]["bankable"] is False

    # 5. Cycle 2 hardening: pondage conservation, CF/AEP/extra, defaults loader, pipeline IO
    import run_full_pipeline_v14 as rfp

    # Pondage empty chronology & telescoping conservation tamper + leap-year pondage
    pond_plant = _pondage_plant(initial_pondage_storage_m3=12_000_000.0)
    pond_leap = compute_hydro_assessment(
        pond_plant,
        HydrologySeriesInput(
            series_mode="daily_flow_m3s",
            daily_inflow_m3s=(6.0,) * 366,
            source_locator="synthetic://pond-leap",
            hydrology_sha256=HYDRO_SHA,
            data_mode="synthetic_screening",
        ),
    )
    assert pond_leap.annual_hours == 8784
    assert (
        verify_hydro_assessment_export(pond_leap.model_dump(mode="json")) == pond_leap
    )
    with pytest.raises(ValidationError):
        HydroAssessmentExport.model_validate(
            {**pond_leap.model_dump(mode="json"), "monthly_results": []}
        )
    bad_pond = json.loads(json.dumps(pond_leap.model_dump(mode="json")))
    bad_pond["monthly_results"][2]["end_storage_m3"] = (
        bad_pond["monthly_results"][2]["end_storage_m3"] + 50_000.0
    )
    with pytest.raises(HydroError, match="telescoping volume conservation"):
        verify_hydro_assessment_export(_resign_export(bad_pond))
    with pytest.raises(HydroError, match="allow_authenticated_gauge must be a bool"):
        compute_hydro_assessment(plant, valid_h, allow_authenticated_gauge="yes")  # type: ignore[arg-type]
    with pytest.raises(HydroError, match="allow_authenticated_gauge must be a bool"):
        verify_hydro_assessment_export(valid_exp, allow_authenticated_gauge="yes")  # type: ignore[arg-type]

    # HydroCashflowExport extra="forbid", annual_hours, CF/AEP mismatch, governance tamper
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate({**cf_exp, "unexpected": 1})
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate({**cf_exp, "annual_hours": 8000})
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate(
            {**cf_exp, "capacity_factor_p75_decimal": 0.1}
        )
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate({**cf_exp, "hold_union": ("F-5",)})
    with pytest.raises(ValidationError):
        HydroCashflowExport.model_validate(
            {**cf_exp, "non_reliance_notice": "tampered"}
        )
    for bad_gov in (
        {"hold_union": ["F-5"]},
        {"non_reliance_notice": "tampered"},
        {"release_authorized": True},
    ):
        with pytest.raises(ValueError, match="invalid hydro assessment export"):
            build_hydro_cashflow_export({**valid_exp, **bad_gov})

    # Adapter strict tolerance_pct, wrong existing tech type, reblend bounds, YAML loader
    with pytest.raises(ValueError, match="tolerance_pct"):
        hydro_export_to_scenario_patch({}, cf_exp, tolerance_pct="1.5")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="must be 'hydro'"):
        hydro_export_to_scenario_patch(
            {"generation": {"technologies": {"hydro": {"type": "solar"}}}}, cf_exp
        )
    with pytest.raises(ValueError, match="non-negative"):
        adapter_mod._reblend_project_capacity_factor(
            {
                "generation": {
                    "technologies": {
                        "wind": {
                            "type": "wind",
                            "capacity_mw": -1.0,
                            "capacity_factor": 0.3,
                        }
                    }
                }
            }
        )
    with pytest.raises(ValueError, match="lie in \\[0, 1\\]"):
        adapter_mod._reblend_project_capacity_factor(
            {
                "generation": {
                    "technologies": {
                        "wind": {
                            "type": "wind",
                            "capacity_mw": 5.0,
                            "capacity_factor": 1.2,
                        }
                    }
                }
            }
        )
    for bad_name, bad_text, match in (
        ("dup_ad.yaml", "pct_scale: 100\npct_scale: 100\n", "duplicate YAML key"),
        ("unhash_ad.yaml", "{[1, 2]: 3}\n", "unhashable YAML key"),
        ("syntax_ad.yaml", "pct_scale: [1, 2\n", "malformed hydro defaults"),
        (
            "negtol_ad.yaml",
            "default_tolerance_pct: -1\ncapacity_identity_tol: 1e-6\npct_scale: 100\nmwh_per_gwh: 1000\nhours_per_year: 8760\nhours_per_day: 24\n",
            "default_tolerance_pct",
        ),
        (
            "zero_ad.yaml",
            "default_tolerance_pct: 0.5\ncapacity_identity_tol: 0\npct_scale: 100\nmwh_per_gwh: 1000\nhours_per_year: 8760\nhours_per_day: 24\n",
            "capacity_identity_tol",
        ),
    ):
        p = tmp_path / bad_name
        p.write_text(bad_text, encoding="utf-8")
        adapter_mod._load_adapter_defaults.cache_clear()
        with monkeypatch.context() as mp:
            mp.setattr(adapter_mod, "_DEFAULTS_PATH", p)
            with pytest.raises(ValueError, match=match):
                adapter_mod._load_adapter_defaults()
    adapter_mod._load_adapter_defaults.cache_clear()
    adapter_mod._load_adapter_defaults()

    # Pipeline _load_hydro_export hostile inputs & _apply_hydro_to_scenario cleanup
    sym_exp = tmp_path / "sym_exp.json"
    real_exp = tmp_path / "real_exp.json"
    real_exp.write_text(json.dumps(cf_exp), encoding="utf-8")
    sym_exp.symlink_to(real_exp)
    with pytest.raises(ValueError, match="cannot open hydro export"):
        rfp._load_hydro_export(sym_exp)
    fifo_exp = tmp_path / "fifo_exp.json"
    os.mkfifo(fifo_exp)
    with pytest.raises(ValueError, match="regular file"):
        rfp._load_hydro_export(fifo_exp)
    with monkeypatch.context() as mp:
        mp.setattr(rfp, "_HYDRO_MAX_IO_BYTES", 10)
        with pytest.raises(ValueError, match="exceeds size limit"):
            rfp._load_hydro_export(real_exp)
    for bad_name, raw, match in (
        ("utf8.json", b"\xff\xfe", "not valid UTF-8"),
        ("mal.json", b"{bad", "malformed hydro export JSON"),
        ("list.json", b"[]", "did not parse to a dict"),
        ("dup.json", b'{"a":1,"a":2}', "duplicate JSON key"),
        ("nan.json", b'{"a":NaN}', "non-finite JSON constant"),
        (
            "ambig.json",
            json.dumps({"cashflow_export": cf_exp, "hydro_export": cf_exp}).encode(),
            "ambiguous hydro export wrapper",
        ),
        ("wrap_bad.json", b'{"cashflow_export": "bad"}', "must map to a JSON object"),
    ):
        bp = tmp_path / bad_name
        bp.write_bytes(raw)
        with pytest.raises(ValueError, match=match):
            rfp._load_hydro_export(bp)
    # Full assessment export with extra keys rejected by strict HydroCashflowExport
    full_exp_file = tmp_path / "full_exp.json"
    full_exp_file.write_text(json.dumps(valid_exp), encoding="utf-8")
    with pytest.raises(ValidationError):
        rfp._load_hydro_export(full_exp_file)
    # Temp patched YAML cleanup when yaml.safe_dump fails
    scen_file = tmp_path / "clean_scen.yaml"
    scen_file.write_text(
        yaml.safe_dump({"project": {"capacity_mw": 8.0}}), encoding="utf-8"
    )
    before = set(tmp_path.glob("*.patched.yaml"))
    with monkeypatch.context() as mp:

        def _dump_boom(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("yaml dump failed")

        mp.setattr(rfp.yaml, "safe_dump", _dump_boom)
        with pytest.raises(OSError, match="yaml dump failed"):
            rfp._apply_hydro_to_scenario(
                scen_file, real_exp, "overwrite", None, "P50", "hydro"
            )
    assert set(tmp_path.glob("*.patched.yaml")) == before
