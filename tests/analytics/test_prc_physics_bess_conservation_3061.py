"""Independent TEST-01 mathematical oracles & adversarial tests for PR-C (#3061).

Covers all 5 Neon-High verified physics & BESS conservation findings:
1. W1-H3-B01 (`analytics/bess_milp_dispatch.py`):
   - Eliminates double-counting of stored energy between active discharge `d[t]` and
     ancillary spinning reserve `r[t]` (`d[t]/eta_d + r[t]*dt/eta_d <= s_start[t] - s_min`).
   - Driver responsiveness oracle: increasing initial stored energy scales combined
     discharge + reserve revenue proportionally up to the converter power cap.
   - Post-solve verification rejects corrupted solver vectors violating reserve backing,
     POC envelope, or `max_total_discharge_mwh`.
2. W1-H3-B02 (`analytics/wind/commercial_bess_lp.py`):
   - Exact telescoping conservation residual:
     `residual = (discharged_mwh / (eta_c * eta_d)) + (soc_delta / eta_c) + (self_dis_loss / eta_c) - charged_mwh == 0`.
   - Verified across asymmetric efficiencies (`eta_c != eta_d`, `soc_delta != 0`) and
     non-zero `self_discharge_fraction_per_hour`, with symmetric `abs(residual) > _SOLVER_TOL`
     failing closed on both positive and negative corrupted residuals.
3. W1-H3-M01 (`analytics/grid/capabilities/bess_soc.py`):
   - Rejects `bool`, `np.bool_`, and non-integer `float` (`1.9`, `nan`, `inf`) on both
     `soh_curve` keys and `reference_year`, while preserving valid integer / integral-float keys.
4. W1-H3-M03 (`analytics/power_curves/oem_parser.py`):
   - Enforces strictly increasing finite non-negative `wind_speed_ms` and matching-length
     finite non-negative `power_kw` across `_build_base_curve`, `interpolate_power_curve`,
     and `validate_power_curve_iec_compliance`.
5. W1-H3-M04 (`analytics/bess_synthetic_assessment.py`):
   - Rejects `bool`, `np.bool_`, `NaN`, `Inf`, and negative values (`< 0.0`) on both
     `capex.usd_total` (single-tech) and `technologies[tech].capex_usd` (multi-tech).
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

import analytics.bess_milp_dispatch as bmd
import analytics.wind.commercial_bess_lp as cblp
from analytics.bess_milp_dispatch import (
    BessMilpDispatchInput,
    BessMilpInfeasibleError,
    optimize_bess_dispatch,
)
from analytics.bess_synthetic_assessment import _battery_capex_usd
from analytics.grid.capabilities.bess_soc import bess_soc_state
from analytics.power_curves.oem_parser import (
    _build_base_curve,
    interpolate_power_curve,
    validate_power_curve_iec_compliance,
)
from analytics.storage_dispatch_contracts import ENERGY_TOLERANCE_MWH
from analytics.wind.commercial_bess_lp import (
    CommercialBessLpSpec,
    solve_commercial_bess_lp,
)

# =============================================================================
# 1. W1-H3-B01: BESS MILP Discharge + Ancillary Reserve Energy Backing
# =============================================================================


def test_w1_h3_b01_milp_prevents_double_counting_discharge_and_reserve() -> None:
    """Simultaneous positive export_price + ancillary_price obeys d/eta_d + r*dt/eta_d <= s_start - s_min."""
    # Exact counterexample from W1-H3-B01:
    # power_mw=10, energy_mwh=10, soh=1.0, eta_c=eta_d=1.0, s_min=0, initial_soc=0.5 (5.0 MWh),
    # terminal_soc_mode="free", export_price=100, ancillary_price=90, dt=1.0.
    # Only 5.0 MWh of physical energy exists at t=0. Export ($100/MWh) strictly dominates
    # ancillary ($90/MW-h), so optimal dispatch sells 5.0 MWh active discharge and 0.0 MW
    # reserve -> net revenue = $500 (NOT $950 from double-counting 5 MWh discharge + 5 MW reserve!).
    inp_5mwh = BessMilpDispatchInput(
        power_mw=10.0,
        energy_mwh=10.0,
        soh_fraction=1.0,
        charge_efficiency=1.0,
        discharge_efficiency=1.0,
        minimum_soc_fraction=0.0,
        maximum_soc_fraction=1.0,
        initial_soc_fraction=0.5,
        terminal_soc_mode="free",
        step_hours=1.0,
        renewable_generation_mwh=(0.0,),
        poc_limit_mw=(20.0,),
        export_price_usd_per_mwh=(100.0,),
        import_price_usd_per_mwh=(200.0,),
        allow_grid_charging=False,
        degradation_cost_usd_per_mwh=0.0,
        ancillary_price_usd_per_mw_h=(90.0,),
        ancillary_reserve_cap_mw=(10.0,),
    )
    res_5 = optimize_bess_dispatch(inp_5mwh)
    step0 = res_5.steps[0]
    committed_energy = (
        step0.bess_to_poc_mwh / 1.0 + step0.ancillary_reserve_mw * 1.0 / 1.0
    )
    assert committed_energy <= step0.soc_start_mwh + ENERGY_TOLERANCE_MWH
    assert step0.bess_to_poc_mwh == pytest.approx(5.0, abs=1e-6)
    assert step0.ancillary_reserve_mw == pytest.approx(0.0, abs=1e-6)
    assert res_5.total_net_revenue_usd == pytest.approx(500.0, abs=1e-6)

    # Multi-step asymmetric efficiency + POC cap split:
    # Step 0 & Step 1: poc_limit=4 MW (caps active discharge at 4 MWh per 1h step), P_max=10 MW,
    # eta_d=0.80, s_min=1.0 MWh, s_init=9.0 MWh (8.0 MWh usable above s_min).
    # In Step 0: active discharge d=4.0 MWh consumes 4.0/0.8 = 5.0 MWh stored, leaving 3.0 MWh
    # above s_min in Step 0 to back reserve r <= 3.0 * 0.8 / 1.0 = 2.4 MW (or carry to Step 1
    # where export_price=100 pays $100 * (3.0 * 0.8) = $240 vs Step 0 reserve $90 * 2.4 = $216!).
    inp_two_step = BessMilpDispatchInput(
        power_mw=10.0,
        energy_mwh=10.0,
        soh_fraction=1.0,
        charge_efficiency=0.9,
        discharge_efficiency=0.8,
        minimum_soc_fraction=0.1,
        maximum_soc_fraction=1.0,
        initial_soc_fraction=0.9,
        terminal_soc_mode="free",
        step_hours=0.5,
        renewable_generation_mwh=(0.0, 0.0),
        poc_limit_mw=(4.0, 4.0),
        export_price_usd_per_mwh=(100.0, 80.0),
        import_price_usd_per_mwh=(200.0, 200.0),
        allow_grid_charging=False,
        degradation_cost_usd_per_mwh=0.0,
        ancillary_price_usd_per_mw_h=(90.0, 90.0),
        ancillary_reserve_cap_mw=(10.0, 10.0),
    )
    res_2 = optimize_bess_dispatch(inp_two_step)
    s_min_2 = 10.0 * 0.1
    for st in res_2.steps:
        used_stored = (st.bess_to_poc_mwh / 0.8) + (st.ancillary_reserve_mw * 0.5 / 0.8)
        assert used_stored <= (st.soc_start_mwh - s_min_2) + ENERGY_TOLERANCE_MWH

    # Driver responsiveness oracle: raising initial_soc_fraction from 0.5 (5 MWh) to 0.8 (8 MWh)
    # when POC limit caps active discharge at 4.0 MWh lets the extra 3.0 MWh back ancillary
    # reserve (when export is capped at 4 MWh, remaining 4 MWh backs 4 MW reserve at $90 = $360!).
    inp_low_soc = BessMilpDispatchInput(
        power_mw=10.0,
        energy_mwh=10.0,
        soh_fraction=1.0,
        charge_efficiency=1.0,
        discharge_efficiency=1.0,
        minimum_soc_fraction=0.0,
        maximum_soc_fraction=1.0,
        initial_soc_fraction=0.4,
        terminal_soc_mode="free",
        step_hours=1.0,
        renewable_generation_mwh=(0.0,),
        poc_limit_mw=(4.0,),
        export_price_usd_per_mwh=(100.0,),
        import_price_usd_per_mwh=(200.0,),
        ancillary_price_usd_per_mw_h=(90.0,),
    )
    inp_high_soc = inp_low_soc.model_copy(update={"initial_soc_fraction": 0.8})
    res_low = optimize_bess_dispatch(inp_low_soc)
    res_high = optimize_bess_dispatch(inp_high_soc)
    # At 4 MWh stored: d=4, r=0 => rev=$400. At 8 MWh stored: d=4, r=4 => rev=$400 + $360 = $760!
    assert res_low.total_net_revenue_usd == pytest.approx(400.0, abs=1e-6)
    assert res_high.total_net_revenue_usd == pytest.approx(760.0, abs=1e-6)
    assert res_high.steps[0].bess_to_poc_mwh == pytest.approx(4.0, abs=1e-6)
    assert res_high.steps[0].ancillary_reserve_mw == pytest.approx(4.0, abs=1e-6)


def test_w1_h3_b01_post_solve_checks_reject_corrupted_reserve_poc_and_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Post-solve verifier fails closed on corrupted reserve backing, POC envelope, or throughput cap."""
    base_inp = BessMilpDispatchInput(
        power_mw=10.0,
        energy_mwh=10.0,
        soh_fraction=1.0,
        charge_efficiency=1.0,
        discharge_efficiency=1.0,
        minimum_soc_fraction=0.0,
        maximum_soc_fraction=1.0,
        initial_soc_fraction=0.5,
        terminal_soc_mode="free",
        step_hours=1.0,
        renewable_generation_mwh=(0.0,),
        poc_limit_mw=(4.0,),
        export_price_usd_per_mwh=(100.0,),
        import_price_usd_per_mwh=(200.0,),
        ancillary_price_usd_per_mw_h=(90.0,),
        max_total_discharge_mwh=3.0,
    )

    # 1. Corrupted reserve backing (mass balance holds: s_init=5, d=3 -> s_end=2, but r=4 => d+r=7 > 5)
    x_bad_res = np.zeros(bmd._VARS_PER_STEP, dtype=float)
    x_bad_res[bmd._IDX_DISCHARGE] = 3.0
    x_bad_res[bmd._IDX_RES] = 4.0
    x_bad_res[bmd._IDX_SOC_END] = 2.0
    monkeypatch.setattr(
        bmd,
        "milp",
        lambda *a, **k: SimpleNamespace(
            success=True, status=0, message="Optimal", x=x_bad_res
        ),
    )
    with pytest.raises(BessMilpInfeasibleError, match="reserve energy backing"):
        optimize_bess_dispatch(base_inp)

    # 2. Corrupted POC envelope (s_init=5, d=4.5 <= 5, r=0, s_end=0.5, but poc_limit=4.0)
    x_bad_poc = np.zeros(bmd._VARS_PER_STEP, dtype=float)
    x_bad_poc[bmd._IDX_DISCHARGE] = 4.5
    x_bad_poc[bmd._IDX_SOC_END] = 0.5
    monkeypatch.setattr(
        bmd,
        "milp",
        lambda *a, **k: SimpleNamespace(
            success=True, status=0, message="Optimal", x=x_bad_poc
        ),
    )
    with pytest.raises(BessMilpInfeasibleError, match="POC envelope"):
        optimize_bess_dispatch(base_inp)

    # 3. Corrupted max_total_discharge_mwh (d=3.5 <= poc_limit=4.0, s_end=1.5, but max_total=3.0)
    x_bad_cap = np.zeros(bmd._VARS_PER_STEP, dtype=float)
    x_bad_cap[bmd._IDX_DISCHARGE] = 3.5
    x_bad_cap[bmd._IDX_SOC_END] = 1.5
    monkeypatch.setattr(
        bmd,
        "milp",
        lambda *a, **k: SimpleNamespace(
            success=True, status=0, message="Optimal", x=x_bad_cap
        ),
    )
    with pytest.raises(BessMilpInfeasibleError, match="max_total_discharge_mwh"):
        optimize_bess_dispatch(base_inp)


# =============================================================================
# 2. W1-H3-B02: Commercial BESS LP Exact Telescoping Energy Conservation
# =============================================================================


def test_w1_h3_b02_commercial_lp_telescoping_conservation_asymmetric_and_self_discharge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exact telescoping residual == 0 across asymmetric eta_c != eta_d, soc_delta != 0, and self_dis > 0."""
    # Case A: Asymmetric eta_c=0.80, eta_d=0.95, non-cyclic positive & negative soc_delta
    # Step 0 cheap wind charges battery; Step 1 moderate tariff; initial_soc != final_soc.
    res_pos_delta = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            wind_mw=np.array([10.0, 0.0], dtype=np.float64),
            tou_tariff_lkr_per_kwh=np.array([0.0, 0.0], dtype=np.float64),
            charge_cost_lkr_per_kwh=-1.0 if False else 0.0,
            commercial_load_mw=np.array([0.0, 10.0], dtype=np.float64),
            capacity_charge_lkr_per_mw_month=500_000.0,
            power_mw=10.0,
            energy_mwh=20.0,
            round_trip_efficiency=0.76,
            eta_charge=0.80,
            eta_discharge=0.95,
            soc_min_fraction=0.1,
            soc_max_fraction=0.9,
            initial_soc_fraction=0.2,
            enforce_cyclic_soc=False,
            self_discharge_fraction_per_hour=0.05,
        )
    )
    assert abs(res_pos_delta.energy_conservation_residual_mwh) <= 1e-9

    # Non-cyclic positive soc_delta (terminal SOC > initial SOC):
    # Step 0 wind charges to shave Step 1 peak load, leaving residual stored energy at end!
    res_end_higher = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            wind_mw=np.array([10.0, 0.0], dtype=np.float64),
            tou_tariff_lkr_per_kwh=np.array([0.0, 50.0], dtype=np.float64),
            charge_cost_lkr_per_kwh=0.0,
            poc_limit_mw=4.0,
            power_mw=10.0,
            energy_mwh=20.0,
            round_trip_efficiency=0.80,
            eta_charge=0.80,
            eta_discharge=1.00,
            soc_min_fraction=0.0,
            soc_max_fraction=1.0,
            initial_soc_fraction=0.1,
            enforce_cyclic_soc=False,
            self_discharge_fraction_per_hour=0.0,
        )
    )
    # In Step 0, wind=10, poc_limit=4 => must charge >= 6 MW (stores >= 4.8 MWh -> soc[1] >= 6.8).
    # In Step 1, wind=0, poc_limit=4 => can discharge at most 4 MW -> soc[2] >= 2.8 > soc[0]=2.0!
    assert res_end_higher.soc_mwh[-1] > res_end_higher.soc_mwh[0] + 0.5
    assert abs(res_end_higher.energy_conservation_residual_mwh) <= 1e-9

    res_neg_delta = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            wind_mw=np.array([0.0, 0.0], dtype=np.float64),
            tou_tariff_lkr_per_kwh=np.array([50.0, 60.0], dtype=np.float64),
            charge_cost_lkr_per_kwh=10.0,
            power_mw=10.0,
            energy_mwh=20.0,
            round_trip_efficiency=0.72,
            eta_charge=0.80,
            eta_discharge=0.90,
            soc_min_fraction=0.1,
            soc_max_fraction=0.9,
            initial_soc_fraction=0.8,
            enforce_cyclic_soc=False,
            self_discharge_fraction_per_hour=0.08,
        )
    )
    assert res_neg_delta.soc_mwh[-1] < res_neg_delta.soc_mwh[0]
    assert abs(res_neg_delta.energy_conservation_residual_mwh) <= 1e-9

    # Case B: Exact probe from W1-H3-B02 (wind=[10, 0], eta_c=0.80, eta_d=1.00,
    # initial_soc=0.5, cyclic=True, self_dis=0.10). Previously reported -3.375 MWh!
    res_self_dis = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            wind_mw=np.array([10.0, 0.0], dtype=np.float64),
            tou_tariff_lkr_per_kwh=np.array([0.0, 50.0], dtype=np.float64),
            charge_cost_lkr_per_kwh=0.0,
            power_mw=10.0,
            energy_mwh=20.0,
            round_trip_efficiency=0.80,
            eta_charge=0.80,
            eta_discharge=1.00,
            soc_min_fraction=0.0,
            soc_max_fraction=1.0,
            initial_soc_fraction=0.5,
            enforce_cyclic_soc=True,
            self_discharge_fraction_per_hour=0.10,
        )
    )
    assert res_self_dis.charged_mwh == pytest.approx(10.0, abs=1e-6)
    assert res_self_dis.discharged_mwh == pytest.approx(5.3, abs=1e-6)
    assert abs(res_self_dis.energy_conservation_residual_mwh) <= 1e-9

    # Case C: Symmetric abs(residual) > _SOLVER_TOL rejects BOTH negative and positive
    # corrupted solver solutions (previously negative residuals silently passed!).
    spec_corrupt = CommercialBessLpSpec(
        wind_mw=np.array([10.0, 0.0], dtype=np.float64),
        tou_tariff_lkr_per_kwh=np.array([0.0, 50.0], dtype=np.float64),
        power_mw=10.0,
        energy_mwh=20.0,
        round_trip_efficiency=0.80,
        eta_charge=0.80,
        eta_discharge=1.00,
        soc_min_fraction=0.0,
        soc_max_fraction=1.0,
        initial_soc_fraction=0.5,
        enforce_cyclic_soc=False,
    )
    # Vector layout: [p_chg(2), p_dis(2), soc(3)]
    # Negative residual corruption: charged=10.0, discharged=0.0, soc stays [10, 10, 10] -> residual = -10.0 MWh!
    neg_x = np.array([10.0, 0.0, 0.0, 0.0, 10.0, 10.0, 10.0], dtype=np.float64)
    monkeypatch.setattr(
        cblp,
        "linprog",
        lambda *a, **k: SimpleNamespace(
            success=True, status=0, message="Optimal", x=neg_x
        ),
    )
    with pytest.raises(ValueError, match="Energy conservation violated"):
        solve_commercial_bess_lp(spec_corrupt)

    # Positive residual corruption: charged=0.0, discharged=4.0, soc stays [10, 10, 10] -> residual = +5.0 MWh!
    pos_x = np.array([0.0, 0.0, 0.0, 4.0, 10.0, 10.0, 10.0], dtype=np.float64)
    monkeypatch.setattr(
        cblp,
        "linprog",
        lambda *a, **k: SimpleNamespace(
            success=True, status=0, message="Optimal", x=pos_x
        ),
    )
    with pytest.raises(ValueError, match="Energy conservation violated"):
        solve_commercial_bess_lp(spec_corrupt)


# =============================================================================
# 3. W1-H3-M01: Strict Integer Validation in bess_soc._resolve_soh
# =============================================================================


def test_w1_h3_m01_bess_soc_rejects_bool_and_fractional_years() -> None:
    """Rejects bool, np.bool_, and non-integer float keys and reference_year in bess_soc_state."""
    valid_grid = {
        "type": "bess",
        "energy_mwh": 10.0,
        "soh_curve": {1: 0.95, 2.0: 0.90, np.float64(3.0): 0.85},
        "min_soc": 0.1,
        "max_soc": 0.9,
    }
    st_yr1 = bess_soc_state(valid_grid, soc_fraction=0.5, reference_year=1)
    st_yr2 = bess_soc_state(valid_grid, soc_fraction=0.5, reference_year=2)
    assert st_yr1.soh_fraction == pytest.approx(0.95)
    assert st_yr2.soh_fraction == pytest.approx(0.90)

    for bad_key in (
        True,
        False,
        np.bool_(True),
        1.9,
        float("nan"),
        float("inf"),
        np.float32(2.5),
        np.float64(2.5),
        np.float32("nan"),
        np.float64("nan"),
    ):
        bad_grid = {
            "type": "bess",
            "energy_mwh": 10.0,
            "soh_curve": {bad_key: 0.90},
            "min_soc": 0.1,
            "max_soc": 0.9,
        }
        with pytest.raises(ValueError, match="non-integer year key"):
            bess_soc_state(bad_grid, soc_fraction=0.5)

    for bad_ref in (True, False, np.bool_(True), 1.0, 1.9, "1"):
        with pytest.raises(ValueError, match="reference_year must be an integer"):
            bess_soc_state(
                valid_grid,
                soc_fraction=0.5,
                reference_year=bad_ref,  # type: ignore[arg-type]
            )


# =============================================================================
# 4. W1-H3-M03: Strict Monotonic Finite Power Curve Knots in oem_parser
# =============================================================================


def test_w1_h3_m03_oem_parser_rejects_unsorted_duplicate_nonfinite_and_mismatched_knots() -> (
    None
):
    """_build_base_curve, interpolate_power_curve, and validate_power_curve_iec_compliance enforce strict knots."""
    valid_df = pd.DataFrame(
        {
            "wind_speed_ms": [0.0, 3.0, 8.0, 12.0, 25.0, 26.0],
            "power_kw": [0.0, 0.0, 2500.0, 6500.0, 6500.0, 0.0],
        }
    )
    iec = validate_power_curve_iec_compliance(
        valid_df, cut_in_ms=3.0, rated_power_kw=6500.0
    )
    assert iec["compliant"] is True
    interp = interpolate_power_curve(valid_df, np.array([0.0, 8.0, 12.0, 27.0]))
    assert interp[1] == pytest.approx(2500.0)
    assert interp[2] == pytest.approx(6500.0)

    valid_obj_df = pd.DataFrame(
        {
            "wind_speed_ms": pd.Series([0.0, 6.0, 12.0], dtype=object),
            "power_kw": pd.Series([0.0, 2000.0, 6500.0], dtype=object),
        }
    )
    assert validate_power_curve_iec_compliance(valid_obj_df)["monotonic_ok"] is True

    # Unsorted curve from W1-H3-M03 probe must raise ValueError (not falsely report monotonic_ok=True!)
    unsorted_df = pd.DataFrame(
        {
            "wind_speed_ms": [25.0, 0.0, 12.0, 6.0],
            "power_kw": [0.0, 0.0, 6500.0, 1000.0],
        }
    )
    duplicate_ws_df = pd.DataFrame(
        {
            "wind_speed_ms": [0.0, 6.0, 6.0, 12.0],
            "power_kw": [0.0, 1000.0, 1200.0, 6500.0],
        }
    )
    neg_ws_df = pd.DataFrame(
        {
            "wind_speed_ms": [-1.0, 0.0, 12.0],
            "power_kw": [0.0, 0.0, 6500.0],
        }
    )
    neg_pw_df = pd.DataFrame(
        {
            "wind_speed_ms": [0.0, 6.0, 12.0],
            "power_kw": [0.0, -5.0, 6500.0],
        }
    )
    bool_df = pd.DataFrame(
        {
            "wind_speed_ms": [False, True],
            "power_kw": [0.0, 100.0],
        }
    )
    obj_bool_df = pd.DataFrame(
        {
            "wind_speed_ms": pd.Series([0.0, True, 12.0], dtype=object),
            "power_kw": [0.0, 100.0, 6500.0],
        }
    )
    single_knot_df = pd.DataFrame({"wind_speed_ms": [5.0], "power_kw": [100.0]})

    for bad_df in (
        unsorted_df,
        duplicate_ws_df,
        neg_ws_df,
        neg_pw_df,
        bool_df,
        obj_bool_df,
        single_knot_df,
    ):
        with pytest.raises(ValueError):
            validate_power_curve_iec_compliance(bad_df)
        with pytest.raises(ValueError):
            interpolate_power_curve(bad_df, np.array([5.0, 10.0]))

    # _build_base_curve checks mismatched lengths, unsorted knots, bool/string, and thrust_curve interpolation
    valid_entry: dict[str, Any] = {
        "power_curve": {"ws": [0.0, 5.0, 12.0], "power": [0.0, 1000.0, 5000.0]},
        "thrust_curve": {"ws": [0.0, 12.0], "ct": [0.8, 0.3]},
    }
    built = _build_base_curve(valid_entry)
    assert "thrust_coefficient" in built.columns
    assert built["thrust_coefficient"].iloc[1] == pytest.approx(
        float(np.interp(5.0, [0.0, 12.0], [0.8, 0.3]))
    )

    for bad_pc in (
        {"ws": [0.0, 5.0], "power": [0.0, 100.0, 200.0]},
        {"ws": [5.0, 0.0], "power": [100.0, 0.0]},
        {"ws": [5.0, 5.0], "power": [100.0, 100.0]},
        {"ws": [0.0, float("nan")], "power": [0.0, 100.0]},
        {"ws": [0.0, 5.0], "power": [0.0, -1.0]},
        {"ws": "0,5", "power": [0.0, 100.0]},
        {"ws": [0.0, 5.0], "power": "0,100"},
        {"ws": [0.0, "bad"], "power": [0.0, 100.0]},
    ):
        with pytest.raises(ValueError):
            _build_base_curve({"power_curve": bad_pc})


# =============================================================================
# 5. W1-H3-M04: Strict Finite Non-Negative CAPEX in bess_synthetic_assessment
# =============================================================================


def test_w1_h3_m04_battery_capex_usd_rejects_bool_nonfinite_and_negative() -> None:
    """_battery_capex_usd validates both single-tech and multi-tech CAPEX branches strictly."""
    single_zero = {
        "generation": {"technologies": {"bess": {}}},
        "capex": {"usd_total": 0.0},
    }
    single_pos = {
        "generation": {"technologies": {"bess": {}}},
        "capex": {"usd_total": 12_500_000},
    }
    multi_pos = {
        "generation": {
            "technologies": {
                "wind": {"capex_usd": 50_000_000.0},
                "bess": {"capex_usd": 15_000_000.0},
            }
        }
    }
    assert _battery_capex_usd(single_zero, "bess") == 0.0
    assert _battery_capex_usd(single_pos, "bess") == 12_500_000.0
    assert _battery_capex_usd(multi_pos, "bess") == 15_000_000.0

    for bad_cost in (
        True,
        False,
        np.bool_(True),
        math.nan,
        math.inf,
        -math.inf,
        -0.01,
        -100.0,
        "1000",
        None,
    ):
        bad_single = {
            "generation": {"technologies": {"bess": {}}},
            "capex": {"usd_total": bad_cost},
        }
        with pytest.raises(ValueError):
            _battery_capex_usd(bad_single, "bess")

        bad_multi = {
            "generation": {
                "technologies": {
                    "wind": {"capex_usd": 50_000_000.0},
                    "bess": {"capex_usd": bad_cost},
                }
            }
        }
        with pytest.raises(ValueError):
            _battery_capex_usd(bad_multi, "bess")
