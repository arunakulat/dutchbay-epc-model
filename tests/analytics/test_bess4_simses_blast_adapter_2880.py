"""Independent TEST-01 suite for analytics.storage_simses_adapter (#2880)."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml
from pydantic import ValidationError

from analytics.run_identity import HOLD_UNION
from analytics.storage_simses_adapter import (
    SimsesRunSpec,
    build_simses_physics_summary,
    compare_soh_against_blast_lite,
    export_bess_profile_yaml,
    probe_blast_lite_availability,
    probe_simses_availability,
    run_simses_screening,
)

_SOH_16 = (
    1.000,
    0.985,
    0.970,
    0.955,
    0.940,
    0.925,
    0.910,
    0.895,
    0.880,
    0.865,
    0.850,
    0.836,
    0.822,
    0.808,
    0.795,
    0.781,
)
_BLAST_SOH_16 = (
    1.000,
    0.989,
    0.978,
    0.967,
    0.956,
    0.945,
    0.934,
    0.924,
    0.914,
    0.904,
    0.894,
    0.884,
    0.875,
    0.865,
    0.856,
    0.847,
)


def _base_spec(**overrides: Any) -> SimsesRunSpec:
    kwargs: dict[str, Any] = {
        "profile_id": "synthetic_simses_11mw_44mwh",
        "rated_power_mw": 11.0,
        "installed_energy_mwh": 48.2,
        "bol_usable_energy_mwh": 44.0,
        "timestep_seconds": 60.0,
        "energy_in_mwh": 16_000.0,
        "energy_out_mwh": 14_400.0,
        "soh_curve": _SOH_16,
        "converter_idle_loss_pct": 0.25,
        "idle_hours_per_year": 4_000.0,
        "hvac_aux_load_kw": 10.5,
        "aux_hours_per_year": 8_760.0,
        "cycles_per_day": 1.0,
        "ambient_temp_c": 35.0,
        "simses_version": "1.6.0-synthetic",
    }
    kwargs.update(overrides)
    return SimsesRunSpec(**kwargs)


def test_probes_return_truthful_unavailable_and_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim_unavail = probe_simses_availability()
    blast_unavail = probe_blast_lite_availability()
    assert sim_unavail.tool == "simses" and sim_unavail.available is False
    assert blast_unavail.tool == "blast-lite" and blast_unavail.available is False

    avail_s, summary_none = run_simses_screening(_base_spec())
    assert avail_s.available is False and summary_none is None

    avail_b, check_none = compare_soh_against_blast_lite(_SOH_16)
    assert avail_b.available is False and check_none is None

    # Mock installed packages via importlib without modifying .venv.
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name: object() if name == "simses" else None
    )
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "1.6.0")
    sim_avail = probe_simses_availability()
    assert sim_avail.available is True
    assert sim_avail.version == "1.6.0"


def test_fail_loud_physics_and_soh_rejections() -> None:
    # Upstream hourly-step bug (> 60 s) and zero/negative timesteps.
    for bad_dt in (3600.0, 61.0, 0.0, -10.0, float("nan")):
        with pytest.raises(ValidationError, match="timestep_seconds"):
            _base_spec(timestep_seconds=bad_dt)

    # Impossible >100% RTE (e.g. 105% and 134%).
    for bad_out in (16_800.0, 21_440.0):
        with pytest.raises(ValidationError, match="implied RTE"):
            _base_spec(energy_in_mwh=16_000.0, energy_out_mwh=bad_out)

    # Non-monotonic SoH curve and out-of-range SoH.
    with pytest.raises(ValidationError, match="monotonic non-increasing"):
        _base_spec(soh_curve=(1.0, 0.95, 0.96))
    with pytest.raises(ValidationError, match="soh_curve"):
        _base_spec(soh_curve=(1.05, 0.95))
    with pytest.raises(ValidationError, match="soh_curve"):
        _base_spec(soh_curve=(1.0, 0.0))

    # Negative auxiliary / idle parameters.
    with pytest.raises(ValidationError, match="hvac_aux_load_kw"):
        _base_spec(hvac_aux_load_kw=-1.0)
    with pytest.raises(ValidationError, match="converter_idle_loss_pct"):
        _base_spec(converter_idle_loss_pct=-0.1)

    # Runner returning >100% raw_ac_rte fails loudly.
    with pytest.raises(ValueError, match="raw_ac_rte"):
        build_simses_physics_summary(_base_spec(), raw_ac_rte=1.05)


def test_idle_converter_and_hvac_overlay_closed_form_oracle() -> None:
    spec = _base_spec()
    summary = build_simses_physics_summary(spec)

    # Closed-form check:
    # idle_kw = 0.25% * 11 MW * 1000 = 27.5 kW
    # idle_mwh = 27.5 kW * 4000 h / 1000 = 110.0 MWh
    # hvac_mwh = 10.5 kW * 8760 h / 1000 = 91.98 MWh
    # annual_aux_mwh = 201.98 MWh
    # raw_ac_rte = 14400 / 16000 = 0.90
    # net_ac_rte_incl_aux = 14400 / (16000 + 201.98)
    expected_idle_kw = 27.5
    expected_idle_mwh = 110.0
    expected_hvac_mwh = 91.98
    expected_aux_mwh = expected_idle_mwh + expected_hvac_mwh
    expected_raw_rte = 0.90
    expected_net_rte = 14_400.0 / (16_000.0 + expected_aux_mwh)

    assert summary.idle_converter_loss_kw == pytest.approx(expected_idle_kw, rel=1e-12)
    assert summary.idle_converter_loss_mwh == pytest.approx(
        expected_idle_mwh, rel=1e-12
    )
    assert summary.hvac_aux_mwh == pytest.approx(expected_hvac_mwh, rel=1e-12)
    assert summary.annual_aux_mwh == pytest.approx(expected_aux_mwh, rel=1e-12)
    assert summary.raw_ac_rte == pytest.approx(expected_raw_rte, rel=1e-12)
    assert summary.net_ac_rte_incl_aux == pytest.approx(expected_net_rte, rel=1e-12)
    assert summary.net_ac_rte_incl_aux < summary.raw_ac_rte
    assert summary.release_authorized is False
    assert summary.hold_union == HOLD_UNION


def test_injected_runner_and_yaml_export_round_trip(tmp_path: Path) -> None:
    spec = _base_spec()

    def _fake_runner(s: SimsesRunSpec) -> dict[str, Any]:
        return {
            "timestep_seconds": s.timestep_seconds,
            "energy_in_mwh": s.energy_in_mwh,
            "energy_out_mwh": s.energy_out_mwh,
            "soh_curve": s.soh_curve,
            "simses_version": "1.6.0-hook",
        }

    avail, summary = run_simses_screening(spec, runner=_fake_runner)
    assert avail.available is True and avail.version == "1.6.0-hook"
    assert summary is not None

    out_yaml = tmp_path / "simses_profile.yaml"
    export_bess_profile_yaml(summary, out_yaml)
    parsed = yaml.safe_load(out_yaml.read_text(encoding="utf-8"))

    for key in (
        "schema",
        "status",
        "disclaimer",
        "rated_power_mw",
        "soh_curve",
        "rte_ac_incl_aux_curve",
        "auxiliary_load_kw",
        "timestep_seconds",
    ):
        assert key in parsed
    assert parsed["schema"] == "dutchbay.bess_profile.v1"
    assert parsed["status"] == "simses_screening_profile"
    assert parsed["timestep_seconds"] == 60.0
    assert parsed["rated_power_mw"] == 11.0
    assert parsed["auxiliary_load_kw"] == 10.5
    assert len(parsed["soh_curve"]) == 16
    assert len(parsed["rte_ac_incl_aux_curve"]) == 16
    assert parsed["release_authorized"] is False

    # Symlink refusal on export path AND symlinked parent BEFORE mkdir().
    secret = tmp_path / "secret.yaml"
    secret.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.yaml"
    link.symlink_to(secret)
    with pytest.raises(ValueError, match="symlink"):
        export_bess_profile_yaml(summary, link)
    assert secret.read_text(encoding="utf-8") == "keep"

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir)
    nested_target = link_dir / "created_subdir" / "out.yaml"
    with pytest.raises(ValueError, match="symlink"):
        export_bess_profile_yaml(summary, nested_target)
    assert not (real_dir / "created_subdir").exists()


def test_hostile_bool_and_string_coercion_rejected() -> None:
    spec = _base_spec()
    for field, bad_val in (
        ("timestep_seconds", True),
        ("timestep_seconds", "60"),
        ("energy_in_mwh", np.bool_(True)),
        ("energy_out_mwh", "14400"),
        ("raw_ac_rte", True),
        ("simses_version", 123),
        ("soh_curve", (True, 0.95)),
        ("rte_ac_incl_aux_curve", ("0.88",) * len(_SOH_16)),
    ):

        def _bad_runner(
            s: SimsesRunSpec, _field: str = field, _val: Any = bad_val
        ) -> dict[str, Any]:
            out: dict[str, Any] = {
                "timestep_seconds": s.timestep_seconds,
                "energy_in_mwh": s.energy_in_mwh,
                "energy_out_mwh": s.energy_out_mwh,
                "soh_curve": s.soh_curve,
                "simses_version": s.simses_version,
            }
            out[_field] = _val
            return out

        with pytest.raises(ValueError):
            run_simses_screening(spec, runner=_bad_runner)

    with pytest.raises(ValueError, match="finite real number"):
        build_simses_physics_summary(spec, raw_ac_rte=np.bool_(True))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="finite real number"):
        compare_soh_against_blast_lite(
            _SOH_16, _BLAST_SOH_16, tolerance_pct=True  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="finite real number"):
        compare_soh_against_blast_lite(
            _SOH_16, _BLAST_SOH_16, tolerance_pct=np.bool_(True)  # type: ignore[arg-type]
        )


def test_blast_lite_cross_check_oracle() -> None:
    # Year-15 BLAST-Lite 84.7% vs SimSES 78.1% -> 6.6 pp divergence (> 5.0 pp default tolerance).
    avail, check = compare_soh_against_blast_lite(_SOH_16, _BLAST_SOH_16)
    assert avail.available is True and check is not None
    assert check.max_abs_diff_pct == pytest.approx(6.6, abs=1e-9)
    assert check.year_of_max_diff == 15
    assert check.end_of_life_diff_pct == pytest.approx(-6.6, abs=1e-9)
    assert check.tolerance_pct == pytest.approx(5.0, abs=1e-12)
    assert check.within_tolerance is False

    # Exact match passes tolerance.
    _, match_check = compare_soh_against_blast_lite(_SOH_16, _SOH_16)
    assert match_check is not None
    assert match_check.max_abs_diff_pct == 0.0
    assert match_check.within_tolerance is True

    # Length mismatch fails loudly.
    with pytest.raises(ValueError, match="length mismatch"):
        compare_soh_against_blast_lite(_SOH_16, _BLAST_SOH_16[:-1])


def test_cli_main_emits_json_probe_receipt() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "analytics.storage_simses_adapter"],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["schema_id"] == "dutchbay.bess.simses_adapter_probe.v1"
    assert payload["simses"]["available"] is False
    assert payload["blast_lite"]["available"] is False
    assert payload["release_authorized"] is False
