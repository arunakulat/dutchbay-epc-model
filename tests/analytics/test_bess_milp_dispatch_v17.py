"""Independent TEST-01 analytical oracle tests for BESS MILP dispatch (#3051)."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

import analytics.bess_milp_dispatch as bmd
from analytics.bess_milp_dispatch import (
    BessMilpDispatchInput,
    BessMilpInfeasibleError,
    BessMilpResult,
    BessMilpStep,
    evaluate_bess_milp_dispatch,
    optimize_bess_dispatch,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION
from analytics.storage_dispatch_contracts import ENERGY_TOLERANCE_MWH


def _base_kwargs(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "power_mw": 10.0,
        "energy_mwh": 20.0,
        "soh_fraction": 1.0,
        "charge_efficiency": 0.9,
        "discharge_efficiency": 0.9,
        "minimum_soc_fraction": 0.1,
        "maximum_soc_fraction": 0.9,
        "initial_soc_fraction": 0.1,
        "terminal_soc_mode": "at_least_initial",
        "step_hours": 1.0,
        "renewable_generation_mwh": (0.0, 0.0),
        "poc_limit_mw": (20.0, 20.0),
        "export_price_usd_per_mwh": (20.0, 200.0),
        "import_price_usd_per_mwh": (50.0, 300.0),
        "allow_grid_charging": True,
        "degradation_cost_usd_per_mwh": 5.0,
    }
    data.update(overrides)
    return data


def test_closed_form_two_step_tou_grid_arbitrage_oracle() -> None:
    """Profitable 2-step spread matches analytical profit; unprofitable does nothing."""
    eta_c = 0.9
    eta_d = 0.85
    p_imp = 50.0
    p_exp = 200.0
    c_deg = 5.0
    # Chargeable headroom from s_init=0.1*20=2 MWh up to s_max=0.9*20=18 MWh is 16 MWh stored.
    # Power cap in 1 h is 10 MWh AC => stores 10 * 0.9 = 9 MWh <= 16 MWh, so power cap binds!
    e_charge = 10.0
    expected_discharge = e_charge * eta_c * eta_d
    expected_profit = e_charge * (eta_c * eta_d * (p_exp - c_deg) - p_imp)
    assert expected_profit > 0.0

    res = optimize_bess_dispatch(
        BessMilpDispatchInput(
            **_base_kwargs(
                charge_efficiency=eta_c,
                discharge_efficiency=eta_d,
                export_price_usd_per_mwh=(10.0, p_exp),
                import_price_usd_per_mwh=(p_imp, 500.0),
                degradation_cost_usd_per_mwh=c_deg,
                terminal_soc_mode="equal_initial",
            )
        )
    )

    assert res.status == "OPTIMAL"
    assert res.total_grid_charged_mwh == pytest.approx(e_charge, abs=1e-6)
    assert res.total_discharged_mwh == pytest.approx(expected_discharge, abs=1e-6)
    assert res.total_net_revenue_usd == pytest.approx(expected_profit, abs=1e-6)
    assert res.simultaneous_charge_discharge_count == 0
    assert res.mass_balance_max_error_mwh <= ENERGY_TOLERANCE_MWH
    assert res.bankable is False
    assert res.release_authorized is False
    assert res.hold_union == HOLD_UNION
    assert res.non_reliance_notice == F5_NON_RELIANCE_NOTICE

    # Flip to unprofitable spread: eta_c * eta_d * (p_exp_low - c_deg) < p_imp
    p_exp_low = 60.0
    assert eta_c * eta_d * (p_exp_low - c_deg) < p_imp
    res_idle = optimize_bess_dispatch(
        BessMilpDispatchInput(
            **_base_kwargs(
                charge_efficiency=eta_c,
                discharge_efficiency=eta_d,
                export_price_usd_per_mwh=(10.0, p_exp_low),
                import_price_usd_per_mwh=(p_imp, 500.0),
                degradation_cost_usd_per_mwh=c_deg,
                terminal_soc_mode="equal_initial",
            )
        )
    )
    assert res_idle.total_grid_charged_mwh == pytest.approx(0.0, abs=1e-8)
    assert res_idle.total_discharged_mwh == pytest.approx(0.0, abs=1e-8)
    assert res_idle.total_net_revenue_usd == pytest.approx(0.0, abs=1e-8)


def test_closed_form_curtailment_capture_oracle() -> None:
    """Excess renewable above POC limit charges BESS and shifts energy to step 1."""
    eta_c = 0.9
    eta_d = 0.9
    c_deg = 2.0
    # Step 0: gen = 18 MWh, poc_limit = 10 MW (1h => 10 MWh cap). Excess = 8 MWh.
    # Power cap = 10 MW, usable SOC headroom = (0.9 - 0.1) * 20 = 16 MWh > 8 * 0.9.
    # So all 8 MWh excess charges BESS -> zero curtailment!
    res = optimize_bess_dispatch(
        BessMilpDispatchInput(
            **_base_kwargs(
                allow_grid_charging=False,
                charge_efficiency=eta_c,
                discharge_efficiency=eta_d,
                degradation_cost_usd_per_mwh=c_deg,
                renewable_generation_mwh=(18.0, 0.0),
                poc_limit_mw=(10.0, 10.0),
                export_price_usd_per_mwh=(40.0, 120.0),
                import_price_usd_per_mwh=(100.0, 100.0),
            )
        )
    )
    # Wait: check whether arbitrage on step 0 generation beyond excess happens:
    # 10 MWh exported at $40 vs stored at $40 -> 0.81*(120-2)=95.58 > 40!
    # So optimizer charges up to power_mw = 10 MWh in step 0 (8 excess + 2 shifted)!
    # Let's verify exact analytical split: c_ren[0] = 10.0, e_ren[0] = 8.0, u[0] = 0.0,
    # d[1] = 10.0 * 0.9 * 0.9 = 8.1 MWh!
    assert res.total_curtailed_mwh == pytest.approx(0.0, abs=1e-7)
    assert res.total_renewable_charged_mwh == pytest.approx(10.0, abs=1e-6)
    assert res.steps[0].renewable_to_poc_mwh == pytest.approx(8.0, abs=1e-6)
    assert res.total_discharged_mwh == pytest.approx(10.0 * eta_c * eta_d, abs=1e-6)
    baseline_no_bess_rev = 10.0 * 40.0
    expected_rev = 8.0 * 40.0 + (10.0 * eta_c * eta_d) * (120.0 - c_deg)
    assert res.total_net_revenue_usd == pytest.approx(expected_rev, abs=1e-6)
    assert res.total_net_revenue_usd > baseline_no_bess_rev


def test_negative_export_price_and_binary_exclusion_oracle() -> None:
    """Negative export price curtails instead of losing money; zero simultaneous C/D."""
    res = optimize_bess_dispatch(
        BessMilpDispatchInput(
            **_base_kwargs(
                allow_grid_charging=True,
                renewable_generation_mwh=(12.0, 5.0, 0.0),
                poc_limit_mw=(10.0, 10.0, 10.0),
                export_price_usd_per_mwh=(-50.0, -10.0, 150.0),
                import_price_usd_per_mwh=(100.0, 100.0, 200.0),
                degradation_cost_usd_per_mwh=0.0,
                terminal_soc_mode="free",
            )
        )
    )
    assert res.simultaneous_charge_discharge_count == 0
    for step in res.steps:
        assert not (
            (step.renewable_to_bess_mwh + step.grid_to_bess_mwh) > ENERGY_TOLERANCE_MWH
            and step.bess_to_poc_mwh > ENERGY_TOLERANCE_MWH
        )
    # In steps 0 and 1 (negative prices -50 and -10), zero direct export to POC.
    # Total renewable charged equals 10 / (eta_c * eta_d) to saturate step-2 10 MWh POC limit.
    assert res.steps[0].renewable_to_poc_mwh == pytest.approx(0.0, abs=1e-7)
    assert res.steps[1].renewable_to_poc_mwh == pytest.approx(0.0, abs=1e-7)
    assert res.total_renewable_charged_mwh == pytest.approx(
        10.0 / (0.9 * 0.9), abs=1e-6
    )
    assert res.total_curtailed_mwh == pytest.approx(17.0 - 10.0 / (0.9 * 0.9), abs=1e-6)
    assert res.total_net_revenue_usd == pytest.approx(1500.0, abs=1e-6)

    # Single negative-price generation step uniquely charges 10 MWh and curtails 2 MWh.
    res_unique = optimize_bess_dispatch(
        BessMilpDispatchInput(
            **_base_kwargs(
                allow_grid_charging=False,
                renewable_generation_mwh=(12.0, 0.0),
                poc_limit_mw=(10.0, 10.0),
                export_price_usd_per_mwh=(-50.0, 150.0),
                import_price_usd_per_mwh=(100.0, 200.0),
                degradation_cost_usd_per_mwh=0.0,
                terminal_soc_mode="free",
            )
        )
    )
    assert res_unique.steps[0].renewable_to_poc_mwh == pytest.approx(0.0, abs=1e-7)
    assert res_unique.steps[0].renewable_to_bess_mwh == pytest.approx(10.0, abs=1e-6)
    assert res_unique.steps[0].curtailed_mwh == pytest.approx(2.0, abs=1e-6)


def test_soc_floor_and_ancillary_reserve_backing_and_quarter_hour() -> None:
    """min_soc_floor_by_step prevents draining; reserve respects energy backing & dt."""
    dt = 0.25
    eta_d = 0.8
    # Usable = 20 MWh, s_min = 0.1 * 20 = 2.0 MWh, s_init = 0.5 * 20 = 10.0 MWh.
    # Step 0 floor = 0.45 -> s_end[0] >= 9.0 MWh (max discharge in step 0 <= (10-9)*0.8 = 0.8 MWh).
    # In step 1 with reserve price = $100/(MW*h):
    # Energy backing: r[1] <= (s_start[1] - s_min) * eta_d / dt.
    # Also r[1] <= min(ancillary_reserve_cap_mw[1], P_max).
    res = optimize_bess_dispatch(
        BessMilpDispatchInput(
            **_base_kwargs(
                power_mw=10.0,
                energy_mwh=20.0,
                discharge_efficiency=eta_d,
                initial_soc_fraction=0.5,
                terminal_soc_mode="free",
                step_hours=dt,
                allow_grid_charging=False,
                renewable_generation_mwh=(0.0, 0.0),
                poc_limit_mw=(20.0, 20.0),
                export_price_usd_per_mwh=(10.0, 0.0),
                import_price_usd_per_mwh=(50.0, 50.0),
                degradation_cost_usd_per_mwh=0.0,
                min_soc_floor_by_step=(0.45, 0.45),
                ancillary_price_usd_per_mw_h=(0.0, 100.0),
                ancillary_reserve_cap_mw=(0.0, 8.0),
            )
        )
    )
    assert res.steps[0].soc_end_mwh >= 0.45 * 20.0 - ENERGY_TOLERANCE_MWH
    assert res.steps[1].soc_end_mwh >= 0.45 * 20.0 - ENERGY_TOLERANCE_MWH
    # In step 1: power cap = 8.0 MW <= P_max=10 MW; energy backing at s_start >= 9 MWh is
    # (9 - 2)*0.8/0.25 = 22.4 MW > 8 MW, so cap 8.0 MW binds!
    assert res.steps[1].ancillary_reserve_mw == pytest.approx(8.0, abs=1e-6)
    assert res.total_ancillary_revenue_usd == pytest.approx(8.0 * 100.0 * dt, abs=1e-6)

    # Now constrain energy backing tightly: s_init = 0.15 => s_init - s_min = 1.0 MWh.
    # For dt = 0.5, eta_d = 0.8 => max reserve = 1.0 * 0.8 / 0.5 = 1.6 MW < cap 8.0 MW!
    res_energy_bound = optimize_bess_dispatch(
        BessMilpDispatchInput(
            **_base_kwargs(
                power_mw=10.0,
                energy_mwh=20.0,
                discharge_efficiency=eta_d,
                initial_soc_fraction=0.15,
                terminal_soc_mode="at_least_initial",
                step_hours=0.5,
                allow_grid_charging=False,
                renewable_generation_mwh=(0.0,),
                poc_limit_mw=(20.0,),
                export_price_usd_per_mwh=(0.0,),
                import_price_usd_per_mwh=(50.0,),
                ancillary_price_usd_per_mw_h=(100.0,),
                ancillary_reserve_cap_mw=None,
            )
        )
    )
    assert res_energy_bound.steps[0].ancillary_reserve_mw == pytest.approx(
        1.0 * eta_d / 0.5, abs=1e-6
    )


def test_throughput_cap_soh_responsiveness_and_determinism() -> None:
    """max_total_discharge_mwh and soh_fraction bind dispatch; output is bit-identical."""
    inp_full = BessMilpDispatchInput(
        **_base_kwargs(
            initial_soc_fraction=0.9,
            terminal_soc_mode="free",
            allow_grid_charging=False,
            renewable_generation_mwh=(0.0, 0.0, 0.0),
            poc_limit_mw=(20.0, 20.0, 20.0),
            export_price_usd_per_mwh=(100.0, 100.0, 100.0),
            import_price_usd_per_mwh=(200.0, 200.0, 200.0),
            soh_fraction=1.0,
        )
    )
    inp_half_soh = BessMilpDispatchInput(
        **_base_kwargs(
            initial_soc_fraction=0.9,
            terminal_soc_mode="free",
            allow_grid_charging=False,
            renewable_generation_mwh=(0.0, 0.0, 0.0),
            poc_limit_mw=(20.0, 20.0, 20.0),
            export_price_usd_per_mwh=(100.0, 100.0, 100.0),
            import_price_usd_per_mwh=(200.0, 200.0, 200.0),
            soh_fraction=0.5,
        )
    )
    inp_capped = BessMilpDispatchInput(
        **_base_kwargs(
            initial_soc_fraction=0.9,
            terminal_soc_mode="free",
            allow_grid_charging=False,
            renewable_generation_mwh=(0.0, 0.0, 0.0),
            poc_limit_mw=(20.0, 20.0, 20.0),
            export_price_usd_per_mwh=(100.0, 100.0, 100.0),
            import_price_usd_per_mwh=(200.0, 200.0, 200.0),
            max_total_discharge_mwh=5.0,
        )
    )

    res_full_a = optimize_bess_dispatch(inp_full)
    res_full_b = optimize_bess_dispatch(inp_full)
    res_half = optimize_bess_dispatch(inp_half_soh)
    res_capped = optimize_bess_dispatch(inp_capped)

    assert res_full_a.model_dump_json() == res_full_b.model_dump_json()
    assert res_half.total_discharged_mwh == pytest.approx(
        0.5 * res_full_a.total_discharged_mwh, abs=1e-6
    )
    assert res_capped.total_discharged_mwh == pytest.approx(5.0, abs=1e-6)
    expected_efc = (res_full_a.total_discharged_mwh / 0.9) / 20.0
    assert res_full_a.equivalent_full_cycles == pytest.approx(expected_efc, abs=1e-6)


def test_infeasible_and_solver_error_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Infeasible SOC jumps, impossible terminal SOC, and solver failures fail closed."""
    with pytest.raises(BessMilpInfeasibleError):
        optimize_bess_dispatch(
            BessMilpDispatchInput(
                **_base_kwargs(
                    initial_soc_fraction=0.1,
                    allow_grid_charging=False,
                    renewable_generation_mwh=(0.0, 0.0),
                    min_soc_floor_by_step=(0.8, 0.8),
                )
            )
        )

    with pytest.raises(BessMilpInfeasibleError, match="equal_initial"):
        optimize_bess_dispatch(
            BessMilpDispatchInput(
                **_base_kwargs(
                    initial_soc_fraction=0.2,
                    terminal_soc_mode="equal_initial",
                    renewable_generation_mwh=(10.0, 0.0),
                    min_soc_floor_by_step=(0.2, 0.5),
                )
            )
        )

    monkeypatch.setattr(
        bmd,
        "milp",
        lambda *args, **kwargs: SimpleNamespace(
            success=False, status=2, message="mock infeasible", x=None
        ),
    )
    with pytest.raises(BessMilpInfeasibleError, match="mock infeasible"):
        optimize_bess_dispatch(BessMilpDispatchInput(**_base_kwargs()))


def test_post_solve_mass_balance_violation_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Corrupted solver vector violating mass balance triggers BessMilpInfeasibleError."""
    bad_x = np.zeros(2 * bmd._VARS_PER_STEP, dtype=float)
    # Perturb soc_end[0] far from initial_soc without charge/discharge
    bad_x[bmd._IDX_SOC_END] = 15.0
    monkeypatch.setattr(
        bmd,
        "milp",
        lambda *args, **kwargs: SimpleNamespace(
            success=True, status=0, message="Optimal", x=bad_x
        ),
    )
    with pytest.raises(BessMilpInfeasibleError, match="mass-balance"):
        optimize_bess_dispatch(BessMilpDispatchInput(**_base_kwargs()))


def test_hostile_input_validation_and_hold_fail_closed() -> None:
    """Rejects bools, NaNs, Inf, mismatched lengths, invalid bounds, and HOLD overrides."""
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(power_mw=True))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(allow_grid_charging=1))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(power_mw=math.nan))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(energy_mwh=math.inf))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(max_total_discharge_mwh=False))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(renewable_generation_mwh=()))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(renewable_generation_mwh="10"))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(renewable_generation_mwh=(False, 0.0)))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(poc_limit_mw=(10.0,)))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(ancillary_price_usd_per_mw_h=(1.0,)))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(min_soc_floor_by_step=(0.05, 0.5)))
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(
            **_base_kwargs(minimum_soc_fraction=0.5, maximum_soc_fraction=0.5)
        )
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(
            **_base_kwargs(minimum_soc_fraction=0.2, initial_soc_fraction=0.1)
        )
    with pytest.raises(ValidationError):
        BessMilpDispatchInput(**_base_kwargs(unexpected_extra=123))

    step = BessMilpStep(
        step_index=0,
        renewable_to_poc_mwh=0.0,
        renewable_to_bess_mwh=0.0,
        grid_to_bess_mwh=0.0,
        bess_to_poc_mwh=0.0,
        curtailed_mwh=0.0,
        ancillary_reserve_mw=0.0,
        soc_start_mwh=2.0,
        soc_end_mwh=2.0,
        charging_mode=False,
        net_revenue_usd=0.0,
    )
    result_kwargs: dict[str, Any] = {
        "steps": (step,),
        "total_net_revenue_usd": 0.0,
        "total_export_revenue_usd": 0.0,
        "total_grid_import_cost_usd": 0.0,
        "total_ancillary_revenue_usd": 0.0,
        "total_degradation_cost_usd": 0.0,
        "total_renewable_charged_mwh": 0.0,
        "total_grid_charged_mwh": 0.0,
        "total_discharged_mwh": 0.0,
        "total_curtailed_mwh": 0.0,
        "equivalent_full_cycles": 0.0,
        "mass_balance_max_error_mwh": 0.0,
        "simultaneous_charge_discharge_count": 0,
    }
    with pytest.raises(ValidationError, match="Active HOLD"):
        BessMilpResult(**result_kwargs, bankable=True)
    with pytest.raises(ValidationError, match="Active HOLD"):
        BessMilpResult(**result_kwargs, release_authorized=True)
    with pytest.raises(ValidationError, match="HOLD_UNION"):
        BessMilpResult(**result_kwargs, hold_union=("other",))
    with pytest.raises(ValidationError, match="F5_NON_RELIANCE_NOTICE"):
        BessMilpResult(**result_kwargs, non_reliance_notice="released for lenders")
    with pytest.raises(ValidationError, match="simultaneous"):
        BessMilpResult(**{**result_kwargs, "simultaneous_charge_discharge_count": 1})


def test_evaluate_bess_milp_dispatch_default_off_contract() -> None:
    """evaluate_bess_milp_dispatch is inert when absent or disabled and strict otherwise."""
    assert evaluate_bess_milp_dispatch({}) is None
    assert (
        evaluate_bess_milp_dispatch({"bess_milp_dispatch": {"enabled": False}}) is None
    )

    with pytest.raises(ValueError, match="mapping"):
        evaluate_bess_milp_dispatch({"bess_milp_dispatch": "invalid"})
    with pytest.raises(ValueError, match="unknown"):
        evaluate_bess_milp_dispatch(
            {"bess_milp_dispatch": {"enabled": False, "extra": 1}}
        )
    with pytest.raises(ValueError, match="explicit boolean"):
        evaluate_bess_milp_dispatch({"bess_milp_dispatch": {"enabled": 1}})
    with pytest.raises(ValueError, match="inputs is required"):
        evaluate_bess_milp_dispatch({"bess_milp_dispatch": {"enabled": True}})

    res = evaluate_bess_milp_dispatch(
        {"bess_milp_dispatch": {"enabled": True, "inputs": _base_kwargs()}}
    )
    assert res is not None
    assert res.status == "OPTIMAL"
    assert res.total_net_revenue_usd > 0.0
