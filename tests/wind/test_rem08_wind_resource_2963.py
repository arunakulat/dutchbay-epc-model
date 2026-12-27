"""REM-08 wind-resource & PySAM-sandbox remediation tests (#2963).

TEST-01 physics oracles (closed-form Rayleigh/Weibull analytical integrals, exact
calendar-month hours, Justus Weibull recovery, PUCSL BESS component algebra) paired
with hostile NaN/Inf/bool/out-of-range negative controls across all REM-08 wind modules.
"""

from __future__ import annotations

import builtins
import importlib
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from analytics.power_curves.oem_parser import (
    parse_envision_en171_curve,
    validate_power_curve_iec_compliance,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.wind.aep_tornado import _scaled_losses, run_aep_tornado
from analytics.wind.commercial_bess_lp import (
    CommercialBessLpSpec,
    solve_commercial_bess_lp,
)
from analytics.wind.mc_aep_weibull import fit_weibull_from_series, run_mc_aep
from analytics.wind.met_mast_transfer import sector_index, shear_exponent
from analytics.wind.wind_bess_options import bess_component, dispatch
from analytics.wind.wind_integration import derive_capacity_factor_from_aep
from analytics.wind.wind_rose import build_wind_rose
from wind_resource.aep_integral import HOURS_PER_YEAR, gross_aep_farm_gwh
from wind_resource.aep_summary import _resolve_wake_ti, build_aep_summary_from_config
from wind_resource.bankable_aep import (
    UncertaintyBudget,
    budget_from_mapping,
    density_velocity_factor,
    exceedance_levels,
    gross_aep_weibull,
    interannual_variability_drift,
)
from wind_resource.cashflow_adapter import (
    WindAdapterDriftError,
    WindCashflowExport,
    wind_export_to_scenario_patch,
)
from wind_resource.crossval import build_crossval_assessment, crossval_settings
from wind_resource.energy_calculator import EnergyCalculator
from wind_resource.long_term_trend import _classify, compute_trend
from wind_resource.power_curve_sourcing import from_wasp_wtg
from wind_resource.project_terms import WindProjectTerms
from wind_resource.synthetic_mcp_measurement import synthetic_series_for_audit
from wind_resource.wind_analyzer import WindAnalyzer
from wind_resource.wind_pipeline import WindPipeline

# ---------------------------------------------------------------------------
# FIND-B03A-04: Analytic Weibull Gross-AEP Integrator + closed-form oracle
# ---------------------------------------------------------------------------


def test_rayleigh_closed_form_oracle_with_high_cutout_no_tail_inflation() -> None:
    """Closed-form Rayleigh (k=2) integral oracle for constant power over [v_in, v_out].

    For P(v) = P_rated on [v_in, v_out] and Weibull(A, k=2), the exact mean power is
    P_rated * (exp(-(v_in/A)^2) - exp(-(v_out/A)^2)). Previously A=18, cut_out=34 m/s
    truncated the grid at 29.95 m/s and renormalized PDF to 1.0 (+2.844% bias).
    """
    a, k = 18.0, 2.0
    v_in, v_out = 3.0, 34.0
    p_rated_kw = 10_000.0
    n_turbines = 15

    ws = np.array([0.0, 2.95, 3.0, 15.0, 34.0, 34.05], dtype=float)
    pw = np.array([0.0, 0.0, p_rated_kw, p_rated_kw, p_rated_kw, 0.0], dtype=float)

    exact_gwh = (
        n_turbines
        * p_rated_kw
        * (math.exp(-((v_in / a) ** k)) - math.exp(-((v_out / a) ** k)))
        * HOURS_PER_YEAR
        / 1e6
    )
    got_gwh = gross_aep_farm_gwh(a, k, ws, pw, n_turbines)
    assert got_gwh == pytest.approx(exact_gwh, rel=1e-3)

    # Also verify bankable_aep.gross_aep_weibull agrees with the same closed-form oracle.
    bankable_res = gross_aep_weibull(
        wind_speed_ms=ws.tolist(),
        power_kw=pw.tolist(),
        weibull_a=a,
        weibull_k=k,
        rated_power_kw=p_rated_kw,
        n_turbines=n_turbines,
        cut_in_ms=v_in,
        cut_out_ms=v_out,
    )
    assert bankable_res.aep_gwh_farm == pytest.approx(exact_gwh, rel=1e-3)


@pytest.mark.parametrize("bad_a", [-5.0, 0.0, float("nan"), float("inf"), True, False])
def test_aep_integral_rejects_invalid_weibull_scale(bad_a: Any) -> None:
    ws = np.array([0.0, 3.0, 12.0, 25.0])
    pw = np.array([0.0, 0.0, 10000.0, 10000.0])
    with pytest.raises(ValueError, match="weibull_a"):
        gross_aep_farm_gwh(bad_a, 2.0, ws, pw, 15)


@pytest.mark.parametrize("bad_k", [-1.5, 0.0, float("nan"), float("inf"), True])
def test_aep_integral_rejects_invalid_weibull_shape(bad_k: Any) -> None:
    ws = np.array([0.0, 3.0, 12.0, 25.0])
    pw = np.array([0.0, 0.0, 10000.0, 10000.0])
    with pytest.raises(ValueError, match="weibull_k"):
        gross_aep_farm_gwh(8.2, bad_k, ws, pw, 15)


@pytest.mark.parametrize("bad_n", [0, -2, True, False, 1.5])
def test_aep_integral_rejects_invalid_turbine_count(bad_n: Any) -> None:
    ws = np.array([0.0, 3.0, 12.0, 25.0])
    pw = np.array([0.0, 0.0, 10000.0, 10000.0])
    with pytest.raises(ValueError, match="n_turbines"):
        gross_aep_farm_gwh(8.2, 2.5, ws, pw, bad_n)


# ---------------------------------------------------------------------------
# FIND-B03A-03: Wind Cashflow-Adapter NaN / Inf / Bool Guards
# ---------------------------------------------------------------------------


def _sample_wind_export(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "scenario": "P75",
        "annual_generation_mwh": 430_000.0,
        "capacity_factor_percent": 32.7,
        "revenue_annual_usd": 28_000_000.0,
        "revenue_cumulative_usd": 560_000_000.0,
        "project_capacity_mw": 150.0,
        "num_turbines": 15,
        "rated_capacity_per_turbine_kw": 10_000.0,
        "ppa_years": 20,
        "tariff_lkr_per_kwh": 20.0,
        "exchange_rate_lkr_usd": 300.0,
    }
    base.update(overrides)
    return base


def _sample_wind_scenario(**overrides: Any) -> dict[str, Any]:
    scen: dict[str, Any] = {
        "project": {"capacity_mw": 150.0, "capacity_factor": 0.327},
        "tariff": {"lkr_per_kwh": 20.0},
        "fx": {"start_lkr_per_usd": 300.0},
    }
    scen.update(overrides)
    return scen


@pytest.mark.parametrize(
    "field,bad_val",
    [
        ("annual_generation_mwh", float("inf")),
        ("annual_generation_mwh", float("nan")),
        ("annual_generation_mwh", True),
        ("capacity_factor_percent", True),
        ("num_turbines", True),
        ("ppa_years", True),
        ("tariff_lkr_per_kwh", float("inf")),
    ],
)
def test_wind_cashflow_export_rejects_bool_and_nonfinite(
    field: str, bad_val: Any
) -> None:
    with pytest.raises(ValidationError):
        WindCashflowExport.model_validate(_sample_wind_export(**{field: bad_val}))


@pytest.mark.parametrize("bad_tol", [float("nan"), float("inf"), -0.1, True, False])
def test_wind_adapter_rejects_invalid_tolerance(bad_tol: Any) -> None:
    with pytest.raises(ValueError, match="tolerance_pct"):
        wind_export_to_scenario_patch(
            _sample_wind_export(),
            _sample_wind_scenario(),
            adapter_mode="validate_only",
            tolerance_pct=bad_tol,
        )


@pytest.mark.parametrize("bad_scen_val", [float("nan"), float("inf"), True])
def test_wind_adapter_rejects_nan_inf_bool_in_scenario(bad_scen_val: Any) -> None:
    scen = _sample_wind_scenario()
    scen["project"]["capacity_mw"] = bad_scen_val
    with pytest.raises(WindAdapterDriftError):
        wind_export_to_scenario_patch(
            _sample_wind_export(),
            scen,
            adapter_mode="validate_only",
            tolerance_pct=0.5,
        )


# ---------------------------------------------------------------------------
# FIND-B03A-05: Bankable AEP Density & Exceedance Kernel Validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rho_site,rho_ref",
    [
        (float("nan"), 1.225),
        (float("inf"), 1.225),
        (True, 1.225),
        (1.15, float("nan")),
        (1.15, True),
        (0.0, 1.225),
    ],
)
def test_density_velocity_factor_rejects_nonfinite_and_bool(
    rho_site: Any, rho_ref: Any
) -> None:
    with pytest.raises(ValueError):
        density_velocity_factor(rho_site, rho_ref)


def test_exceedance_levels_kernel_rejects_invalid_inputs() -> None:
    b = UncertaintyBudget.shared_defaults()
    with pytest.raises(ValueError, match="p50_haircut_pct"):
        exceedance_levels(100.0, b, life_years=20, p50_haircut_pct=120.0)
    with pytest.raises(ValueError, match="p50_haircut_pct"):
        exceedance_levels(100.0, b, life_years=20, p50_haircut_pct=100.0)
    with pytest.raises(ValueError, match="life_years"):
        exceedance_levels(100.0, b, life_years=0)
    with pytest.raises(ValueError, match="life_years"):
        exceedance_levels(100.0, b, life_years=True)
    with pytest.raises(ValueError, match="correlation"):
        exceedance_levels(100.0, b, life_years=20, correlation=float("nan"))
    with pytest.raises(ValueError, match="correlation"):
        exceedance_levels(100.0, b, life_years=20, correlation=1.5)
    with pytest.raises(ValueError, match="p50_gwh"):
        exceedance_levels(True, b, life_years=20)
    with pytest.raises(ValueError, match="wake_model_pct"):
        budget_from_mapping({"wake_model_pct": float("nan")})
    with pytest.raises(ValueError, match="wake_model_pct"):
        budget_from_mapping({"wake_model_pct": True})
    with pytest.raises(ValueError):
        interannual_variability_drift(float("nan"), 4.0)


# ---------------------------------------------------------------------------
# FIND-B03A-06: PySAM Sandbox Import Safety & Non-Reliance Metadata
# ---------------------------------------------------------------------------


def test_pysam_sandbox_import_safe_and_call_time_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import analytics.pysam_sandbox as pysam_pkg
    import analytics.pysam_sandbox.pysam_runner as pysam_runner_mod

    orig_find_spec = importlib.util.find_spec
    orig_import = builtins.__import__

    def _no_pysam_spec(name: str, package: str | None = None) -> Any:
        if name == "PySAM" or name.startswith("PySAM."):
            return None
        return orig_find_spec(name, package)

    def _no_pysam_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "PySAM" or name.startswith("PySAM."):
            raise ModuleNotFoundError("No module named 'PySAM'")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", _no_pysam_spec)
    monkeypatch.setattr(builtins, "__import__", _no_pysam_import)

    reloaded_pkg = importlib.reload(pysam_pkg)
    reloaded_runner = importlib.reload(pysam_runner_mod)
    assert reloaded_pkg.PYSAM_AVAILABLE is False
    assert reloaded_pkg.PySAMRunner.bankable is False
    assert reloaded_pkg.PySAMRunner.lender_reliance_granted is False
    assert reloaded_pkg.PySAMRunner.screening_only is True
    assert reloaded_pkg.PySAMRunner.hold_union == HOLD_UNION
    assert reloaded_pkg.PySAMRunner.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    with pytest.raises(ImportError, match="NREL-PySAM"):
        reloaded_pkg.PySAMRunner("missing.srw", 150.0)

    with pytest.raises(ValueError, match="capacity_mw"):
        reloaded_runner.PySAMRunner("missing.srw", float("nan"))
    with pytest.raises(ValueError, match="capacity_mw"):
        reloaded_runner.PySAMRunner("missing.srw", True)


# ---------------------------------------------------------------------------
# FIND-B03A-08, 09, 10, 13, 14, 15, 16, 17, 18
# ---------------------------------------------------------------------------


def test_wind_rose_rejects_inf_and_bool() -> None:
    with pytest.raises(ValueError, match="infinite"):
        build_wind_rose([float("inf"), 90.0], n_sectors=12)
    with pytest.raises(ValueError, match="infinite"):
        build_wind_rose([0.0, 90.0], n_sectors=12, ws_series=[float("inf"), 5.0])
    with pytest.raises(ValueError, match="n_sectors"):
        build_wind_rose([0.0], n_sectors=True)
    with pytest.raises(ValueError, match="calm_limit"):
        build_wind_rose([0.0], n_sectors=12, calm_limit=float("nan"))


def test_aep_tornado_rejects_nan_losses_and_bad_density() -> None:
    with pytest.raises(ValueError, match="wake_loss_pct"):
        _scaled_losses({"wake_loss_pct": float("nan"), "availability_pct": 97.0}, 0.1)
    with pytest.raises(ValueError, match="availability_pct"):
        _scaled_losses({"wake_loss_pct": 5.0, "availability_pct": True}, 0.1)
    from analytics.wind.aep_tornado import AEPTornadoConfig

    cfg = AEPTornadoConfig(
        wind_bias_pct=5.0,
        shear_delta=0.05,
        losses_rel_pct=10.0,
        wind_data_height_m=100.0,
        hub_height_m=150.0,
    )
    with pytest.raises(ValueError, match="density_factor"):
        run_aep_tornado(
            weibull_a=8.2,
            weibull_k=2.6,
            losses={"wake_loss_pct": 5.0, "availability_pct": 97.0},
            n_turbines=15,
            density_factor=0.0,
            cfg=cfg,
        )


def test_wind_long_term_trend_rejects_nan_series() -> None:
    s = pd.Series(
        [8.0, 7.9, float("nan"), 7.7, 7.6, 7.5, 7.4, 7.3, 7.2, 7.1],
        index=range(2015, 2025),
    )
    with pytest.raises(ValueError, match="finite"):
        compute_trend(s)
    with pytest.raises(ValueError, match="finite"):
        _classify(float("nan"), float("nan"))


def test_wind_bess_options_rejects_nan_and_bool() -> None:
    with pytest.raises(ValueError):
        bess_component([10.0, float("nan")], [5.0, 1.0], 0.85)
    with pytest.raises(ValueError):
        bess_component([10.0, 2.0], [5.0, 1.0], True)
    with pytest.raises(ValueError):
        dispatch(
            np.array([float("nan"), 5.0]),
            ["2025010100", "2025010101"],
            power_mw=[2.0],
            energy_mwh=[4.0],
            round_trip_efficiency=0.85,
            window_utc_hours=[18],
            export_cap_mw=None,
        )


def test_aep_summary_rejects_string_bool_and_negative_rose_freq() -> None:
    cfg: dict[str, Any] = {
        "project": {"life_years": 20},
        "turbine": {
            "n_turbines": 14,
            "rated_power_mw": 10.0,
            "hub_height_m": 150.0,
            "rotor_diameter_m": 198.0,
        },
        "wind_resource": {"weibull_a": 8.199, "weibull_k": 2.665},
        "resource": {
            "turbines": {
                "count": 14,
                "rated_power_mw": 10.0,
                "hub_height_m": 150.0,
                "rotor_diameter_m": 198.0,
            },
            "power_curve": {
                "curve_key": "iea_reference_10mw",
                "source_id": "IEA_REFERENCE_10MW_198_PC",
                "source_type": "REFERENCE",
            },
            "losses": {
                "wake_loss_pct": 7.32,
                "availability_pct": 97.0,
                "electrical_loss_pct": 2.0,
                "curtailment_pct": 2.0,
                "other_pct": 1.0,
            },
            "wake": {"model_live": "false"},
        },
    }
    with pytest.raises(ValueError, match="model_live"):
        build_aep_summary_from_config(cfg)

    cfg["resource"]["wake"] = {"model_live": False}
    cfg["resource"]["wind_rose"] = {
        "sector_deg": [0.0, 180.0],
        "frequency": [10.0, -5.0],
    }
    with pytest.raises(ValueError, match="frequency"):
        build_aep_summary_from_config(cfg)

    assert _resolve_wake_ti({"turbulence_intensity": 0.1}) == (0.1, "")


def test_oem_parser_rejects_bool_density_and_handles_non_en171_compliance() -> None:
    with pytest.raises(ValueError, match="Air density"):
        parse_envision_en171_curve(air_density_kgm3=True)

    # Curve starting at ws=6.0 with non-zero power should return cutin_ok=False, not crash.
    high_cutin = pd.DataFrame(
        {
            "wind_speed_ms": [6.0, 8.0, 12.0, 25.0],
            "power_kw": [500.0, 2000.0, 10000.0, 0.0],
        }
    )
    res = validate_power_curve_iec_compliance(
        high_cutin, cut_in_ms=3.0, rated_power_kw=10000.0
    )
    assert res["cutin_ok"] is False
    assert res["rated_power_ok"] is True
    assert res["compliant"] is False

    # Mismatched rated power must fail rated_power_ok instead of hardcoding True.
    res_bad_rated = validate_power_curve_iec_compliance(
        high_cutin, cut_in_ms=6.0, rated_power_kw=15000.0
    )
    assert res_bad_rated["rated_power_ok"] is False
    assert res_bad_rated["compliant"] is False


def test_mc_aep_weibull_rejects_nan_neg_and_constant_series() -> None:
    with pytest.raises(ValueError, match="non-finite"):
        fit_weibull_from_series([float("nan")] + [7.0 + 0.1 * i for i in range(12)])
    with pytest.raises(ValueError, match="negative"):
        fit_weibull_from_series([-1.0] + [7.0 + 0.1 * i for i in range(12)])
    with pytest.raises(ValueError, match="zero variance"):
        fit_weibull_from_series([7.0] * 12)

    fit = fit_weibull_from_series([5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 6.5, 7.5, 8.5, 9.5])
    with pytest.raises(ValueError, match="weibull_uncertainty_pct"):
        run_mc_aep(
            fit,
            n_turbines=15,
            capacity_mw=10.0,
            losses={"wake_loss_pct": 5.0, "availability_pct": 97.0},
            curve_key="iea_reference_10mw",
            weibull_uncertainty_pct=float("nan"),
        )


def test_secondary_wind_entrypoints_reject_nan_inf_bool_and_zero_energy_tolling() -> (
    None
):
    with pytest.raises(ValueError):
        derive_capacity_factor_from_aep(float("nan"), 150.0)
    with pytest.raises(ValueError):
        derive_capacity_factor_from_aep(400.0, True)

    with pytest.raises(ValueError):
        sector_index([float("inf"), 90.0], 12)
    with pytest.raises(ValueError):
        shear_exponent(float("nan"), 8.0, 50.0, 100.0)
    with pytest.raises(ValueError):
        shear_exponent(True, 8.0, 50.0, 100.0)

    assert crossval_settings({}) is None
    with pytest.raises(ValueError):
        crossval_settings(
            {
                "resource": {
                    "crossval": {
                        "enabled": True,
                        "source_type": "merra2",
                        "drift_tolerance_pct": float("inf"),
                    }
                }
            }
        )
    idx = pd.date_range("2020-01-01", periods=100, freq="h")
    df_ref = pd.DataFrame({"ws_150m": np.linspace(5.0, 11.0, 100)}, index=idx)
    with pytest.raises(ValueError):
        build_crossval_assessment(
            df_ref,
            {
                "wind_resource": {"weibull_a": 8.2, "weibull_k": 2.6},
                "resource": {"wind": {"source_id": "X", "source_type": "ERA5"}},
            },
            "ws_150m",
            source_type="merra2",
            drift_tolerance_pct=float("nan"),
        )

    # Commercial BESS LP must reject zero-energy tolling credit when power > 0 & cap_rate > 0.
    with pytest.raises(ValueError, match="energy_mwh must be > 0"):
        solve_commercial_bess_lp(
            CommercialBessLpSpec(
                wind_mw=np.full(24, 2.0),
                tou_tariff_lkr_per_kwh=np.full(24, 20.0),
                power_mw=5.0,
                energy_mwh=0.0,
                round_trip_efficiency=0.85,
                capacity_charge_lkr_per_mw_month=1_000_000.0,
            )
        )


def test_b03a18_wind_hygiene_fixes(tmp_path: Path) -> None:
    # 1. EnergyCalculator monthly hours must be true calendar hours summing to 8760.
    idx = pd.date_range("2001-01-01", periods=8760, freq="h")
    df = pd.DataFrame({"ws_150m": np.full(8760, 10.0)}, index=idx)
    terms = WindProjectTerms(
        losses={
            "wake_loss_pct": 5.0,
            "availability_pct": 97.0,
            "electrical_loss_pct": 2.0,
            "curtailment_pct": 0.0,
            "other_pct": 0.0,
        },
        tariff_lkr_per_kwh=20.0,
        exchange_rate_lkr_usd=300.0,
        ppa_years=20,
    )
    curve_df = parse_envision_en171_curve(1.225)
    curve_dict = {
        "ws": curve_df["wind_speed_ms"].tolist(),
        "power": curve_df["power_kw"].tolist(),
    }
    calc = EnergyCalculator(
        df=df, power_curve=curve_dict, num_turbines=10, project_terms=terms
    )
    monthly = calc.calculate_monthly_energy()
    gross = calc.calculate_gross_aep()
    assert math.isclose(
        monthly["energy_mwh"].sum(), gross["windfarm_aep_mwh"], rel_tol=1e-9
    )

    # 2. Malformed WAsP XML with missing PowerOutput on a DataPoint must fail loud.
    wtg_path = tmp_path / "bad.wtg"
    wtg_path.write_text(
        """<WindTurbineGenerator Description="Bad">
        <PerformanceTable AirDensity="1.225">
            <DataPoint WindSpeed="3.0" PowerOutput="0"/>
            <DataPoint WindSpeed="5.0"/>
            <DataPoint WindSpeed="12.0" PowerOutput="5000000"/>
        </PerformanceTable>
        </WindTurbineGenerator>""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Malformed <DataPoint>"):
        from_wasp_wtg(wtg_path)

    # 3. Single-year WindAnalyzer interannual variability must not emit NaN.
    one_yr = pd.DataFrame(
        {"ws_150m": np.full(24, 8.0)},
        index=pd.date_range("2024-01-01", periods=24, freq="h"),
    )
    iav = WindAnalyzer(one_yr).calculate_interannual_variability()
    assert iav["std_annual_ws"] == 0.0
    assert iav["cov_annual_ws"] == 0.0

    # 4. WindPipeline sanitizes untrusted location name and validates air density.
    with pytest.raises(ValueError, match="air_density_site_kgm3"):
        WindPipeline(
            location={"name": "Test", "lat": 8.0, "lon": 79.0},
            hub_height=150,
            turbine_model="iea_reference_10mw",
            num_turbines=15,
            project_terms=terms,
            cache_dir=str(tmp_path / "cache"),
            output_dir=str(tmp_path / "out"),
            air_density_site_kgm3=True,
        )
    pipe = WindPipeline(
        location={"name": "../../Escape Site", "lat": 8.0, "lon": 79.0},
        hub_height=150,
        turbine_model="iea_reference_10mw",
        num_turbines=15,
        project_terms=terms,
        cache_dir=str(tmp_path / "cache2"),
        output_dir=str(tmp_path / "out2"),
    )
    assert "/" not in pipe._location_slug()
    assert ".." not in pipe._location_slug()

    # 5. synthetic_mcp_measurement rejects boolean mast_seed.
    with pytest.raises(ValueError, match="mast_seed"):
        synthetic_series_for_audit(
            {
                "generator": {
                    "reference_seed": 1,
                    "mast_seed": True,
                    "reference_hours": 100,
                    "campaign_hours": 50,
                    "reference_mean_ms": 7.0,
                    "reference_sigma_ms": 1.5,
                    "ar1_phi": 0.8,
                },
                "mast_bias": {"slope": 1.0, "intercept": 0.0, "noise_sigma_ms": 0.2},
            }
        )
