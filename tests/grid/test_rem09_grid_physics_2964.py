"""REM-09 (#2964) first-principles Grid physics oracles and fail-closed guards.

Covers FIND-B03B-02, 04, 05, 06, 07, 08, 10, 11, 12, 13, 16, 17, and 21 with
independent closed-form electrical circuit oracles and negative controls.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from analytics.grid.capabilities.bess import (
    bess_sc_contribution_pu,
    degrade_bess_rating,
    screen_bess_capability,
)
from analytics.grid.capabilities.solar import (
    ac_rating_from_dc,
    screen_solar_capability,
)
from analytics.grid.capabilities.wind import (
    WindConverterSpec,
    build_wind_pq_envelope,
    resolve_wind_converter_spec,
)
from analytics.grid.curtailment_finance_case import _results as _curtailment_results
from analytics.grid.curtailment_qsts import run_qsts_curtailment
from analytics.grid.evaluate_grid import _is_number as _eval_is_number
from analytics.grid.evaluate_grid import evaluate_grid
from analytics.grid.frequency_response import (
    droop_reserve_fraction,
    size_frequency_response_headroom,
)
from analytics.grid.harmonics import (
    _pandapower_zbus_pu_by_order,
    closed_form_zbus_shape,
    flicker_pst,
    harmonic_voltages_pct,
    ieee519_current_tdd_limit,
    ieee519_voltage_limits,
    poc_ssc_mva,
    screen_harmonics,
    total_harmonic_distortion_pct,
)
from analytics.grid.hybrid.frequency_response import (
    compute_group_droop_split,
    run_hybrid_frequency_response,
)
from analytics.grid.hybrid.poc_aggregation import (
    aggregate_poc_capability,
    resource_contribution,
)
from analytics.grid.qsts_evidence import (
    QSTS_EVIDENCE_MANIFEST_SCHEMA,
    QSTS_PROFILE_SCHEMA,
    QSTSEvidenceError,
    verify_qsts_evidence_package,
)
from analytics.grid.reactive_screen import (
    _build_network,
    _pf_from_pq,
    _poc_pf_and_voltage,
    pf_to_qp_ratio,
    screen_reactive_capability,
)
from analytics.grid.ride_through import (
    FreqEvidence,
    HvrtEvidence,
    LvrtEvidence,
    RideThroughEnvelope,
    frequency_rode_through,
    hvrt_rode_through,
    lvrt_rode_through,
)
from analytics.grid.short_circuit import (
    _closed_form_fault_level_mva,
    screen_grid_strength,
)
from analytics.grid.synthetic_aep_qsts_output_records import (
    _reject_symlink_ancestors as _reject_symlink_aep,
)
from analytics.grid.synthetic_feeder_placeholder import (
    _reject_symlink_ancestors as _reject_symlink_feeder,
)
from analytics.grid.synthetic_input_records import (
    _reject_symlink_ancestors as _reject_symlink_input,
)


def _analytic_pi_section_zbus_ohm(
    *,
    poc_kv: float,
    ssc_mva: float,
    source_rx: float,
    conn_r_ohm: float,
    conn_x1_ohm: float,
    c_nf: float,
    f_hz: float,
    order: int,
) -> float:
    """Exact first-principles driving-point impedance |Z_bus(h)| (ohms) of the π-line at POC.

    With bus 0 stiff (V_0 = 1∠0 at ext_grid), the nodal admittance at bus 1 (POC) is:
      Y_11(h) = 1 / Z_series(h) + j * B_shunt(h) / 2
    where:
      Z_series(h) = (R_src + R_conn) + j * h * (X_src + X_conn)
      B_shunt(h)  = 2 * pi * (h * f_0) * C_total
    because pandapower's standard π-line splits c_nf_per_km * length_km equally into C/2 at
    each end of the 1 km equivalent branch (and the h-scaled call passes c_nf_per_km = C * h
    at fundamental frequency f_0, giving B_half = 2*pi*f_0*(C*h)/2 = pi*h*f_0*C).
    """
    z1_src = (poc_kv**2) / ssc_mva
    x1_src = z1_src / math.sqrt(1.0 + source_rx**2)
    r1_src = x1_src * source_rx
    z_series = complex(r1_src + conn_r_ohm, order * (x1_src + conn_x1_ohm))
    b_half = math.pi * f_hz * (c_nf * 1e-9 * order)
    y_poc = (1.0 / z_series) + complex(0.0, b_half)
    return abs(1.0 / y_poc)


def test_find_b03b_02_ride_through_unreadable_trip_and_nan_thresholds_fail_closed() -> (
    None
):
    """FIND-B03B-02: ibr_tripped=None returns None (never True), while hard breaches stay False."""
    env = RideThroughEnvelope(
        lvrt_enter_pu=0.85,
        hvrt_enter_pu=1.10,
        lvrt_k_factor=2.0,
        hvrt_k_factor=2.0,
        freq_continuous_hz=(47.5, 51.5),
        source="oracle",
        ov_trip_pu=1.30,
        freq_trip_hz=(47.0, 52.0),
    )

    # Otherwise-recovered excursions with unreadable ibr_tripped=None MUST return None (not True).
    assert (
        lvrt_rode_through(
            LvrtEvidence(
                min_voltage_pu=0.40, recovered_voltage_pu=0.98, ibr_tripped=None
            ),
            env,
        )
        is None
    )
    assert (
        hvrt_rode_through(
            HvrtEvidence(
                max_voltage_pu=1.18, settled_voltage_pu=1.02, ibr_tripped=None
            ),
            env,
        )
        is None
    )
    assert (
        frequency_rode_through(
            FreqEvidence(
                nadir_hz=47.2, zenith_hz=50.0, settled_hz=50.0, ibr_tripped=None
            ),
            env,
        )
        is None
    )

    # Hard trip-curve / collapse breaches still return False even when ibr_tripped=None.
    assert (
        lvrt_rode_through(
            LvrtEvidence(
                min_voltage_pu=0.40, recovered_voltage_pu=0.60, ibr_tripped=None
            ),
            env,
        )
        is False
    )
    assert (
        hvrt_rode_through(
            HvrtEvidence(
                max_voltage_pu=1.35, settled_voltage_pu=1.02, ibr_tripped=None
            ),
            env,
        )
        is False
    )
    assert (
        frequency_rode_through(
            FreqEvidence(
                nadir_hz=46.8, zenith_hz=50.0, settled_hz=50.0, ibr_tripped=None
            ),
            env,
        )
        is False
    )

    # Confirmed non-trip (ibr_tripped=False) returns True.
    assert (
        lvrt_rode_through(
            LvrtEvidence(
                min_voltage_pu=0.40, recovered_voltage_pu=0.98, ibr_tripped=False
            ),
            env,
        )
        is True
    )

    # NaN / Inf / bool envelope thresholds fail closed on construction.
    for bad in (float("nan"), float("inf"), True, -0.5):
        with pytest.raises(ValueError):
            RideThroughEnvelope(
                lvrt_enter_pu=bad,
                hvrt_enter_pu=1.10,
                lvrt_k_factor=2.0,
                hvrt_k_factor=2.0,
                freq_continuous_hz=(47.5, 51.5),
                source="bad",
            )


def test_find_b03b_04_pandapower_harmonic_zbus_matches_rlc_parallel_resonance_oracle() -> (
    None
):
    """FIND-B03B-04: _pandapower_zbus_pu_by_order captures tuned h=5 parallel resonance peak."""
    pp = pytest.importorskip("pandapower")

    poc_kv = 33.0
    ssc_mva = 300.0
    source_rx = 0.05
    conn_r = 0.05
    conn_x1 = 0.5
    f_hz = 50.0

    # Tune π-line half-shunt susceptance B_half(5) == Im(1 / Z_series(5)) at h=5!
    z1_src = (poc_kv**2) / ssc_mva
    x1_src = z1_src / math.sqrt(1.0 + source_rx**2)
    r1_src = x1_src * source_rx
    r_tot = r1_src + conn_r
    x5_tot = 5.0 * (x1_src + conn_x1)
    imag_y_series_5 = x5_tot / (r_tot**2 + x5_tot**2)
    # B_half(5) = pi * f_hz * (c_nf * 1e-9 * 5) == imag_y_series_5
    tuned_c_nf = imag_y_series_5 / (math.pi * f_hz * 5.0 * 1e-9)

    orders = [1, 3, 5, 7, 11]
    shapes = _pandapower_zbus_pu_by_order(
        pp,
        orders,
        poc_voltage_kv=poc_kv,
        poc_ssc_mva_value=ssc_mva,
        source_rx=source_rx,
        connection_r_ohm=conn_r,
        connection_x_ohm=conn_x1,
        collector_c_nf=tuned_c_nf,
        nominal_hz=f_hz,
    )

    z_base_1 = _analytic_pi_section_zbus_ohm(
        poc_kv=poc_kv,
        ssc_mva=ssc_mva,
        source_rx=source_rx,
        conn_r_ohm=conn_r,
        conn_x1_ohm=conn_x1,
        c_nf=tuned_c_nf,
        f_hz=f_hz,
        order=1,
    )
    for h in orders:
        z_exact_h = _analytic_pi_section_zbus_ohm(
            poc_kv=poc_kv,
            ssc_mva=ssc_mva,
            source_rx=source_rx,
            conn_r_ohm=conn_r,
            conn_x1_ohm=conn_x1,
            c_nf=tuned_c_nf,
            f_hz=f_hz,
            order=h,
        )
        expected_shape = z_exact_h / z_base_1
        assert shapes[h] == pytest.approx(expected_shape, rel=1e-6)

    # At tuned parallel resonance h=5, the resonant amplification >> inductive h=5!
    assert shapes[5] > 40.0


def test_find_b03b_05_and_11_reactive_screen_base_referral_overvoltage_and_strict_guards() -> (
    None
):
    """FIND-B03B-05 & 11: 132/33 kV 16x base referral parity, P>0 governing, -Q at v_hi."""
    # Strict input validation (grid-free): bool poc_kv, NaN pf_range, negative R, bool p_steps.
    base_grid: dict[str, Any] = {
        "poc": {"nominal_kv": 132.0, "plant_rated_mva": 100.0},
        "gridcode": {"pf_range": [-0.95, 0.95], "voltage_window_pu": [0.90, 1.10]},
        "poc_transformer": {"r_ohm": 0.4, "x_ohm": 8.0},
        "collector_equivalent": {"nominal_kv": 33.0, "r_ohm": 0.15, "x_ohm": 0.60},
        "resources": [
            {
                "name": "wind_100",
                "rated_mva": 100.0,
                "reactive_capability": {"min_q_mvar": -45.0, "max_q_mvar": 45.0},
            }
        ],
    }

    with pytest.raises(ValueError):
        screen_reactive_capability(
            {**base_grid, "poc": {"nominal_kv": True, "plant_rated_mva": 100.0}},
            use_pandapower=False,
        )
    with pytest.raises(ValueError):
        screen_reactive_capability(
            {**base_grid, "gridcode": {"pf_range": [float("nan"), 0.95]}},
            use_pandapower=False,
        )
    with pytest.raises(ValueError):
        screen_reactive_capability(
            {**base_grid, "poc_transformer": {"r_ohm": -0.1, "x_ohm": 1.0}},
            use_pandapower=False,
        )
    with pytest.raises(ValueError):
        screen_reactive_capability(base_grid, p_steps=True, use_pandapower=False)

    # Closed-form feasible sweep governs at rated export (100 MW), NOT locked at 0.0 MW!
    cf_res, _ = screen_reactive_capability(base_grid, use_pandapower=False)
    assert cf_res.inside_pq_box is True
    assert cf_res.governing_p_mw == pytest.approx(100.0)

    pp = pytest.importorskip("pandapower")
    assert pp is not None

    # 1. Exact 16x impedance referral equivalence oracle:
    # A 132 kV POC with 33 kV collector (0.15 + j0.60 ohm @ 33 kV) must produce identical
    # POC voltages and power factors to a single-voltage 132 kV network with pre-referred
    # collector ohms 16 * (0.15 + j0.60) = (2.40 + j9.60 ohm @ 132 kV)!
    referred_132_grid = {
        **base_grid,
        "collector_equivalent": {
            "nominal_kv": 132.0,
            "r_ohm": 0.15 * 16.0,
            "x_ohm": 0.60 * 16.0,
        },
    }
    r_33, pf_33 = screen_reactive_capability(base_grid, use_pandapower=True)
    r_132, pf_132 = screen_reactive_capability(referred_132_grid, use_pandapower=True)
    assert pf_33 is not None and pf_132 is not None
    assert r_33.inside_pq_box is True
    assert r_33.governing_p_mw == pytest.approx(100.0)
    assert pf_33.poc_voltage_pu == pytest.approx(pf_132.poc_voltage_pu, abs=1e-12)
    assert pf_33.poc_pf == pytest.approx(pf_132.poc_pf, abs=1e-12)
    assert 0.90 <= pf_33.poc_voltage_pu <= 1.10

    # 2. Overvoltage enforcement when lagging capability is absent (min_q_mvar = 0.0)
    # on a high-resistance feeder at v_hi = 1.10 pu: POC exceeds 1.10 pu -> inside_pq_box=False!
    overvolt_grid = {
        **base_grid,
        "poc": {"nominal_kv": 33.0, "plant_rated_mva": 100.0},
        "poc_transformer": {"r_ohm": 0.8, "x_ohm": 1.2},
        "collector_equivalent": {"nominal_kv": 33.0, "r_ohm": 0.2, "x_ohm": 0.4},
        "resources": [
            {
                "name": "no_lag_plant",
                "rated_mva": 100.0,
                "reactive_capability": {"min_q_mvar": 0.0, "max_q_mvar": 45.0},
            }
        ],
    }
    r_ov, _ = screen_reactive_capability(overvolt_grid, use_pandapower=True)
    assert r_ov.inside_pq_box is False
    assert r_ov.mvar_shortfall > 0.0


def test_find_b03b_11_reactive_screen_symmetric_pf_range_voltage_escalation() -> None:
    """FIND-B03B-11: Escalate voltage breaches across zero Q for symmetric pf_range."""
    pp = pytest.importorskip("pandapower")
    assert pp is not None

    # (a) Symmetric pf_range at rated export (mvar_available_lead == mvar_available_lag == mvar_req):
    # At grid_v = 1.0, initial q_cmd = +mvar_req pushes poc_v > v_hi (1.05). Escalation MUST
    # re-solve with q_full = -mvar_available_lag (-mvar_req) and hold poc_v <= v_hi!
    esc_ov_grid: dict[str, Any] = {
        "poc": {"nominal_kv": 33.0, "plant_rated_mva": 100.0},
        "gridcode": {"pf_range": [-0.95, 0.95], "voltage_window_pu": [0.95, 1.05]},
        "poc_transformer": {"r_ohm": 0.25, "x_ohm": 1.4},
        "collector_equivalent": {"nominal_kv": 33.0, "r_ohm": 0.0, "x_ohm": 0.05},
    }
    mvar_req_ov = 100.0 * pf_to_qp_ratio(0.95)
    net_init_ov, poc_init_ov, _ = _build_network(
        pp,
        poc_kv=33.0,
        p_mw=100.0,
        q_mvar_total=mvar_req_ov,
        grid_v_pu=1.0,
        poc_transformer=esc_ov_grid["poc_transformer"],
        collector=esc_ov_grid["collector_equivalent"],
    )
    conv_init_ov, v_init_ov, _p_init_ov, _q_init_ov = _poc_pf_and_voltage(
        pp, net_init_ov, poc_init_ov
    )
    assert conv_init_ov is True
    assert v_init_ov > 1.05

    net_esc_ov, poc_esc_ov, _ = _build_network(
        pp,
        poc_kv=33.0,
        p_mw=100.0,
        q_mvar_total=-mvar_req_ov,
        grid_v_pu=1.0,
        poc_transformer=esc_ov_grid["poc_transformer"],
        collector=esc_ov_grid["collector_equivalent"],
    )
    conv_esc_ov, v_esc_ov, p_esc_ov, q_esc_ov = _poc_pf_and_voltage(
        pp, net_esc_ov, poc_esc_ov
    )
    assert conv_esc_ov is True
    assert 0.95 <= v_esc_ov <= 1.05

    res_ov, pf_ov = screen_reactive_capability(
        esc_ov_grid, p_steps=2, use_pandapower=True
    )
    assert pf_ov is not None
    assert res_ov.inside_pq_box is True
    assert res_ov.mvar_shortfall == pytest.approx(0.0)
    assert res_ov.governing_p_mw == pytest.approx(100.0)
    assert res_ov.governing_grid_v_pu == pytest.approx(1.0)
    assert pf_ov.poc_voltage_pu <= 1.05
    assert pf_ov.poc_voltage_pu == pytest.approx(v_esc_ov, abs=1e-12)
    assert pf_ov.poc_pf < 0.0
    assert pf_ov.poc_pf == pytest.approx(_pf_from_pq(p_esc_ov, q_esc_ov), abs=1e-12)

    # (b) Symmetric pf_range at grid_v = v_hi > 1.0 where initial q_cmd = -mvar_req drops
    # poc_v < v_lo (series I^2 * X reactive loss). Escalation MUST re-solve with
    # q_full = +mvar_available_lead (+mvar_req).
    esc_uv_grid: dict[str, Any] = {
        "poc": {"nominal_kv": 33.0, "plant_rated_mva": 100.0},
        "gridcode": {"pf_range": [-0.99, 0.99], "voltage_window_pu": [0.985, 1.015]},
        "poc_transformer": {"r_ohm": 0.0, "x_ohm": 1.8},
        "collector_equivalent": {"nominal_kv": 33.0, "r_ohm": 0.0, "x_ohm": 0.05},
    }
    mvar_req_uv = 100.0 * pf_to_qp_ratio(0.99)
    net_init_uv, poc_init_uv, _ = _build_network(
        pp,
        poc_kv=33.0,
        p_mw=100.0,
        q_mvar_total=-mvar_req_uv,
        grid_v_pu=1.015,
        poc_transformer=esc_uv_grid["poc_transformer"],
        collector=esc_uv_grid["collector_equivalent"],
    )
    conv_init_uv, v_init_uv, _p_init_uv, _q_init_uv = _poc_pf_and_voltage(
        pp, net_init_uv, poc_init_uv
    )
    assert conv_init_uv is True
    assert v_init_uv < 0.985

    net_esc_uv, poc_esc_uv, _ = _build_network(
        pp,
        poc_kv=33.0,
        p_mw=100.0,
        q_mvar_total=+mvar_req_uv,
        grid_v_pu=1.015,
        poc_transformer=esc_uv_grid["poc_transformer"],
        collector=esc_uv_grid["collector_equivalent"],
    )
    conv_esc_uv, v_esc_uv, p_esc_uv, q_esc_uv = _poc_pf_and_voltage(
        pp, net_esc_uv, poc_esc_uv
    )
    assert conv_esc_uv is True
    assert v_esc_uv >= 0.985

    res_uv, pf_uv = screen_reactive_capability(
        esc_uv_grid, p_steps=2, use_pandapower=True
    )
    assert pf_uv is not None
    assert res_uv.governing_p_mw == pytest.approx(100.0)
    assert res_uv.governing_grid_v_pu == pytest.approx(1.015)
    assert pf_uv.poc_voltage_pu == pytest.approx(v_esc_uv, abs=1e-12)
    assert pf_uv.poc_pf > 0.0
    assert pf_uv.poc_pf == pytest.approx(_pf_from_pq(p_esc_uv, q_esc_uv), abs=1e-12)


def test_find_b03b_06_duplicate_enppc_groups_refused_loudly() -> None:
    """FIND-B03B-06: Duplicate ENPPC group names fail closed instead of collapsing MW to 0."""
    dup_ppc = {
        "groups": [
            {
                "name": "g1",
                "tech": "wind",
                "rated_mw": 100.0,
                "freq_droop_pct": 4.0,
                "output_mw": 80.0,
            },
            {
                "name": "g1",
                "tech": "wind",
                "rated_mw": 10.0,
                "freq_droop_pct": 4.0,
                "output_mw": 10.0,
            },
        ],
        "p_priority_order": ["g1", "g1"],
    }
    with pytest.raises(ValueError, match="duplicate group name"):
        compute_group_droop_split(dup_ppc, deviation_hz=-0.5, nominal_hz=50.0)

    # Distinct group names deliver full aggregate droop share cleanly.
    valid_ppc = {
        "groups": [
            {
                "name": "g1",
                "tech": "wind",
                "rated_mw": 100.0,
                "freq_droop_pct": 4.0,
                "output_mw": 70.0,
            },
            {
                "name": "g2",
                "tech": "wind",
                "rated_mw": 10.0,
                "freq_droop_pct": 4.0,
                "output_mw": 10.0,
            },
        ],
        "p_priority_order": ["g1", "g2"],
    }
    _contribs, tot_cmd, tot_del = compute_group_droop_split(
        valid_ppc, deviation_hz=-0.2, nominal_hz=50.0
    )
    # |Δf|/f_n / R = (0.2/50)/0.04 = 0.10 -> 10% of (100 + 10) = 11.0 MW, covered by g1's 30 MW headroom.
    assert tot_cmd == pytest.approx(11.0)
    assert tot_del == pytest.approx(11.0)

    # Malformed explicit output_mw fails closed instead of falling through to rated_mw.
    bad_out_ppc = {
        "groups": [
            {
                "name": "g1",
                "tech": "wind",
                "rated_mw": 100.0,
                "freq_droop_pct": 4.0,
                "output_mw": "bad",
            }
        ],
        "p_priority_order": ["g1"],
    }
    with pytest.raises(ValueError, match="output_mw"):
        run_hybrid_frequency_response(
            {"grid": {"ppc": bad_out_ppc, "freq_event_hz": 49.8}}
        )


def test_find_b03b_07_qsts_test_fixture_honours_15min_timestep_hours(
    tmp_path: Path,
) -> None:
    """FIND-B03B-07: Unverified test_fixture reads grid.qsts.timestep_hours=0.25 (no 4x inflation)."""
    dss = tmp_path / "fixture.dss"
    dss.write_text("Clear\n", encoding="utf-8")
    cfg = {
        "grid": {
            "qsts": {
                "enabled": True,
                "input_kind": "test_fixture",
                "feeder_model_path": str(dss),
                "export_cap_mw": 50.0,
                "timestep_hours": 0.25,
                # 4 steps @ 40 MW gross, 16 MW operator-curtailed -> 16 MW * 4 * 0.25 h = 16.0 MWh deemed!
                "generation_profile_mw": [40.0, 40.0, 40.0, 40.0],
                "grid_instructed_profile_mw": [16.0, 16.0, 16.0, 16.0],
            }
        }
    }
    res = run_qsts_curtailment(cfg, generation_mwh=[10.0, 10.0, 10.0, 10.0])
    assert res.gross_energy_mwh == pytest.approx(40.0)
    assert res.deemed_paid_energy_mwh == pytest.approx(16.0)
    assert res.hours_total == 4
    assert "1 elapsed h" in res.reason
    assert "elapsed_hours = 1 h" in res.notes

    # Conflicting kwarg timestep_hours raises ValueError.
    with pytest.raises(ValueError, match="conflicts"):
        run_qsts_curtailment(
            cfg, generation_mwh=[10.0, 10.0, 10.0, 10.0], timestep_hours=1.0
        )


def test_find_b03b_08_short_circuit_complex_phasor_oracle_and_strict_guards() -> None:
    """FIND-B03B-08: _closed_form_fault_level_mva matches complex |Z_src + Z_conn| phasor sum."""
    # Exact counterexample where source is mostly reactive (R/X=0.1) and connection is resistive
    # (e.g. MV cable R/X=3.0): scalar |Z_src| + |Z_conn| understates S_sc by ~20.5%!
    poc_kv = 33.0
    src_mva = 500.0
    src_rx = 0.1
    conn_r = 2.0
    conn_x = 0.2

    z_src_mag = (poc_kv**2) / src_mva
    x_src = z_src_mag / math.sqrt(1.0 + src_rx**2)
    r_src = x_src * src_rx
    z_complex_mag = math.hypot(r_src + conn_r, x_src + conn_x)
    expected_mva = (poc_kv**2) / z_complex_mag

    got_mva = _closed_form_fault_level_mva(
        poc_voltage_kv=poc_kv,
        source_fault_level_mva=src_mva,
        source_rx=src_rx,
        connection_r_ohm=conn_r,
        connection_x_ohm=conn_x,
    )
    assert got_mva == pytest.approx(expected_mva, rel=1e-12)

    res = screen_grid_strength(
        poc_voltage_kv=poc_kv,
        source_fault_level_mva=src_mva,
        source_rx=src_rx,
        connection_r_ohm=conn_r,
        connection_x_ohm=conn_x,
        plant_rating_mva=50.0,
        use_pandapower=False,
    )
    assert res.fault_level_poc_mva == pytest.approx(expected_mva, rel=1e-12)

    for bad_kwargs in (
        {"poc_voltage_kv": True},
        {"source_rx": float("nan")},
        {"connection_r_ohm": -0.1},
        {"connection_x_ohm": float("inf")},
        {"source_fault_level_mva": 0.0},
    ):
        kw: dict[str, Any] = {
            "poc_voltage_kv": 33.0,
            "source_fault_level_mva": 500.0,
            "source_rx": 0.1,
            "connection_r_ohm": 0.5,
            "connection_x_ohm": 2.0,
            "plant_rating_mva": 50.0,
            "use_pandapower": False,
            **bad_kwargs,
        }
        with pytest.raises(ValueError):
            screen_grid_strength(**kw)


def test_find_b03b_10_12_13_21_harmonics_poc_capabilities_and_gateway_strict_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FIND-B03B-10, 12, 13, 21: Reject NaN/Inf/bool, duplicate harmonic orders, and unify BESS SC."""
    # Harmonics duplicate orders & invalid scalar bounds (FIND-B03B-10).
    base_h_grid: dict[str, Any] = {
        "poc": {"nominal_kv": 33.0, "plant_rated_mva": 100.0},
        "harmonic_spectrum": [[5, 2.0], [5, 1.0]],
    }
    with pytest.raises(ValueError, match="duplicate harmonic order"):
        screen_harmonics(
            base_h_grid, scr=5.0, capacity_factor=0.3, use_pandapower=False
        )
    with pytest.raises(ValueError):
        screen_harmonics(
            {"poc": {"nominal_kv": 33.0, "plant_rated_mva": 100.0}},
            scr=float("nan"),
            use_pandapower=False,
        )
    with pytest.raises(ValueError):
        closed_form_zbus_shape(True)
    with pytest.raises(ValueError):
        ieee519_voltage_limits(float("nan"))
    with pytest.raises(ValueError):
        ieee519_current_tdd_limit(True)
    with pytest.raises(ValueError):
        poc_ssc_mva(5.0, float("inf"))
    with pytest.raises(ValueError):
        flicker_pst(
            flicker_coefficient=float("nan"),
            plant_rating_mva=100.0,
            poc_ssc_mva_value=500.0,
        )
    with pytest.raises(ValueError):
        harmonic_voltages_pct(
            [(5, 1.0), (5, 1.0)], z1_pu_plant_base=0.2, zbus_shape_by_order={5: 5.0}
        )
    with pytest.raises(ValueError):
        total_harmonic_distortion_pct([(5, 1.0), (5, 1.0)])

    # POC aggregation p_fraction=NaN refusal & BESS SC boundary parity (FIND-B03B-12).
    bess_block: dict[str, Any] = {
        "tech": "bess",
        "type": "bess",
        "poc_voltage_kv": 33.0,
        "source_fault_level_mva": 300.0,
        "source_rx": 0.1,
        "connection_r_ohm": 0.4,
        "connection_x_ohm": 2.5,
        "rated_mva": 25.0,
        "sc_contribution_pu": 1.2,
        "q_rated_mvar": 10.0,
        "pf_range": [-0.95, 0.95],
        "soh_curve": {1: 1.0, 15: 0.8},
    }
    for bad_p in (float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            resource_contribution(bess_block, p_fraction=bad_p)
        with pytest.raises(ValueError):
            aggregate_poc_capability(
                {
                    "grid": {
                        "poc_voltage_kv": 33.0,
                        "source_fault_level_mva": 300.0,
                        "pf_range": [-0.95, 0.95],
                        "resources": [bess_block],
                    }
                },
                p_fraction=bad_p,
            )

    # Single-BESS SCR parity between capabilities/bess.py and hybrid/poc_aggregation.py!
    bess_strength, _ = screen_bess_capability(bess_block, use_pandapower=False)
    agg_env = aggregate_poc_capability(
        {
            "grid": {
                "poc_voltage_kv": 33.0,
                "source_fault_level_mva": 300.0,
                "source_rx": 0.1,
                "connection_r_ohm": 0.4,
                "connection_x_ohm": 2.5,
                "pf_range": [-0.95, 0.95],
                "resources": [bess_block],
            }
        }
    )
    assert agg_env.composite_scr == pytest.approx(bess_strength.scr, rel=1e-12)

    # Capabilities & frequency_response NaN/Inf/bool guards (FIND-B03B-13).
    with pytest.raises(ValueError):
        bess_sc_contribution_pu({"sc_contribution_pu": float("nan")})
    with pytest.raises(ValueError):
        degrade_bess_rating({**bess_block, "soh_curve": {True: 0.9}})
    with pytest.raises(ValueError):
        screen_bess_capability(
            {**bess_block, "connection_r_ohm": -0.5}, use_pandapower=False
        )
    with pytest.raises(ValueError):
        ac_rating_from_dc(float("inf"), 1.2)
    with pytest.raises(ValueError):
        screen_solar_capability(
            {
                "dc_capacity_mw": 50.0,
                "dc_ac_ratio": 1.2,
                "pf_capability": -2.0,
                "gridcode": {"pf_range": [-0.95, 0.95]},
            }
        )
    with pytest.raises(ValueError):
        resolve_wind_converter_spec(
            {
                "turbine": {"converter_type": "type4_full_converter"},
                "rated_mva": float("inf"),
                "pf_range": [-0.95, 0.95],
            }
        )
    with pytest.raises(ValueError):
        WindConverterSpec("type4_full_converter", True, float("nan"), 10.0)
    with pytest.raises(ValueError):
        build_wind_pq_envelope(
            WindConverterSpec("type4_full_converter", True, 50.0, 20.0),
            float("nan"),
        )
    with pytest.raises(ValueError):
        droop_reserve_fraction(over_freq_edge_hz=51.5, droop=float("nan"))
    with pytest.raises(ValueError):
        size_frequency_response_headroom(
            rated_mw=100.0, gridcode=None, capacity_factor=np.bool_(True)  # type: ignore[arg-type]
        )

    # evaluate_grid & curtailment_finance_case bool rejection (FIND-B03B-21).
    assert _eval_is_number(float("nan")) is False
    assert _eval_is_number(True) is False
    with pytest.raises(ValueError, match="not bool"):
        evaluate_grid(
            {
                "grid": {
                    "study_enabled": True,
                    "poc_voltage_kv": True,
                    "source_fault_level_mva": 500.0,
                    "source_rx": 0.1,
                    "connection_r_ohm": 0.2,
                    "connection_x_ohm": 1.5,
                    "plant_rating_mva": 50.0,
                }
            },
            use_pandapower=False,
            run_reactive=False,
        )

    # Verify curtailment_finance_case._results never coerces bool KPIs to 1.0/0.0.
    import analytics.evaluation_v14 as ev14

    monkeypatch.setattr(
        ev14,
        "evaluate_with_overrides",
        lambda **_kw: {
            "annual_rows": [{"net_kwh": 1000.0, "revenue_usd": 100.0}],
            "kpis": {
                "project_irr": True,
                "equity_irr": False,
                "project_npv": 123.0,
                "min_dscr": float("nan"),
            },
        },
    )
    got_res = _curtailment_results({})
    assert got_res["project_irr"] is None
    assert got_res["equity_irr"] is None
    assert got_res["min_dscr"] is None
    assert got_res["project_npv"] == pytest.approx(123.0)


def test_find_b03b_16_17_macos_firmlink_and_dss_comment_coordinate_scanning(
    tmp_path: Path,
) -> None:
    """FIND-B03B-16 & 17: Allow macOS /var & /Volumes mounts, reject real symlinks, scan // & BusCoords/cd."""
    # 1. tmp_path on macOS lives under /var/folders (or /private/var/folders); verify an
    # explicit /var/... alias (when /var is a firmlink/symlink to /private/var) is accepted
    # by all 3 synthetic modules and verify_qsts_evidence_package, while a real interior
    # symlink directory is rejected!
    real_dir = tmp_path / "real_pkg"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_pkg"
    sym_dir.symlink_to(real_dir)

    for reject_fn in (
        _reject_symlink_feeder,
        _reject_symlink_aep,
        _reject_symlink_input,
    ):
        reject_fn(real_dir / "out.json", "test_field")
        with pytest.raises(ValueError, match="symlink"):
            reject_fn(sym_dir / "out.json", "test_field")

    # Broken symlinks (missing target -> exists() is False) must also be refused explicitly.
    broken_dir = tmp_path / "broken_pkg"
    broken_dir.symlink_to(tmp_path / "missing_target_dir")
    broken_leaf = tmp_path / "broken_leaf.json"
    broken_leaf.symlink_to(tmp_path / "missing_target_file.json")
    for reject_fn in (
        _reject_symlink_feeder,
        _reject_symlink_aep,
        _reject_symlink_input,
    ):
        with pytest.raises(ValueError, match="symlink"):
            reject_fn(broken_dir / "out.json", "test_field")
    for reject_fn in (_reject_symlink_aep, _reject_symlink_input):
        with pytest.raises(ValueError, match="symlink"):
            reject_fn(broken_leaf, "test_field")

    resolved_tmp = tmp_path.resolve()
    if str(resolved_tmp).startswith("/private/var/"):
        var_alias = (
            Path("/var")
            / resolved_tmp.relative_to("/private/var")
            / "real_pkg"
            / "out.json"
        )
        for reject_fn in (
            _reject_symlink_feeder,
            _reject_symlink_aep,
            _reject_symlink_input,
        ):
            reject_fn(var_alias, "test_field")

    # 2. Build a signed QSTS evidence package and test // comment stripping + BusCoords/cd scanning
    # + /var alias path acceptance.
    def _write_pkg(
        master_text: str, extra_files: dict[str, bytes] | None = None
    ) -> tuple[Path, Path, str]:
        pkg = tmp_path / f"pkg_{hashlib.sha256(master_text.encode()).hexdigest()[:8]}"
        (pkg / "feeder").mkdir(parents=True)
        (pkg / "profiles").mkdir(parents=True)
        gen_bytes = json.dumps(
            {"schema": QSTS_PROFILE_SCHEMA, "unit": "MW", "values": [10.0, 12.0]}
        ).encode("utf-8")
        inst_bytes = json.dumps(
            {"schema": QSTS_PROFILE_SCHEMA, "unit": "MW", "values": [0.0, 1.0]}
        ).encode("utf-8")
        master_bytes = master_text.encode("utf-8")
        files: dict[str, bytes] = {
            "feeder/Master.dss": master_bytes,
            "profiles/generation.json": gen_bytes,
            "profiles/instructions.json": inst_bytes,
            **(extra_files or {}),
        }
        payload_sha: dict[str, str] = {}
        for rel, data in files.items():
            target = pkg / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            payload_sha[rel] = hashlib.sha256(data).hexdigest()

        manifest_doc = {
            "schema": QSTS_EVIDENCE_MANIFEST_SCHEMA,
            "package_id": "rem09-test",
            "input_kind": "engineer_prepared_site_model",
            "classification": {
                "generated_input": False,
                "observed_network_data": False,
                "site_representative": True,
                "bankable": False,
            },
            "provenance": {
                "source_authority": "DutchBay QA",
                "source_reference": "REM-09",
                "issued_at_utc": "2026-12-27T00:00:00Z",
            },
            "feeder_model_path": "feeder/Master.dss",
            "runtime_inputs": {
                "generation_profile_mw_path": "profiles/generation.json",
                "grid_instructed_profile_mw_path": "profiles/instructions.json",
                "export_cap_mw": 20.0,
                "timestep_hours": 1.0,
            },
            "payload_sha256": payload_sha,
        }
        m_bytes = json.dumps(manifest_doc, sort_keys=True).encode("utf-8")
        m_path = pkg / "manifest.json"
        m_path.write_bytes(m_bytes)
        return (
            m_path,
            pkg / "feeder" / "Master.dss",
            hashlib.sha256(m_bytes).hexdigest(),
        )

    # Commented-out // Redirect "../../evil.dss" and /* Compile "../../evil.dss" */ are ignored,
    # while pinned BusCoords "coords.csv" is verified!
    m_ok, master_ok, sha_ok = _write_pkg(
        "Clear\n"
        '// Redirect "../../outside.dss"\n'
        '/* Compile "../../outside2.dss" */\n'
        'BusCoords "coords.csv"\n',
        extra_files={"feeder/coords.csv": b"bus1,0,0\n"},
    )
    master_arg = master_ok
    if str(master_ok.resolve()).startswith("/private/var/"):
        master_arg = Path("/var") / master_ok.resolve().relative_to("/private/var")
    verified = verify_qsts_evidence_package(
        manifest_path=m_ok,
        expected_manifest_sha256=sha_ok,
        expected_input_kind="engineer_prepared_site_model",
        configured_master_path=master_arg,
    )
    assert verified.package_id == "rem09-test"

    # Unpinned BusCoords, LatLongCoords, cd, and Set DataPath=... MUST be refused!
    for directive in (
        'BusCoords "unpinned_coords.csv"\n',
        'LatLongCoords "unpinned_ll.csv"\n',
        'cd "../escape"\n',
        'Set DataPath="unpinned_dir"\n',
    ):
        m_bad, master_bad, sha_bad = _write_pkg(f"Clear\n{directive}")
        with pytest.raises(QSTSEvidenceError):
            verify_qsts_evidence_package(
                manifest_path=m_bad,
                expected_manifest_sha256=sha_bad,
                expected_input_kind="engineer_prepared_site_model",
                configured_master_path=master_bad,
            )
