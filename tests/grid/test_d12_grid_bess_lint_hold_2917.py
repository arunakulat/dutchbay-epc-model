"""Regression and TEST-01 suite for D-12 (#2917): grid f_hz, OpenDSS lint, BESS LP stamps, gateway lint, and HOLD absence."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from analytics import evaluation_v14
from analytics.evaluation_v14 import deep_merge_config, evaluate_with_overrides
from analytics.grid import evaluate_grid as evaluate_grid_mod
from analytics.grid import reactive_screen, short_circuit
from analytics.grid.screening_defaults import SCREENING_DEFAULTS
from analytics.pipeline_v14_enhanced import run_v14_pipeline
from analytics.run_identity import HOLD_UNION
from analytics.scenario_loader import load_scenario_config
from analytics.wind.commercial_bess_lp import (
    CommercialBessLpResult,
    CommercialBessLpSpec,
    solve_commercial_bess_lp,
)
from tests.grid.test_opendss_base_frequency_2761 import (
    _circuits_omitting_frequency_and_base,
    _circuits_without_a_base_frequency,
)
from tests.grid.test_opendss_base_frequency_2761 import (
    test_no_other_circuit_in_the_repository_has_the_fault as _check_repo_circuits,
)
from tests.lint.test_contracts_gateway_imports import (
    _collect_private_gateway_imports_from_source,
    _scan_private_gateway_imports,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LENDER_SCENARIO = REPO_ROOT / "scenarios" / "dutchbay_lendercase_2025Q4.yaml"


def _base_reactive_grid(**extra: Any) -> dict[str, Any]:
    grid: dict[str, Any] = {
        "poc": {"nominal_kv": 33.0, "plant_rated_mva": 100.0},
        "gridcode": {"pf_range": [-0.95, 0.95], "voltage_window_pu": [0.9, 1.1]},
        "resources": [
            {
                "name": "wind_aggregate",
                "rated_mva": 100.0,
                "reactive_capability": {"min_q_mvar": -50.0, "max_q_mvar": 50.0},
            }
        ],
    }
    grid.update(extra)
    return grid


@pytest.mark.parametrize(
    "bad_freq",
    [0.0, -50.0, float("nan"), float("inf"), float("-inf"), True, False, "60"],
)
def test_short_circuit_and_reactive_screen_refuse_hostile_frequency(
    bad_freq: Any,
) -> None:
    with pytest.raises(ValueError, match="nominal_frequency_hz"):
        short_circuit.screen_grid_strength(
            poc_voltage_kv=220.0,
            source_fault_level_mva=900.0,
            source_rx=0.083,
            connection_r_ohm=1.8,
            connection_x_ohm=14.1,
            plant_rating_mva=147.0,
            nominal_frequency_hz=bad_freq,
            use_pandapower=False,
        )

    with pytest.raises(ValueError, match="nominal_frequency_hz"):
        reactive_screen.screen_reactive_capability(
            _base_reactive_grid(nominal_frequency_hz=bad_freq),
            use_pandapower=False,
        )

    with pytest.raises(ValueError, match="frequency_hz"):
        reactive_screen.screen_reactive_capability(
            _base_reactive_grid(frequency_hz=bad_freq),
            use_pandapower=False,
        )


@pytest.mark.grid
def test_pandapower_f_hz_60hz_and_50hz_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    pp = pytest.importorskip("pandapower")

    # 50 Hz default matches explicit 50.0 Hz byte-for-byte.
    default_scr = short_circuit.screen_grid_strength(
        poc_voltage_kv=220.0,
        source_fault_level_mva=900.0,
        source_rx=0.083,
        connection_r_ohm=1.8,
        connection_x_ohm=14.1,
        plant_rating_mva=147.0,
        use_pandapower=True,
    )
    explicit_50_scr = short_circuit.screen_grid_strength(
        poc_voltage_kv=220.0,
        source_fault_level_mva=900.0,
        source_rx=0.083,
        connection_r_ohm=1.8,
        connection_x_ohm=14.1,
        plant_rating_mva=147.0,
        nominal_frequency_hz=SCREENING_DEFAULTS["nominal_frequency_hz"],
        use_pandapower=True,
    )
    assert default_scr == explicit_50_scr

    # Direct in-process check that short_circuit passes f_hz=60.0 to create_empty_network.
    seen_f_hz: list[float] = []
    orig_create = pp.create_empty_network

    def spy_create_empty_network(*args: Any, **kwargs: Any) -> Any:
        net = orig_create(*args, **kwargs)
        seen_f_hz.append(float(net.f_hz))
        return net

    monkeypatch.setattr(pp, "create_empty_network", spy_create_empty_network)
    short_circuit._pandapower_fault_level_mva(
        pp,
        poc_voltage_kv=220.0,
        source_fault_level_mva=900.0,
        source_rx=0.083,
        connection_r_ohm=1.8,
        connection_x_ohm=14.1,
        plant_rating_mva=147.0,
        case="min",
        f_hz=60.0,
    )
    assert seen_f_hz == [60.0]

    # Reactive screen builds networks with explicit f_hz=60.0 vs 50.0, and shunt charging
    # scales with 2 * pi * f_hz * C when line capacitance is present.
    net_50, _, _ = reactive_screen._build_network(
        pp,
        poc_kv=132.0,
        p_mw=50.0,
        q_mvar_total=0.0,
        grid_v_pu=1.0,
        poc_transformer=None,
        collector=None,
        f_hz=50.0,
    )
    net_60, _, _ = reactive_screen._build_network(
        pp,
        poc_kv=132.0,
        p_mw=50.0,
        q_mvar_total=0.0,
        grid_v_pu=1.0,
        poc_transformer=None,
        collector=None,
        f_hz=60.0,
    )
    assert net_50.f_hz == 50.0
    assert net_60.f_hz == 60.0

    # Demonstrate pandapower susceptance responsiveness to f_hz (60 Hz / 50 Hz = 1.2).
    net_50.line.loc[0, "c_nf_per_km"] = 5000.0
    net_60.line.loc[0, "c_nf_per_km"] = 5000.0
    pp.runpp(net_50, calculate_voltage_angles=True, init="flat", numba=False)
    pp.runpp(net_60, calculate_voltage_angles=True, init="flat", numba=False)
    q50 = float(net_50.res_line.at[0, "q_from_mvar"])
    q60 = float(net_60.res_line.at[0, "q_from_mvar"])
    assert not math.isclose(q60, q50, rel_tol=1e-6, abs_tol=1e-9)

    # evaluate_grid forwards nominal_frequency_hz from the grid config block.
    captured: dict[str, float | None] = {}

    def fake_strength(**kwargs: Any) -> Any:
        captured["nominal_frequency_hz"] = kwargs.get("nominal_frequency_hz")
        return default_scr

    monkeypatch.setattr(evaluate_grid_mod, "screen_grid_strength", fake_strength)
    evaluate_grid_mod.evaluate_grid(
        {
            "grid": {
                **_base_reactive_grid(nominal_frequency_hz=60.0),
                "study_enabled": True,
                "poc_voltage_kv": 33.0,
                "source_fault_level_mva": 900.0,
                "source_rx": 0.083,
                "connection_r_ohm": 0.6,
                "connection_x_ohm": 6.0,
                "plant_rating_mva": 100.0,
            }
        },
        use_pandapower=False,
        run_reactive=False,
    )
    assert captured["nominal_frequency_hz"] == 60.0


def test_opendss_2761_lint_rejects_missing_both_and_passes_repo() -> None:
    missing_both = (
        f"New {'Circuit.demo'} bus1=src basekv=33\nNew Line.l1 bus1=src bus2=poc"
    )
    with_default = f"Set DefaultBaseFrequency=50\n{missing_both}"
    with_freq = (
        f"New {'Circuit.demo'} bus1=src basekv=33 frequency=50\n"
        "New Line.l1 bus1=src bus2=poc"
    )

    assert _circuits_without_a_base_frequency(missing_both) == ["Circuit.demo"]
    assert _circuits_without_a_base_frequency(with_default) == []
    assert _circuits_omitting_frequency_and_base(missing_both) == ["Circuit.demo"]
    assert _circuits_omitting_frequency_and_base(with_default) == []
    assert _circuits_omitting_frequency_and_base(with_freq) == []
    _check_repo_circuits()


def test_commercial_bess_lp_carries_non_reliance_and_hold_union() -> None:
    spec = CommercialBessLpSpec(
        wind_mw=np.array([4.0, 5.0, 2.0, 1.0]),
        tou_tariff_lkr_per_kwh=np.array([20.0, 20.0, 45.8, 45.8]),
        charge_cost_lkr_per_kwh=20.0,
        power_mw=2.0,
        energy_mwh=8.0,
        round_trip_efficiency=0.85,
        enforce_cyclic_soc=True,
    )
    res = solve_commercial_bess_lp(spec)
    assert res.bankable is False
    assert res.lender_reliance_granted is False
    assert res.screening_only is True
    assert res.hold_union == HOLD_UNION

    base_fields: dict[str, Any] = {
        "p_charge_mw": res.p_charge_mw,
        "p_discharge_mw": res.p_discharge_mw,
        "soc_mwh": res.soc_mwh,
        "net_commercial_value_lkr": res.net_commercial_value_lkr,
        "discharge_revenue_lkr": res.discharge_revenue_lkr,
        "charge_cost_lkr": res.charge_cost_lkr,
        "capacity_credit_lkr": res.capacity_credit_lkr,
        "degradation_cost_lkr": res.degradation_cost_lkr,
        "standby_cost_lkr": res.standby_cost_lkr,
        "charged_mwh": res.charged_mwh,
        "discharged_mwh": res.discharged_mwh,
        "usable_energy_mwh": res.usable_energy_mwh,
        "baseline_peak_mw": res.baseline_peak_mw,
        "optimized_peak_mw": res.optimized_peak_mw,
        "energy_conservation_residual_mwh": res.energy_conservation_residual_mwh,
        "max_simultaneous_mw": res.max_simultaneous_mw,
        "solver_mode": res.solver_mode,
    }
    for bad_kwargs in (
        {"bankable": True},
        {"lender_reliance_granted": True},
        {"screening_only": False},
        {"hold_union": ()},
        {"hold_union": ("#1110",)},
    ):
        with pytest.raises(ValueError):
            CommercialBessLpResult(**(base_fields | bad_kwargs))


def test_gateway_lint_and_public_deep_merge_config() -> None:
    assert "deep_merge_config" in evaluation_v14.__all__
    base = {"tax": {"corporate_tax_rate": 0.30}, "project": {"name": "base"}}
    merged = deep_merge_config(base, {"tax": {"corporate_tax_rate": 0.25}})
    assert merged["tax"]["corporate_tax_rate"] == 0.25
    assert merged["project"] is not base["project"]

    bad_func = (
        "def run():\n"
        "    from analytics.evaluation_v14 import _deep_merge_config\n"
        "    return _deep_merge_config({}, {})\n"
    )
    assert _collect_private_gateway_imports_from_source(bad_func) == [
        "_deep_merge_config"
    ]
    assert _scan_private_gateway_imports() == {}


def test_default_lender_run_has_zero_opt_in_hold_gated_payloads() -> None:
    cfg = load_scenario_config(str(LENDER_SCENARIO))
    pipeline_res = run_v14_pipeline(config=cfg, validation_mode="strict")
    gateway_res = evaluate_with_overrides(
        config_path=str(LENDER_SCENARIO), return_full_result=True
    )

    for res in (pipeline_res, gateway_res):
        assert res["hold_union"] == HOLD_UNION
        assert res["report_go"] is False
        sr = res["scenario_result"]
        assert tuple(sr["hold_union"]) == HOLD_UNION
        assert sr["report_go"] is False

        # Opt-in HOLD-gated / advisory / screening-only blocks must be absent on default runs.
        for opt_in_key in (
            "carbon_credits",
            "simses",
            "bess_project_economics",
            "epc_margin",
            "ann_c_synthetic_receipt",
            "advisory",
            "screening_only",
        ):
            assert opt_in_key not in res
            assert opt_in_key not in sr
            assert opt_in_key not in sr["metadata"]

        assert "ann_c_synthetic_trials" not in sr["metadata"]
        assert "ann_c_synthetic_only" not in sr["metadata"]
        for kpi_key in res["kpis"]:
            assert not kpi_key.startswith(
                ("carbon_", "simses_", "advisory_", "screening_only")
            )
