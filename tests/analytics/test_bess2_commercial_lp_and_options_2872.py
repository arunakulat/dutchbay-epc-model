"""Independent TEST-01 suite for BESS-2 (#2872): waked-2032 options runner & HiGHS LP."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from analytics.scenario_loader import load_scenario_config
from analytics.wind import wind_bess_options as wbo
from analytics.wind import wind_bess_options_runner as wbo_runner
from analytics.wind.commercial_bess_lp import (
    CommercialBessLpSpec,
    solve_commercial_bess_lp,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _synthetic_wind_and_tou(hours: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    rng = np.random.default_rng(2872)
    t = np.arange(hours)
    hod = t % 24
    # Synthetic coastal wind diurnal wave + noise in [0, 9.5] MW.
    wind = np.clip(
        4.5
        + 2.5 * np.sin(2.0 * np.pi * (hod - 9) / 24.0)
        + 1.5 * rng.standard_normal(hours),
        0.0,
        9.5,
    )
    # CEB 18:30-22:30 SLST approximated by UTC 13..16 (4 peak hours/day).
    tou = np.where((hod >= 13) & (hod <= 16), 45.8, 20.0)
    stamps = [f"20260101{h:02d}" for h in hod]
    return wind, tou, stamps


def test_full_year_8760_energy_conservation_and_no_phantom_arbitrage() -> None:
    wind, tou, _ = _synthetic_wind_and_tou(8760)
    spec = CommercialBessLpSpec(
        wind_mw=wind,
        tou_tariff_lkr_per_kwh=tou,
        power_mw=5.0,
        energy_mwh=20.0,
        round_trip_efficiency=0.85,
        charge_cost_lkr_per_kwh=20.0,
        capacity_charge_lkr_per_mw_month=1_500_000.0,
        availability_factor=0.98,
        soh_fraction=0.90,
        standby_load_kw=120.0,
        standby_tariff_lkr_per_kwh=22.0,
        cycle_degradation_cost_lkr_per_mwh=500.0,
        enforce_cyclic_soc=True,
    )
    res = wbo.dispatch_commercial_lp(spec)
    assert res.usable_energy_mwh == pytest.approx(18.0)
    # Same-hour arbitrage (45.8 * 0.85 = 38.93 > 20.0) must trigger MILP complementarity.
    assert res.solver_mode == "highs_milp"
    assert res.max_simultaneous_mw < 1e-6
    soc_delta = float(res.soc_mwh[-1] - res.soc_mwh[0])
    assert soc_delta >= -1e-6
    assert (res.discharged_mwh / 0.85) + soc_delta <= res.charged_mwh + 1e-6
    assert float(np.min(res.soc_mwh)) >= -1e-6
    assert float(np.max(res.soc_mwh)) <= 18.0 + 1e-6
    assert np.all(res.p_charge_mw <= np.minimum(5.0, wind) + 1e-6)
    assert np.all(res.p_discharge_mw <= 5.0 + 1e-6)
    expected_cap = 1_500_000.0 * 5.0 * 12.0 * 0.98 * 0.90
    assert res.capacity_credit_lkr == pytest.approx(expected_cap)
    assert res.standby_cost_lkr == pytest.approx(120.0 * 8760.0 * 22.0)
    assert res.net_commercial_value_lkr == pytest.approx(
        res.discharge_revenue_lkr
        - res.charge_cost_lkr
        + res.capacity_credit_lkr
        - res.degradation_cost_lkr
        - res.standby_cost_lkr
    )


def test_pure_lp_path_when_no_same_hour_arbitrage_margin() -> None:
    # Single-bus net pricing (charge_cost == tou_tariff) guarantees pure LP with 0 overlap.
    wind, tou, _ = _synthetic_wind_and_tou(72)
    spec = CommercialBessLpSpec(
        wind_mw=wind,
        tou_tariff_lkr_per_kwh=tou,
        charge_cost_lkr_per_kwh=tou,
        power_mw=4.0,
        energy_mwh=16.0,
        round_trip_efficiency=0.85,
        enforce_cyclic_soc=True,
    )
    res = solve_commercial_bess_lp(spec)
    assert res.solver_mode == "highs_lp"
    assert res.max_simultaneous_mw < 1e-6
    assert (res.discharged_mwh / 0.85) + float(
        res.soc_mwh[-1] - res.soc_mwh[0]
    ) <= res.charged_mwh + 1e-6


def test_lp_dominates_greedy_heuristic_and_shaves_commercial_peak() -> None:
    # 2-day (48 h) synthetic comparison where greedy dispatch charges only outside peak
    # and ignores the commercial demand spike.
    wind, tou, stamps = _synthetic_wind_and_tou(48)
    # Build matching UTC timestamps spanning 2 calendar days under one year.
    day_stamps = [f"202601{1 + (i // 24):02d}{i % 24:02d}" for i in range(48)]
    assert len(stamps) == len(day_stamps)
    rte = 0.85
    p_mw = 4.0
    e_mwh = 16.0

    greedy = wbo.dispatch(
        wind,
        day_stamps,
        power_mw=[p_mw],
        energy_mwh=[e_mwh],
        round_trip_efficiency=rte,
        window_utc_hours=[13, 14, 15, 16],
        export_cap_mw=None,
    )
    greedy_net_lkr = (
        float(greedy.delivered_mwh[0]) * 45.8 * 1000.0
        - float(greedy.charged_mwh[0]) * 20.0 * 1000.0
    )

    lp_res = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            wind_mw=wind,
            tou_tariff_lkr_per_kwh=tou,
            charge_cost_lkr_per_kwh=20.0,
            power_mw=p_mw,
            energy_mwh=e_mwh,
            round_trip_efficiency=rte,
            enforce_cyclic_soc=False,
        )
    )
    assert lp_res.max_simultaneous_mw < 1e-6
    assert lp_res.net_commercial_value_lkr >= greedy_net_lkr - 1e-6

    # Peak-shaving mode strictly reduces billed peak demand and creates positive savings.
    load = np.full(48, 3.0)
    load[13:17] = 10.0  # Evening commercial peak
    load[37:41] = 10.0
    wind_flat = np.full(48, 3.0)
    peak_res = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            wind_mw=wind_flat,
            tou_tariff_lkr_per_kwh=tou,
            charge_cost_lkr_per_kwh=20.0,
            commercial_load_mw=load,
            capacity_charge_lkr_per_mw_month=5_000_000.0,
            power_mw=p_mw,
            energy_mwh=e_mwh,
            round_trip_efficiency=rte,
            billing_months=1.0,
            enforce_cyclic_soc=True,
        )
    )
    assert peak_res.baseline_peak_mw == pytest.approx(7.0)
    assert peak_res.optimized_peak_mw is not None
    assert peak_res.optimized_peak_mw < peak_res.baseline_peak_mw
    assert peak_res.capacity_credit_lkr > 0.0
    assert peak_res.max_simultaneous_mw < 1e-6


def test_responsiveness_monotonicity_and_poc_limit_and_asymmetric_eta() -> None:
    wind, tou, _ = _synthetic_wind_and_tou(72)
    base_kw: dict[str, Any] = {
        "wind_mw": wind,
        "tou_tariff_lkr_per_kwh": tou,
        "charge_cost_lkr_per_kwh": 20.0,
        "power_mw": 4.0,
        "energy_mwh": 16.0,
        "round_trip_efficiency": 0.81,
        "eta_charge": 0.90,
        "eta_discharge": 0.90,
        "capacity_charge_lkr_per_mw_month": 1_000_000.0,
        "soh_fraction": 0.85,
        "standby_load_kw": 50.0,
        "standby_tariff_lkr_per_kwh": 20.0,
        "poc_limit_mw": 10.0,
        "self_discharge_fraction_per_hour": 0.001,
    }
    r_base = solve_commercial_bess_lp(CommercialBessLpSpec(**base_kw))
    assert np.all(wind - r_base.p_charge_mw + r_base.p_discharge_mw <= 10.0 + 1e-6)
    assert (r_base.discharged_mwh / 0.81) + float(
        r_base.soc_mwh[-1] - r_base.soc_mwh[0]
    ) <= r_base.charged_mwh + 1e-6

    r_cap = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            **(base_kw | {"capacity_charge_lkr_per_mw_month": 2_000_000.0})
        )
    )
    assert r_cap.net_commercial_value_lkr > r_base.net_commercial_value_lkr

    tou_hi = np.where(tou > 30.0, 60.0, 20.0)
    r_spread = solve_commercial_bess_lp(
        CommercialBessLpSpec(**(base_kw | {"tou_tariff_lkr_per_kwh": tou_hi}))
    )
    assert r_spread.net_commercial_value_lkr > r_base.net_commercial_value_lkr

    r_soh = solve_commercial_bess_lp(
        CommercialBessLpSpec(**(base_kw | {"soh_fraction": 1.0}))
    )
    assert r_soh.net_commercial_value_lkr > r_base.net_commercial_value_lkr

    r_standby = solve_commercial_bess_lp(
        CommercialBessLpSpec(**(base_kw | {"standby_load_kw": 250.0}))
    )
    assert r_standby.net_commercial_value_lkr < r_base.net_commercial_value_lkr


def test_build_profile_reconciles_waked_2032_and_keeps_legacy_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.wind.test_wind_bess_options import _synthetic_profile_inputs

    inputs = _synthetic_profile_inputs(tmp_path, monkeypatch)
    t15 = load_scenario_config(
        str(REPO_ROOT / "scenarios" / "dutchbay_spv_t15_10mw_2032.yaml")
    )
    waked_scen = copy.deepcopy(t15)

    cfg = copy.deepcopy(inputs["cfg"])
    # Update rated_mw to match T15 (9.5 MW) if needed.
    cfg["profile"]["rated_mw"] = float(
        waked_scen["generation"]["technologies"]["wind"]["capacity_mw"]
    )

    prof = wbo_runner.build_profile(cfg, waked_scen, high_output_check_mw=8.0)
    target_cf = float(t15["generation"]["technologies"]["wind"]["capacity_factor"])
    assert prof["checks"]["wake_basis_applied"] is True
    assert prof["checks"]["net_cf_scenario"] == pytest.approx(target_cf)
    assert prof["checks"]["gross_cf"] * (1.0 - 0.12) == pytest.approx(
        target_cf, abs=1e-5
    )

    # Tampering with wind.capacity_factor on a waked scenario still fails loud.
    bad_waked = copy.deepcopy(waked_scen)
    bad_waked["generation"]["technologies"]["wind"]["capacity_factor"] = 0.40
    with pytest.raises(ValueError, match="wake study"):
        wbo_runner.build_profile(cfg, bad_waked, high_output_check_mw=8.0)

    # Legacy unwaked scenario with mismatched CF still fails loud.
    bad_legacy = copy.deepcopy(inputs["scenario"])
    bad_legacy["generation"]["technologies"]["wind"]["capacity_factor"] += 0.02
    with pytest.raises(ValueError, match="transfer summary"):
        wbo_runner.build_profile(inputs["cfg"], bad_legacy, high_output_check_mw=8.0)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"round_trip_efficiency": 1.05}, "round_trip_efficiency"),
        ({"round_trip_efficiency": 0.0}, "round_trip_efficiency"),
        ({"eta_charge": 0.9}, "both be supplied"),
        ({"eta_charge": 0.9, "eta_discharge": 0.8}, "disagrees"),
        ({"soc_min_fraction": 0.8, "soc_max_fraction": 0.2}, "soc_min_fraction"),
        ({"power_mw": -1.0}, "power_mw"),
        ({"energy_mwh": -5.0}, "energy_mwh"),
        ({"tou_tariff_lkr_per_kwh": np.array([10.0, 20.0])}, "horizon"),
        ({"allow_grid_charge": "yes"}, "boolean"),
        ({"soh_fraction": 0.0}, "soh_fraction"),
    ],
)
def test_commercial_lp_fail_loud_validation(
    overrides: dict[str, Any], match: str
) -> None:
    wind, tou, _ = _synthetic_wind_and_tou(24)
    kwargs: dict[str, Any] = {
        "wind_mw": wind,
        "tou_tariff_lkr_per_kwh": tou,
        "power_mw": 2.0,
        "energy_mwh": 8.0,
        "round_trip_efficiency": 0.85,
    }
    kwargs.update(overrides)
    with pytest.raises(ValueError, match=match):
        solve_commercial_bess_lp(CommercialBessLpSpec(**kwargs))


def test_revenue_bases_registers_commercial_capacity_plus_night_peak() -> None:
    assert "commercial_capacity_plus_night_peak" in wbo.REVENUE_BASES
    assert "commercial_capacity_plus_night_peak" not in wbo.PUCSL_REVENUE_BASES


def test_validate_config_rejects_commercial_lp_basis_cleanly() -> None:
    from tests.wind.test_wind_bess_options import _cfg

    cfg = _cfg()
    cfg["revenue_bases"]["base"] = "commercial_capacity_plus_night_peak"
    with pytest.raises(ValueError, match="commercial_capacity_plus_night_peak"):
        wbo.validate_config(cfg, schema_version=wbo_runner.CONFIG_SCHEMA)


def test_zero_capacity_charge_reports_realized_net_peak_and_rejects_bools() -> None:
    wind, tou, _ = _synthetic_wind_and_tou(24)
    load = np.full(24, 6.0, dtype=np.float64)
    res = solve_commercial_bess_lp(
        CommercialBessLpSpec(
            wind_mw=wind,
            tou_tariff_lkr_per_kwh=tou,
            commercial_load_mw=load,
            power_mw=2.0,
            energy_mwh=8.0,
            round_trip_efficiency=0.85,
            capacity_charge_lkr_per_mw_month=0.0,
            billing_months=1,
        )
    )
    realized_peak = max(
        0.0,
        float(np.max(load - wind - res.p_discharge_mw + res.p_charge_mw)),
    )
    assert res.optimized_peak_mw == pytest.approx(realized_peak, abs=1e-9)

    with pytest.raises(ValueError, match="boolean"):
        solve_commercial_bess_lp(
            CommercialBessLpSpec(
                wind_mw=[True, False, True],  # type: ignore[arg-type]
                tou_tariff_lkr_per_kwh=[10.0, 20.0, 30.0],
                power_mw=2.0,
                energy_mwh=8.0,
                round_trip_efficiency=0.85,
            )
        )
    with pytest.raises(ValueError, match="boolean"):
        solve_commercial_bess_lp(
            CommercialBessLpSpec(
                wind_mw=np.array([True, False, True], dtype=np.bool_),  # type: ignore[arg-type]
                tou_tariff_lkr_per_kwh=[10.0, 20.0, 30.0],
                power_mw=2.0,
                energy_mwh=8.0,
                round_trip_efficiency=0.85,
            )
        )
