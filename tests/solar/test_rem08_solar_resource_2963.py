"""REM-08 solar-resource remediation tests (#2963).

TEST-01 analytical oracles (closed-form exceedance P50/P75/P90, energy-weighted
arithmetic series mean for soiling, source-quality weighting) paired with hostile
NaN/Inf/bool/out-of-range negative controls across all REM-08 solar modules.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from analytics.core.exceedance import EXCEEDANCE_Z
from solar_resource.bifacial_guard import detect_bifacial_uplift
from solar_resource.cashflow_adapter import (
    SolarAdapterDriftError,
    SolarCashflowExport,
    solar_export_to_scenario_patch,
)
from solar_resource.exceedance import (
    SolarUncertaintyBudget,
    exceedance_levels_solar,
    solar_uncertainty_from_config,
)
from solar_resource.long_term_trend import _classify, compute_solar_trend
from solar_resource.pv_bess_dispatch import BessConfig, DispatchConfig, Window
from solar_resource.pv_bess_sizing import BatteryHealth, dispatch_columns
from solar_resource.pv_producer import SolarResourceConfig
from solar_resource.soiling_profile import SoilingProfile, soiling_profile_from_config
from solar_resource.source_quality import grade_solar_source_quality

# ---------------------------------------------------------------------------
# FIND-B03A-03: Solar Cashflow-Adapter NaN / Inf / Bool Guards
# ---------------------------------------------------------------------------


def _sample_solar_export(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "scenario": "P50",
        "technology": "solar",
        "annual_energy_gwh": 73.8,
        "capacity_factor": 0.1685,
        "dc_capacity_mw": 50.0,
        "specific_yield_kwh_per_kwp": 1476.0,
    }
    base.update(overrides)
    return base


def _sample_solar_scenario() -> dict[str, Any]:
    return {
        "project": {"capacity_mw": 200.0, "capacity_factor": 0.30},
        "generation": {
            "technologies": {
                "solar": {
                    "type": "solar",
                    "capacity_mw": 50.0,
                    "capacity_factor": 0.1685,
                    "aep_gwh": 73.8,
                }
            }
        },
    }


@pytest.mark.parametrize(
    "field,bad_val",
    [
        ("annual_energy_gwh", float("inf")),
        ("annual_energy_gwh", float("nan")),
        ("annual_energy_gwh", True),
        ("capacity_factor", True),
        ("dc_capacity_mw", float("inf")),
        ("specific_yield_kwh_per_kwp", True),
    ],
)
def test_solar_cashflow_export_rejects_bool_and_nonfinite(
    field: str, bad_val: Any
) -> None:
    with pytest.raises(ValidationError):
        SolarCashflowExport.model_validate(_sample_solar_export(**{field: bad_val}))


@pytest.mark.parametrize("bad_tol", [float("nan"), float("inf"), -0.5, True, False])
def test_solar_adapter_rejects_invalid_tolerance(bad_tol: Any) -> None:
    with pytest.raises(ValueError, match="tolerance_pct"):
        solar_export_to_scenario_patch(
            _sample_solar_export(),
            _sample_solar_scenario(),
            adapter_mode="validate_only",
            tolerance_pct=bad_tol,
        )


@pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), True])
def test_solar_adapter_rejects_nan_inf_bool_in_scenario(bad_val: Any) -> None:
    scen_cap = _sample_solar_scenario()
    scen_cap["generation"]["technologies"]["solar"]["capacity_mw"] = bad_val
    with pytest.raises(SolarAdapterDriftError):
        solar_export_to_scenario_patch(
            _sample_solar_export(), scen_cap, adapter_mode="validate_only"
        )

    scen_cf = _sample_solar_scenario()
    scen_cf["generation"]["technologies"]["solar"]["capacity_factor"] = bad_val
    with pytest.raises(SolarAdapterDriftError):
        solar_export_to_scenario_patch(
            _sample_solar_export(), scen_cf, adapter_mode="validate_only"
        )


# ---------------------------------------------------------------------------
# FIND-B03A-05: Solar Exceedance Kernels
# ---------------------------------------------------------------------------


def test_solar_exceedance_closed_form_oracle_and_guards() -> None:
    budget = SolarUncertaintyBudget.shared_defaults()
    res = exceedance_levels_solar(
        100.0, budget, life_years=25, p50_haircut_pct=2.0, correlation=0.25
    )
    expected_p50 = 98.0
    sig1 = budget.combined_sigma_pct(1.0, 0.25)
    sig25 = budget.combined_sigma_pct(25.0, 0.25)
    assert res.p50_gwh == pytest.approx(expected_p50)
    assert res.p90_1yr_gwh == pytest.approx(
        expected_p50 * (1.0 - EXCEEDANCE_Z[90] * sig1 / 100.0)
    )
    assert res.p90_life_gwh == pytest.approx(
        expected_p50 * (1.0 - EXCEEDANCE_Z[90] * sig25 / 100.0)
    )

    with pytest.raises(ValueError, match="life_years"):
        budget.combined_sigma_pct(0)
    with pytest.raises(ValueError, match="correlation"):
        budget.systematic_sigma_pct(float("nan"))
    with pytest.raises(ValueError, match="correlation"):
        budget.systematic_sigma_pct(True)
    with pytest.raises(ValueError, match="p50_haircut_pct"):
        exceedance_levels_solar(100.0, budget, life_years=20, p50_haircut_pct=120.0)
    with pytest.raises(ValueError, match="life_years"):
        exceedance_levels_solar(100.0, budget, life_years=0)
    with pytest.raises(ValueError, match="correlation"):
        exceedance_levels_solar(100.0, budget, life_years=20, correlation=float("nan"))
    with pytest.raises(ValueError, match="p50_gwh"):
        exceedance_levels_solar(True, budget, life_years=20)
    with pytest.raises(ValueError):
        solar_uncertainty_from_config({"p50_haircut_pct": 100.0})
    with pytest.raises(ValueError):
        solar_uncertainty_from_config({"life_years": True})
    with pytest.raises(ValueError):
        solar_uncertainty_from_config({"correlation": 1.5})


# ---------------------------------------------------------------------------
# FIND-B03A-10, 11, 12, 17, 18
# ---------------------------------------------------------------------------


def test_solar_long_term_trend_rejects_nan_series() -> None:
    s = pd.Series(
        [
            2000.0,
            2005.0,
            float("nan"),
            1995.0,
            1990.0,
            1985.0,
            1980.0,
            1975.0,
            1970.0,
            1965.0,
        ],
        index=range(2015, 2025),
    )
    with pytest.raises(ValueError, match="finite"):
        compute_solar_trend(s)
    with pytest.raises(ValueError, match="finite"):
        _classify(float("nan"), float("nan"), float("nan"))


def test_soiling_profile_closed_form_oracle_and_guards() -> None:
    # Closed-form arithmetic sum: floor + rate * (D - 1) / 2 when uncapped.
    prof = SoilingProfile(
        accumulation_rate_pct_per_day=0.25, wash_interval_days=10, clean_floor_pct=0.5
    )
    expected = 0.5 + 0.25 * (10 - 1) / 2.0
    assert prof.effective_soiling_pct() == pytest.approx(expected)

    with pytest.raises(ValueError, match="saturation_cap_pct"):
        SoilingProfile(
            accumulation_rate_pct_per_day=5.0,
            wash_interval_days=60,
            saturation_cap_pct=150.0,
        )
    with pytest.raises(ValueError, match="effective soiling loss"):
        SoilingProfile(
            accumulation_rate_pct_per_day=5.0,
            wash_interval_days=60,
            saturation_cap_pct=None,
        ).effective_soiling_pct()
    with pytest.raises(ValueError, match="wash_interval_days"):
        SoilingProfile(accumulation_rate_pct_per_day=0.2, wash_interval_days=2.9)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="wash_interval_days"):
        soiling_profile_from_config(
            {"accumulation_rate_pct_per_day": 0.2, "wash_interval_days": 2.9}
        )
    with pytest.raises(ValueError, match="wash_interval_days"):
        soiling_profile_from_config(
            {"accumulation_rate_pct_per_day": 0.2, "wash_interval_days": True}
        )


@pytest.mark.parametrize("bad_years", [float("nan"), float("inf"), True, False, -1.0])
def test_source_quality_rejects_nonfinite_and_bool(bad_years: Any) -> None:
    with pytest.raises(ValueError, match="years_of_record"):
        grade_solar_source_quality(years_of_record=bad_years)


def test_secondary_solar_entrypoints_reject_nan_bool_and_hygiene() -> None:
    # SolarResourceConfig rejects NaN/Inf/bool fields.
    with pytest.raises(ValueError, match="dc_capacity_mw"):
        SolarResourceConfig(
            latitude=8.27,
            longitude=79.75,
            annual_ghi_kwh_m2=2000.0,
            dc_capacity_mw=float("nan"),
            tilt_deg=8.0,
            azimuth_deg=180.0,
            dc_ac_ratio=1.2,
        )
    with pytest.raises(ValueError, match="latitude"):
        SolarResourceConfig(
            latitude=True,
            longitude=79.75,
            annual_ghi_kwh_m2=2000.0,
            dc_capacity_mw=50.0,
            tilt_deg=8.0,
            azimuth_deg=180.0,
            dc_ac_ratio=1.2,
        )

    # BatteryHealth.soh_path rejects NaN/bool fade & non-int years.
    bh = BatteryHealth(
        fade_pct_per_year=2.0,
        fade_basis="test",
        augment_below_soh=0.80,
        restore_to_soh=0.95,
        augmentation_usd_per_kwh=100.0,
        augmentation_basis="test",
        replaces_price_reserve=True,
    )
    with pytest.raises(ValueError, match="fade"):
        bh.soh_path(float("nan"), 10)
    with pytest.raises(ValueError, match="years"):
        bh.soh_path(0.02, True)

    # dispatch_columns rejects NaN/bool arrays.
    idx = pd.date_range("2025-01-01", periods=4, freq="h", tz="UTC")
    bess = BessConfig(
        power_mw=5.0,
        energy_mwh=20.0,
        round_trip_efficiency=0.85,
        charge_efficiency=0.95,
        min_soc_fraction=0.1,
        max_soc_fraction=0.9,
        grid_charging=False,
    )
    dcfg = DispatchConfig(
        timezone="UTC",
        windows=(
            Window(
                name="peak",
                start_minute=18 * 60,
                end_minute=22 * 60,
                rate="priority",
            ),
        ),
        export_limit_mw=50.0,
        charge_policy="fill",
        cyclic_soc_tolerance_mwh=1e-4,
        cyclic_soc_max_iterations=20,
    )
    with pytest.raises(ValueError):
        dispatch_columns(
            np.full(4, 10.0),
            idx,
            scale=np.array([float("nan")]),
            energy_mwh=np.array([20.0]),
            round_trip_efficiency=np.array([0.85]),
            bess=bess,
            cfg=dcfg,
        )

    # bifacial_guard treats boolean numeric keys as non-neutral and "false" as neutral.
    assert detect_bifacial_uplift({"bifacial": "false"}) is None
    assert detect_bifacial_uplift({"bifacial_gain": True}) == ("bifacial_gain", True)
    assert detect_bifacial_uplift({"bifacial_gain": float("nan")}) is not None
