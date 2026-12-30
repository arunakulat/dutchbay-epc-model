"""Independent closed-form TEST-01 electrical oracles for GEO-SYN-2 (`analytics.grid.collector_and_fault_screen`)."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any

import pytest
import yaml

from analytics.grid.collector_and_fault_screen import (
    COLLECTOR_FAULT_FIXTURE_SCHEMA,
    DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH,
    LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION,
    SCREENING_ONLY_TIER,
    CollectorFeederSpec,
    CollectorScreeningThresholds,
    GridCollectorFaultFixture,
    GridCollectorFaultScreenReport,
    PlantInjectionSpec,
    PoiFaultSpec,
    SubstationTransformerSpec,
    classify_scr_band,
    compute_steady_state_voltage_step_pct,
    decompose_thevenin_impedance,
    load_collector_fault_fixture,
    run_collector_and_fault_screen,
    screen_mv_collector_feeder,
)
from analytics.run_identity import F5_NON_RELIANCE_NOTICE, HOLD_UNION


def _make_thresholds(**overrides: Any) -> CollectorScreeningThresholds:
    base: dict[str, Any] = {
        "min_scr_weak_grid_threshold": 3.0,
        "min_scr_strong_grid_threshold": 5.0,
        "max_voltage_step_pct": 3.0,
        "max_collector_loss_pct": 2.5,
        "max_feeder_ampacity_loading_pct": 100.0,
        "max_n1_transformer_loading_pct": 100.0,
        "nominal_pf": 0.95,
        "c_factor_max": 1.1,
        "c_factor_min": 0.95,
        "emergency_overload_factor": 1.0,
    }
    base.update(overrides)
    return CollectorScreeningThresholds.model_validate(base)


def _make_fixture(
    *,
    plant: PlantInjectionSpec | None = None,
    poi: PoiFaultSpec | None = None,
    tx: SubstationTransformerSpec | None = None,
    feeders: tuple[CollectorFeederSpec, ...] | None = None,
    thresholds: CollectorScreeningThresholds | None = None,
) -> GridCollectorFaultFixture:
    default_feeder = CollectorFeederSpec(
        feeder_id="f_01",
        string_power_mw=33.0,
        collector_voltage_kv=33.0,
        power_factor=1.0,
        cable_length_km=5.0,
        cable_r_ohm_per_km=0.2,
        cable_ampacity_a=800.0,
        parallel_circuits=1,
    )
    return GridCollectorFaultFixture(
        schema_id=COLLECTOR_FAULT_FIXTURE_SCHEMA,
        fixture_id="synthetic_oracle_case",
        fixture_sha256="a" * 64,
        data_classification=LABELLED_SYNTHETIC_FIXTURE_CLASSIFICATION,
        synthetic_fixture=True,
        screening_tier=SCREENING_ONLY_TIER,
        bankable=False,
        release_authorized=False,
        description="Hand-derived closed-form IEEE / IEC 60909 verification fixture.",
        thresholds=thresholds or _make_thresholds(),
        plant=plant
        or PlantInjectionSpec(
            plant_rated_mw=100.0,
            plant_rated_mva=100.0,
            power_factor=1.0,
        ),
        poi=poi
        or PoiFaultSpec(
            poi_voltage_kv=220.0,
            poi_short_circuit_mva=1000.0,
            poi_x_over_r_ratio=10.0,
        ),
        substation_transformers=tx
        or SubstationTransformerSpec(
            transformer_count=2,
            transformer_rating_mva=120.0,
            emergency_overload_factor=1.0,
        ),
        collector_feeders=feeders if feeders is not None else (default_feeder,),
    )


# --------------------------------------------------------------------------- #
# 1. Default Synthetic Fixture Provenance, Clean-Room Token Check & Determinism
# --------------------------------------------------------------------------- #


def test_default_synthetic_fixture_loads_deterministically_with_zero_restricted_tokens() -> (
    None
):
    raw_bytes = DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH.read_bytes()
    raw_text = raw_bytes.decode("utf-8")
    expected_sha = hashlib.sha256(raw_bytes).hexdigest()

    # Clean-room & governance token guard across YAML fixture and module source.
    module_text = (
        DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH.parents[1]
        / "analytics"
        / "grid"
        / "collector_and_fault_screen.py"
    ).read_text(encoding="utf-8")
    forbidden_fixture_tokens = (
        "#84",
        "solargis",
        "grdc",
        "f-5",
        "617725",
        "kalpitiya",
        "mannar",
        "puttalam",
        "wariyapola",
        "norochcholai",
        "blue whale",
        "blue_whale",
    )
    forbidden_module_site_tokens = (
        "#84",
        "f-5",
        "617725",
        "kalpitiya",
        "mannar",
        "puttalam",
        "wariyapola",
        "norochcholai",
        "blue whale",
        "blue_whale",
    )
    for token in forbidden_fixture_tokens:
        assert (
            token not in raw_text.lower()
        ), f"Forbidden token {token!r} in fixture YAML"
    for token in forbidden_module_site_tokens:
        assert token not in module_text.lower(), f"Forbidden token {token!r} in module"

    fx = load_collector_fault_fixture()
    assert fx.fixture_sha256 == expected_sha
    assert fx.data_classification == "LABELLED_SYNTHETIC_FIXTURE"
    assert fx.synthetic_fixture is True
    assert fx.screening_tier == "SCREENING_ONLY"
    assert fx.bankable is False
    assert fx.release_authorized is False

    report_1 = run_collector_and_fault_screen()
    report_2 = run_collector_and_fault_screen(fx)
    assert report_1 == report_2
    assert report_1.fixture_sha256 == expected_sha
    assert report_1.feasible_for_screening is True
    assert report_1.violations == ()
    assert report_1.bankable is False
    assert report_1.release_authorized is False
    assert tuple(report_1.hold_union) == HOLD_UNION
    assert report_1.non_reliance_notice == F5_NON_RELIANCE_NOTICE
    assert "F-5" not in report_1.non_reliance_notice


# --------------------------------------------------------------------------- #
# 2. Hand-Derived Closed-Form IEC 60909 SCR, Thevenin X/R & Voltage-Step Oracles
# --------------------------------------------------------------------------- #


def test_iec60909_scr_thevenin_decomposition_and_voltage_step_closed_form_oracle() -> (
    None
):
    """Exact hand-derived benchmark: V=220 kV, S_sc=1000 MVA, S_plant=100 MVA, X/R=10."""
    # Hand-derived analytical values:
    # SCR = 1000 / 100 = 10.0 -> STRONG (>= 5.0)
    # I''_k = 1000 / (sqrt(3) * 220) kA
    # Z_th = 220^2 / 1000 = 48400 / 1000 = 48.4 Ohm
    # R_th = 48.4 / sqrt(1 + 100) = 48.4 / sqrt(101)
    # X_th = 10 * R_th = 484.0 / sqrt(101)
    # With P = 100 MW, Q = 20 Mvar:
    # dV_% = 100 * (100 * R_th + 20 * X_th) / 220^2
    fx = _make_fixture(
        plant=PlantInjectionSpec(
            plant_rated_mw=100.0,
            plant_rated_mva=100.0,
            reactive_injection_mvar=20.0,
        ),
        poi=PoiFaultSpec(
            poi_voltage_kv=220.0,
            poi_short_circuit_mva=1000.0,
            poi_x_over_r_ratio=10.0,
        ),
    )
    rep = run_collector_and_fault_screen(fx)

    expected_ik = 1000.0 / (math.sqrt(3.0) * 220.0)
    expected_z = 48.4
    expected_r = 48.4 / math.sqrt(101.0)
    expected_x = 484.0 / math.sqrt(101.0)
    expected_dv_pct = 100.0 * (100.0 * expected_r + 20.0 * expected_x) / (220.0**2)

    assert math.isclose(rep.scr_ratio, 10.0, rel_tol=0.0, abs_tol=1e-12)
    assert rep.grid_strength_band == "STRONG"
    assert math.isclose(rep.fault_current_ka, expected_ik, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(
        rep.iec60909_ik_max_ka, expected_ik * 1.1, rel_tol=0.0, abs_tol=1e-12
    )
    assert math.isclose(
        rep.iec60909_ik_min_ka, expected_ik * 0.95, rel_tol=0.0, abs_tol=1e-12
    )
    assert math.isclose(rep.thevenin_z_ohm, expected_z, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(rep.thevenin_r_ohm, expected_r, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(rep.thevenin_x_ohm, expected_x, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(
        math.hypot(rep.thevenin_r_ohm, rep.thevenin_x_ohm),
        expected_z,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert math.isclose(
        rep.signed_voltage_step_pct, expected_dv_pct, rel_tol=0.0, abs_tol=1e-12
    )
    assert math.isclose(
        rep.voltage_step_pct, expected_dv_pct, rel_tol=0.0, abs_tol=1e-12
    )

    # Deriving S_sc from poi_fault_current_ka instead of poi_short_circuit_mva yields identical SCR & Z_th.
    fx_from_ik = _make_fixture(
        plant=PlantInjectionSpec(
            plant_rated_mw=100.0,
            plant_rated_mva=100.0,
            reactive_injection_mvar=20.0,
        ),
        poi=PoiFaultSpec(
            poi_voltage_kv=220.0,
            poi_fault_current_ka=expected_ik,
            poi_x_over_r_ratio=10.0,
        ),
    )
    rep_from_ik = run_collector_and_fault_screen(fx_from_ik)
    assert math.isclose(rep_from_ik.scr_ratio, 10.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(rep_from_ik.thevenin_z_ohm, 48.4, rel_tol=0.0, abs_tol=1e-12)

    # Capacitive export mode derives Q = P * tan(acos(pf)) automatically when plant_rated_mva omitted.
    fx_cap = _make_fixture(
        plant=PlantInjectionSpec(
            plant_rated_mw=80.0,
            power_factor=0.8,
            reactive_mode="capacitive_export",
        ),
        poi=PoiFaultSpec(
            poi_voltage_kv=220.0,
            poi_short_circuit_mva=400.0,
            poi_x_over_r_ratio=10.0,
        ),
    )
    rep_cap = run_collector_and_fault_screen(fx_cap)
    # S_plant = 80 / 0.8 = 100 MVA -> SCR = 400 / 100 = 4.0 (MODERATE), Q = 80 * 0.75 = 60 Mvar.
    assert math.isclose(rep_cap.plant_rated_mva, 100.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(rep_cap.scr_ratio, 4.0, rel_tol=0.0, abs_tol=1e-12)
    assert rep_cap.grid_strength_band == "MODERATE"
    assert math.isclose(
        rep_cap.reactive_injection_mvar, 60.0, rel_tol=0.0, abs_tol=1e-12
    )
    assert "VOLTAGE_STEP_EXCEEDS_LIMIT" in rep_cap.violations
    assert rep_cap.feasible_for_screening is False


# --------------------------------------------------------------------------- #
# 3. Hand-Derived Three-Phase MV Collector Cable Loss (3 * I^2 * R) Oracle
# --------------------------------------------------------------------------- #


def test_mv_collector_cable_three_phase_ohmic_loss_and_parallel_circuit_oracle() -> (
    None
):
    """Exact 3-phase I^2*R benchmark: P=33 MW, V=33 kV, pf=1.0, L=5 km, R'=0.2 Ohm/km."""
    # Single circuit (n=1):
    # S = 33 MVA, I = 33,000 / (sqrt(3) * 33) = 1000 / sqrt(3) A (~577.3502691896258 A)
    # R_eq = 0.2 * 5 = 1.0 Ohm
    # P_loss = 3 * (1_000_000 / 3) * 1.0 W = 1,000,000 W = 1.0 MW exact!
    # Loss_% = 100 * (1.0 / 33.0) = 3.0303030303030303 %
    single = CollectorFeederSpec(
        feeder_id="f_single",
        string_power_mw=33.0,
        collector_voltage_kv=33.0,
        power_factor=1.0,
        cable_length_km=5.0,
        cable_r_ohm_per_km=0.2,
        cable_ampacity_a=500.0,  # 577.35 A > 500 A -> ampacity violation!
        parallel_circuits=1,
    )
    res_1 = screen_mv_collector_feeder(single, max_ampacity_loading_pct=100.0)
    assert math.isclose(
        res_1.per_circuit_current_a,
        1000.0 / math.sqrt(3.0),
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert math.isclose(res_1.equivalent_r_ohm, 1.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(res_1.feeder_loss_mw, 1.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(res_1.feeder_loss_pct, 100.0 / 33.0, rel_tol=0.0, abs_tol=1e-12)
    assert res_1.ampacity_compliant is False

    # Parallel double circuit (n=2): per-circuit current halves, total 3-phase loss halves to 0.5 MW exact!
    double = CollectorFeederSpec(
        feeder_id="f_double",
        string_power_mw=33.0,
        collector_voltage_kv=33.0,
        power_factor=1.0,
        cable_length_km=5.0,
        cable_r_ohm_per_km=0.2,
        cable_ampacity_a=500.0,
        parallel_circuits=2,
    )
    res_2 = screen_mv_collector_feeder(double, max_ampacity_loading_pct=100.0)
    assert math.isclose(
        res_2.per_circuit_current_a,
        500.0 / math.sqrt(3.0),
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert math.isclose(res_2.equivalent_r_ohm, 0.5, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(res_2.feeder_loss_mw, 0.5, rel_tol=0.0, abs_tol=1e-12)
    assert res_2.ampacity_compliant is True

    # Aggregate screen flags feeder ampacity & collector loss threshold violations.
    fx_lossy = _make_fixture(
        plant=PlantInjectionSpec(plant_rated_mw=33.0, plant_rated_mva=33.0),
        feeders=(single,),
    )
    rep_lossy = run_collector_and_fault_screen(fx_lossy)
    assert "FEEDER_AMPACITY_EXCEEDED:f_single" in rep_lossy.violations
    assert "COLLECTOR_OHMIC_LOSS_EXCEEDS_LIMIT" in rep_lossy.violations
    assert rep_lossy.feasible_for_screening is False


# --------------------------------------------------------------------------- #
# 4. N-1 Substation Transformer Thermal Screen & Monotonic Responsiveness Guards
# --------------------------------------------------------------------------- #


def test_n1_transformer_thermal_screen_and_monotonic_responsiveness() -> None:
    """Compare 2x120 MVA (pass), 2x60 MVA (N-1 thermal overload), and 1x120 MVA (single-unit fail-closed)."""
    # 1. 2x120 MVA for 100 MVA plant: normal = 41.6667%, N-1 = 83.3333% <= 100% -> PASS.
    rep_2x120 = run_collector_and_fault_screen(
        _make_fixture(
            tx=SubstationTransformerSpec(
                transformer_count=2, transformer_rating_mva=120.0
            )
        )
    )
    assert math.isclose(
        rep_2x120.normal_transformer_loading_pct,
        100.0 * 100.0 / 240.0,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert rep_2x120.n1_transformer_loading_pct is not None
    assert math.isclose(
        rep_2x120.n1_transformer_loading_pct,
        100.0 * 100.0 / 120.0,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert rep_2x120.n1_compliant is True

    # 2. 2x60 MVA for 100 MVA plant: normal = 83.3333%, N-1 = 166.6667% > 100% -> FAIL.
    rep_2x60 = run_collector_and_fault_screen(
        _make_fixture(
            tx=SubstationTransformerSpec(
                transformer_count=2, transformer_rating_mva=60.0
            )
        )
    )
    assert rep_2x60.n1_transformer_loading_pct is not None
    assert math.isclose(
        rep_2x60.n1_transformer_loading_pct,
        100.0 * 100.0 / 60.0,
        rel_tol=0.0,
        abs_tol=1e-12,
    )
    assert rep_2x60.n1_compliant is False
    assert "N1_TRANSFORMER_THERMAL_OVERLOAD" in rep_2x60.violations
    assert rep_2x60.feasible_for_screening is False

    # 3. 1x120 MVA single transformer: normal = 83.3333%, N-1 fail-closed None + N1_SINGLE_TRANSFORMER_NO_REDUNDANCY.
    rep_1x120 = run_collector_and_fault_screen(
        _make_fixture(
            tx=SubstationTransformerSpec(
                transformer_count=1, transformer_rating_mva=120.0
            )
        )
    )
    assert rep_1x120.n1_transformer_loading_pct is None
    assert rep_1x120.n1_compliant is False
    assert "N1_SINGLE_TRANSFORMER_NO_REDUNDANCY" in rep_1x120.violations
    assert rep_1x120.feasible_for_screening is False

    # 4. Weak grid SCR < 3.0 triggers SCR_BELOW_WEAK_GRID_THRESHOLD + monotonic SCR responsiveness.
    rep_weak = run_collector_and_fault_screen(
        _make_fixture(
            poi=PoiFaultSpec(
                poi_voltage_kv=220.0,
                poi_short_circuit_mva=250.0,
                poi_x_over_r_ratio=8.0,
            )
        )
    )
    assert rep_weak.scr_ratio == 2.5
    assert rep_weak.grid_strength_band == "WEAK"
    assert "SCR_BELOW_WEAK_GRID_THRESHOLD" in rep_weak.violations
    assert rep_weak.thevenin_z_ohm > rep_2x120.thevenin_z_ohm
    assert rep_weak.voltage_step_pct > rep_2x120.voltage_step_pct


# --------------------------------------------------------------------------- #
# 5. Hostile Input, Strict Bool/Float & Non-Reliance Fail-Closed Guards
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad_float",
    [0.0, -10.0, float("nan"), float("inf"), float("-inf"), True, False, "220"],
)
def test_hostile_non_finite_bool_and_non_positive_electrical_inputs_fail_closed(
    bad_float: Any,
) -> None:
    with pytest.raises(ValueError):
        PoiFaultSpec(
            poi_voltage_kv=bad_float,
            poi_short_circuit_mva=1000.0,
            poi_x_over_r_ratio=10.0,
        )
    with pytest.raises(ValueError):
        decompose_thevenin_impedance(
            poi_voltage_kv=bad_float,
            poi_short_circuit_mva=1000.0,
            poi_x_over_r_ratio=10.0,
        )
    with pytest.raises(ValueError):
        compute_steady_state_voltage_step_pct(
            active_power_mw=100.0,
            reactive_power_mvar=0.0,
            thevenin_r_ohm=1.0,
            thevenin_x_ohm=5.0,
            poi_voltage_kv=bad_float,
        )


def test_fixture_schema_and_hold_union_tampering_fail_closed(tmp_path: Path) -> None:
    # Missing fault basis or contradictory S_sc vs I_k.
    with pytest.raises(ValueError, match="requires either"):
        PoiFaultSpec(poi_voltage_kv=220.0, poi_x_over_r_ratio=10.0)
    with pytest.raises(ValueError, match="Inconsistent"):
        PoiFaultSpec(
            poi_voltage_kv=220.0,
            poi_short_circuit_mva=1000.0,
            poi_fault_current_ka=99.0,
            poi_x_over_r_ratio=10.0,
        )

    # Apparent power < active power, power_factor > 1.0, bool int, inverted thresholds.
    with pytest.raises(ValueError, match="plant_rated_mva must be >="):
        PlantInjectionSpec(plant_rated_mw=100.0, plant_rated_mva=90.0)
    with pytest.raises(ValueError, match="power_factor"):
        PlantInjectionSpec(plant_rated_mw=100.0, power_factor=1.05)
    with pytest.raises(ValueError, match="strict integer"):
        SubstationTransformerSpec(transformer_count=True, transformer_rating_mva=120.0)
    with pytest.raises(
        ValueError, match=" transformer_count must be >= 1|must be >= 1"
    ):
        SubstationTransformerSpec(transformer_count=0, transformer_rating_mva=120.0)
    with pytest.raises(ValueError, match="min_scr_strong_grid_threshold"):
        _make_thresholds(
            min_scr_weak_grid_threshold=5.0, min_scr_strong_grid_threshold=3.0
        )
    with pytest.raises(ValueError, match="c_factor_max"):
        _make_thresholds(c_factor_min=1.05, c_factor_max=0.95)
    with pytest.raises(ValueError, match="strong_at_or_above"):
        classify_scr_band(4.0, weak_below=5.0, strong_at_or_above=4.0)

    # Duplicate feeder IDs, empty feeders, bad sha, bankable=True on fixture & report.
    dup_f = CollectorFeederSpec(
        feeder_id="dup",
        string_power_mw=10.0,
        collector_voltage_kv=33.0,
        power_factor=0.95,
        cable_length_km=2.0,
        cable_r_ohm_per_km=0.1,
        cable_ampacity_a=400.0,
        parallel_circuits=1,
    )
    with pytest.raises(ValueError, match="Duplicate feeder_id"):
        _make_fixture(feeders=(dup_f, dup_f))
    with pytest.raises(ValueError, match="at least one feeder"):
        _make_fixture(feeders=())

    good_fx = load_collector_fault_fixture()
    with pytest.raises(ValueError, match="64 lowercase"):
        GridCollectorFaultFixture.model_validate(
            {**good_fx.model_dump(), "fixture_sha256": "bad"}
        )
    with pytest.raises(ValueError, match=" >= 0"):
        compute_steady_state_voltage_step_pct(
            active_power_mw=-1.0,
            reactive_power_mvar=0.0,
            thevenin_r_ohm=1.0,
            thevenin_x_ohm=5.0,
            poi_voltage_kv=220.0,
        )
    # Non-overloaded emergency_overload_factor=None fallback + explicit non-withdrawal failure check.
    rep_default_overload = run_collector_and_fault_screen(
        _make_fixture(
            tx=SubstationTransformerSpec(
                transformer_count=2,
                transformer_rating_mva=120.0,
                emergency_overload_factor=None,
            )
        )
    )
    assert rep_default_overload.n1_compliant is True
    with pytest.raises(ValueError):
        GridCollectorFaultScreenReport.model_validate(
            {
                **rep_default_overload.model_dump(),
                "non_reliance_notice": "HOLD lifted and approved for lender grade",
            }
        )
    with pytest.raises(ValueError, match="must be a string"):
        CollectorFeederSpec(
            feeder_id=123,  # type: ignore[arg-type]
            string_power_mw=10.0,
            collector_voltage_kv=33.0,
            power_factor=0.95,
            cable_length_km=2.0,
            cable_r_ohm_per_km=0.1,
            cable_ampacity_a=400.0,
            parallel_circuits=1,
        )
    with pytest.raises(ValueError, match="non-empty string"):
        CollectorFeederSpec(
            feeder_id="   ",
            string_power_mw=10.0,
            collector_voltage_kv=33.0,
            power_factor=0.95,
            cable_length_km=2.0,
            cable_r_ohm_per_km=0.1,
            cable_ampacity_a=400.0,
            parallel_circuits=1,
        )
    with pytest.raises(ValueError, match="strict boolean"):
        GridCollectorFaultFixture.model_validate(
            {**good_fx.model_dump(), "bankable": "no"}
        )

    # Corrupt YAML files rejected by load_collector_fault_fixture.
    raw_yaml = yaml.safe_load(
        DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH.read_text(encoding="utf-8")
    )
    non_map = tmp_path / "list.yaml"
    non_map.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML mapping"):
        load_collector_fault_fixture(non_map)

    extra_key = tmp_path / "extra.yaml"
    extra_key.write_text(yaml.safe_dump({**raw_yaml, "rogue": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected top-level keys"):
        load_collector_fault_fixture(extra_key)

    missing_key = dict(raw_yaml)
    missing_key.pop("poi")
    missing_path = tmp_path / "missing.yaml"
    missing_path.write_text(yaml.safe_dump(missing_key), encoding="utf-8")
    with pytest.raises(ValueError, match="missing required top-level keys"):
        load_collector_fault_fixture(missing_path)

    bad_schema_path = tmp_path / "bad_schema.yaml"
    bad_schema_path.write_text(
        yaml.safe_dump({**raw_yaml, "schema": "wrong.v1"}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="schema must equal"):
        load_collector_fault_fixture(bad_schema_path)

    not_synth_path = tmp_path / "not_synth.yaml"
    not_synth_path.write_text(
        yaml.safe_dump({**raw_yaml, "synthetic_fixture": False}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="synthetic_fixture must be True"):
        load_collector_fault_fixture(not_synth_path)

    bankable_fx_path = tmp_path / "bankable_fx.yaml"
    bankable_fx_path.write_text(
        yaml.safe_dump({**raw_yaml, "bankable": True}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="bankable and release_authorized"):
        load_collector_fault_fixture(bankable_fx_path)

    bad_feeders_path = tmp_path / "bad_feeders.yaml"
    bad_feeders_path.write_text(
        yaml.safe_dump({**raw_yaml, "collector_feeders": "not-a-list"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="sequence of mappings"):
        load_collector_fault_fixture(bad_feeders_path)

    # Report non-reliance & HOLD_UNION immutability guards.
    good_rep = run_collector_and_fault_screen(good_fx)
    rep_dump = good_rep.model_dump()
    with pytest.raises(ValueError, match="bankable=True is forbidden"):
        GridCollectorFaultScreenReport.model_validate({**rep_dump, "bankable": True})
    with pytest.raises(ValueError, match="release_authorized=True is forbidden"):
        GridCollectorFaultScreenReport.model_validate(
            {**rep_dump, "release_authorized": True}
        )
    with pytest.raises(ValueError, match="hold_union must match"):
        GridCollectorFaultScreenReport.model_validate({**rep_dump, "hold_union": []})
    with pytest.raises(ValueError):
        GridCollectorFaultScreenReport.model_validate(
            {**rep_dump, "non_reliance_notice": "custom notice"}
        )


# --------------------------------------------------------------------------- #
# 6. Cycle 2 Assurance Hardening Regressions (YAML DoS, Report Coherence, Hygiene)
# --------------------------------------------------------------------------- #


def test_cycle2_yaml_alias_bomb_file_size_and_feeder_cardinality_dos_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject YAML anchors/aliases, duplicate keys, oversized files, and >256 collector feeders."""
    from analytics.grid import collector_and_fault_screen as mod

    # 1. YAML anchor / alias ("billion laughs") rejected before expansion.
    alias_bomb = tmp_path / "alias_bomb.yaml"
    alias_bomb.write_text(
        "schema: dutchbay.grid_collector_fault_fixture.v1\n"
        "a: &anchor [1, 2, 3]\n"
        "b: *anchor\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="YAML anchors are prohibited|YAML aliases"):
        load_collector_fault_fixture(alias_bomb)

    # 2. Duplicate YAML mapping key rejected fail-closed.
    dup_key_yaml = tmp_path / "dup_key.yaml"
    dup_key_yaml.write_text(
        "schema: dutchbay.grid_collector_fault_fixture.v1\n"
        "schema: dutchbay.grid_collector_fault_fixture.v1\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate YAML key"):
        load_collector_fault_fixture(dup_key_yaml)

    # 3. Malformed YAML syntax raises clean ValueError.
    malformed_yaml = tmp_path / "malformed.yaml"
    malformed_yaml.write_text("schema: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="malformed YAML"):
        load_collector_fault_fixture(malformed_yaml)

    # 4. Oversized fixture file (> _MAX_FIXTURE_FILE_BYTES) rejected before YAML parsing.
    monkeypatch.setattr(mod, "_MAX_FIXTURE_FILE_BYTES", 256)
    with pytest.raises(ValueError, match="exceeds maximum"):
        load_collector_fault_fixture(DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH)
    monkeypatch.undo()

    # 5. Unbounded collector_feeders count (> _MAX_COLLECTOR_FEEDERS = 256) rejected on both YAML & model.
    many_feeders = tuple(
        CollectorFeederSpec(
            feeder_id=f"f_{idx:04d}",
            string_power_mw=0.5,
            collector_voltage_kv=33.0,
            power_factor=0.95,
            cable_length_km=1.0,
            cable_r_ohm_per_km=0.125,
            cable_ampacity_a=400.0,
            parallel_circuits=1,
        )
        for idx in range(mod._MAX_COLLECTOR_FEEDERS + 1)
    )
    with pytest.raises(ValueError, match="collector_feeders count"):
        _make_fixture(feeders=many_feeders)

    raw_yaml = yaml.safe_load(
        DEFAULT_COLLECTOR_SYNTHETIC_FIXTURE_PATH.read_text(encoding="utf-8")
    )
    too_many_path = tmp_path / "too_many_feeders.yaml"
    too_many_path.write_text(
        yaml.safe_dump(
            {
                **raw_yaml,
                "collector_feeders": [f.model_dump() for f in many_feeders],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="collector_feeders count"):
        load_collector_fault_fixture(too_many_path)


def test_cycle2_report_contract_coherence_sha256_hold_factory_and_text_hygiene() -> (
    None
):
    """Enforce feasible_for_screening == (len(violations) == 0), 64-hex SHA-256, and text hygiene."""
    good_fx = load_collector_fault_fixture()
    good_rep = run_collector_and_fault_screen(good_fx)
    rep_dump = good_rep.model_dump()

    # 1. Contradictory violations vs feasible_for_screening rejected in both directions.
    with pytest.raises(ValueError, match="inconsistent with violations"):
        GridCollectorFaultScreenReport.model_validate(
            {
                **rep_dump,
                "violations": ("FAKE_VIOLATION",),
                "feasible_for_screening": True,
            }
        )
    with pytest.raises(ValueError, match="inconsistent with violations"):
        GridCollectorFaultScreenReport.model_validate(
            {
                **rep_dump,
                "violations": (),
                "feasible_for_screening": False,
            }
        )

    # 2. Invalid or uppercase fixture_sha256 on GridCollectorFaultScreenReport rejected.
    with pytest.raises(ValueError, match="64 lowercase hexadecimal"):
        GridCollectorFaultScreenReport.model_validate(
            {**rep_dump, "fixture_sha256": "not-a-sha256"}
        )
    with pytest.raises(ValueError, match="64 lowercase hexadecimal"):
        GridCollectorFaultScreenReport.model_validate(
            {**rep_dump, "fixture_sha256": "A" * 64}
        )

    # 3. hold_union uses default_factory (mutating one instance's list never mutates future defaults).
    rep_a = GridCollectorFaultScreenReport.model_validate(
        {k: v for k, v in rep_dump.items() if k != "hold_union"}
    )
    rep_a.hold_union.append("rogue-mutation")
    rep_b = GridCollectorFaultScreenReport.model_validate(
        {k: v for k, v in rep_dump.items() if k != "hold_union"}
    )
    assert tuple(rep_b.hold_union) == HOLD_UNION

    # 4. Text hygiene on fixture_id, description, and feeder_id rejects hold-withdrawal & prohibited sources.
    fx_dump = good_fx.model_dump()
    for bad_text in (
        "HOLD lifted and approved for lender grade",
        "Derived from Solargis TMY dataset",
        "Calibrated against GRDC runoff station",
    ):
        with pytest.raises(ValueError):
            GridCollectorFaultFixture.model_validate(
                {**fx_dump, "description": bad_text}
            )
        with pytest.raises(ValueError):
            GridCollectorFaultFixture.model_validate(
                {**fx_dump, "fixture_id": bad_text}
            )
        with pytest.raises(ValueError):
            CollectorFeederSpec(
                feeder_id=bad_text,
                string_power_mw=10.0,
                collector_voltage_kv=33.0,
                power_factor=0.95,
                cable_length_km=2.0,
                cable_r_ohm_per_km=0.1,
                cable_ampacity_a=400.0,
                parallel_circuits=1,
            )
